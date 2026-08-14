"""SQLite database layer for starred-manager."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

# Default location (XDG-ish). Falls back to ./data for development.
DEFAULT_DB_PATH = Path.home() / ".local" / "share" / "starred-manager" / "starred.db"
DEV_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "starred.db"


def get_db_path() -> Path:
    """Return the path to the SQLite database."""
    # Prefer the user data directory, create it if needed.
    path = DEFAULT_DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or get_db_path()
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn: sqlite3.Connection | None = None) -> None:
    """Create tables if they do not exist."""
    close = False
    if conn is None:
        conn = get_connection()
        close = True

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS repos (
            id              INTEGER PRIMARY KEY,          -- GitHub repo id
            full_name       TEXT NOT NULL UNIQUE,         -- owner/repo
            name            TEXT NOT NULL,
            owner           TEXT NOT NULL,
            description     TEXT,
            html_url        TEXT NOT NULL,
            language        TEXT,
            stargazers_count INTEGER DEFAULT 0,
            topics          TEXT,                         -- comma-separated
            starred_at      TEXT,                         -- ISO timestamp from GitHub
            synced_at       TEXT NOT NULL,                -- when we last synced
            note            TEXT,                         -- user personal note
            is_favorite     INTEGER DEFAULT 0,
            is_archived     INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS tags (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            name        TEXT NOT NULL UNIQUE COLLATE NOCASE
        );

        CREATE TABLE IF NOT EXISTS repo_tags (
            repo_id     INTEGER NOT NULL,
            tag_id      INTEGER NOT NULL,
            PRIMARY KEY (repo_id, tag_id),
            FOREIGN KEY (repo_id) REFERENCES repos(id) ON DELETE CASCADE,
            FOREIGN KEY (tag_id)  REFERENCES tags(id)  ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_repos_full_name ON repos(full_name);
        CREATE INDEX IF NOT EXISTS idx_repos_language  ON repos(language);
        CREATE INDEX IF NOT EXISTS idx_tags_name       ON tags(name);
        """
    )
    conn.commit()
    if close:
        conn.close()


# ---------------------------------------------------------------------------
# Repository helpers
# ---------------------------------------------------------------------------

def upsert_repo(conn: sqlite3.Connection, repo: dict[str, Any]) -> None:
    """Insert or update a repository from GitHub API data."""
    topics = ",".join(repo.get("topics") or [])
    conn.execute(
        """
        INSERT INTO repos (
            id, full_name, name, owner, description, html_url,
            language, stargazers_count, topics, starred_at, synced_at
        ) VALUES (
            :id, :full_name, :name, :owner, :description, :html_url,
            :language, :stargazers_count, :topics, :starred_at, :synced_at
        )
        ON CONFLICT(id) DO UPDATE SET
            full_name        = excluded.full_name,
            name             = excluded.name,
            owner            = excluded.owner,
            description      = excluded.description,
            html_url         = excluded.html_url,
            language         = excluded.language,
            stargazers_count = excluded.stargazers_count,
            topics           = excluded.topics,
            starred_at       = excluded.starred_at,
            synced_at        = excluded.synced_at
        """,
        {
            "id": repo["id"],
            "full_name": repo["full_name"],
            "name": repo["name"],
            "owner": repo["owner"]["login"] if isinstance(repo["owner"], dict) else repo["owner"],
            "description": repo.get("description"),
            "html_url": repo["html_url"],
            "language": repo.get("language"),
            "stargazers_count": repo.get("stargazers_count", 0),
            "topics": topics,
            "starred_at": repo.get("starred_at"),  # may be None if not provided
            "synced_at": repo["synced_at"],
        },
    )


def get_repo_by_full_name(conn: sqlite3.Connection, full_name: str) -> sqlite3.Row | None:
    cur = conn.execute("SELECT * FROM repos WHERE full_name = ? COLLATE NOCASE", (full_name,))
    return cur.fetchone()


def list_repos(
    conn: sqlite3.Connection,
    tag: str | None = None,
    language: str | None = None,
    favorite_only: bool = False,
    limit: int = 100,
) -> list[sqlite3.Row]:
    query = "SELECT r.* FROM repos r"
    params: list[Any] = []
    conditions = []

    if tag:
        query += " JOIN repo_tags rt ON r.id = rt.repo_id JOIN tags t ON t.id = rt.tag_id"
        conditions.append("t.name = ? COLLATE NOCASE")
        params.append(tag)

    if language:
        conditions.append("r.language = ? COLLATE NOCASE")
        params.append(language)

    if favorite_only:
        conditions.append("r.is_favorite = 1")

    if conditions:
        query += " WHERE " + " AND ".join(conditions)

    query += " ORDER BY r.stargazers_count DESC LIMIT ?"
    params.append(limit)

    cur = conn.execute(query, params)
    return cur.fetchall()


def search_repos(conn: sqlite3.Connection, text: str, limit: int = 50) -> list[sqlite3.Row]:
    """Simple LIKE search across several columns."""
    pattern = f"%{text}%"
    cur = conn.execute(
        """
        SELECT DISTINCT r.*
        FROM repos r
        LEFT JOIN repo_tags rt ON r.id = rt.repo_id
        LEFT JOIN tags t ON t.id = rt.tag_id
        WHERE r.full_name    LIKE ? COLLATE NOCASE
           OR r.description  LIKE ? COLLATE NOCASE
           OR r.note         LIKE ? COLLATE NOCASE
           OR t.name         LIKE ? COLLATE NOCASE
           OR r.topics       LIKE ? COLLATE NOCASE
        ORDER BY r.stargazers_count DESC
        LIMIT ?
        """,
        (pattern, pattern, pattern, pattern, pattern, limit),
    )
    return cur.fetchall()


# ---------------------------------------------------------------------------
# Tags
# ---------------------------------------------------------------------------

def get_or_create_tag(conn: sqlite3.Connection, name: str) -> int:
    name = name.strip().lower()
    cur = conn.execute("SELECT id FROM tags WHERE name = ? COLLATE NOCASE", (name,))
    row = cur.fetchone()
    if row:
        return row["id"]
    cur = conn.execute("INSERT INTO tags (name) VALUES (?)", (name,))
    return cur.lastrowid


def add_tags(conn: sqlite3.Connection, repo_id: int, tag_names: list[str]) -> None:
    for name in tag_names:
        tag_id = get_or_create_tag(conn, name)
        conn.execute(
            "INSERT OR IGNORE INTO repo_tags (repo_id, tag_id) VALUES (?, ?)",
            (repo_id, tag_id),
        )


def remove_tags(conn: sqlite3.Connection, repo_id: int, tag_names: list[str]) -> None:
    for name in tag_names:
        conn.execute(
            """
            DELETE FROM repo_tags
            WHERE repo_id = ?
              AND tag_id = (SELECT id FROM tags WHERE name = ? COLLATE NOCASE)
            """,
            (repo_id, name.strip().lower()),
        )


def get_tags_for_repo(conn: sqlite3.Connection, repo_id: int) -> list[str]:
    cur = conn.execute(
        """
        SELECT t.name FROM tags t
        JOIN repo_tags rt ON rt.tag_id = t.id
        WHERE rt.repo_id = ?
        ORDER BY t.name
        """,
        (repo_id,),
    )
    return [row["name"] for row in cur.fetchall()]


# ---------------------------------------------------------------------------
# Notes
# ---------------------------------------------------------------------------

def set_note(conn: sqlite3.Connection, repo_id: int, note: str) -> None:
    conn.execute("UPDATE repos SET note = ? WHERE id = ?", (note, repo_id))


def clear_note(conn: sqlite3.Connection, repo_id: int) -> None:
    conn.execute("UPDATE repos SET note = NULL WHERE id = ?", (repo_id,))
