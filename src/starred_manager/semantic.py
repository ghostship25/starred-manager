"""Optional semantic search using local embeddings (sentence-transformers)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from rich.console import Console

console = Console()

# We keep embeddings in a separate table so the core DB stays light.
EMBEDDINGS_TABLE = """
CREATE TABLE IF NOT EXISTS embeddings (
    repo_id     INTEGER PRIMARY KEY,
    vector      TEXT NOT NULL,          -- JSON list of floats
    model       TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    FOREIGN KEY (repo_id) REFERENCES repos(id) ON DELETE CASCADE
);
"""


def _check_sentence_transformers() -> bool:
    try:
        import sentence_transformers  # noqa: F401
        return True
    except ImportError:
        return False


def ensure_embeddings_table(conn: sqlite3.Connection) -> None:
    conn.executescript(EMBEDDINGS_TABLE)
    conn.commit()


def build_text_for_embedding(row: sqlite3.Row, tags: list[str]) -> str:
    """Create a rich text representation of a repo for embedding."""
    parts = [
        row["full_name"] or "",
        row["description"] or "",
        row["language"] or "",
        row["topics"] or "",
        " ".join(tags),
        row["note"] or "",
    ]
    return " | ".join(p for p in parts if p)


def index_embeddings(
    conn: sqlite3.Connection,
    model_name: str = "all-MiniLM-L6-v2",
    force: bool = False,
) -> int:
    """
    Compute and store embeddings for all repos.
    Returns number of repos indexed.
    """
    if not _check_sentence_transformers():
        console.print(
            "[yellow]sentence-transformers is not installed.[/yellow]\n"
            "Install it with:  [bold]pip install sentence-transformers[/bold]"
        )
        return 0

    from sentence_transformers import SentenceTransformer
    from datetime import datetime, timezone

    ensure_embeddings_table(conn)
    model = SentenceTransformer(model_name)

    # Get all repos + their tags
    rows = conn.execute("SELECT * FROM repos").fetchall()
    if not rows:
        return 0

    texts = []
    repo_ids = []
    for row in rows:
        tags = [
            r["name"]
            for r in conn.execute(
                """
                SELECT t.name FROM tags t
                JOIN repo_tags rt ON rt.tag_id = t.id
                WHERE rt.repo_id = ?
                """,
                (row["id"],),
            )
        ]
        texts.append(build_text_for_embedding(row, tags))
        repo_ids.append(row["id"])

    console.print(f"Computing embeddings for {len(texts)} repositories...")
    vectors = model.encode(texts, show_progress_bar=True, convert_to_numpy=True)

    now = datetime.now(timezone.utc).isoformat()
    count = 0
    for repo_id, vector in zip(repo_ids, vectors):
        vector_json = json.dumps(vector.tolist())
        conn.execute(
            """
            INSERT INTO embeddings (repo_id, vector, model, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(repo_id) DO UPDATE SET
                vector = excluded.vector,
                model = excluded.model,
                updated_at = excluded.updated_at
            """,
            (repo_id, vector_json, model_name, now),
        )
        count += 1

    conn.commit()
    return count


def semantic_search(
    conn: sqlite3.Connection,
    query: str,
    limit: int = 20,
    model_name: str = "all-MiniLM-L6-v2",
) -> list[tuple[sqlite3.Row, float]]:
    """
    Return list of (repo_row, score) sorted by similarity (higher is better).
    """
    if not _check_sentence_transformers():
        console.print(
            "[yellow]sentence-transformers is not installed.[/yellow]\n"
            "Install it with:  [bold]pip install sentence-transformers[/bold]"
        )
        return []

    from sentence_transformers import SentenceTransformer
    import numpy as np

    ensure_embeddings_table(conn)

    # Check if we have any embeddings
    emb_count = conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
    if emb_count == 0:
        console.print(
            "[yellow]No embeddings found. Run[/yellow] [bold]starred index[/bold] [yellow]first.[/yellow]"
        )
        return []

    model = SentenceTransformer(model_name)
    query_vec = model.encode([query], convert_to_numpy=True)[0]

    # Load all embeddings
    rows = conn.execute(
        """
        SELECT e.repo_id, e.vector, r.*
        FROM embeddings e
        JOIN repos r ON r.id = e.repo_id
        """
    ).fetchall()

    results: list[tuple[Any, float]] = []
    for row in rows:
        vec = np.array(json.loads(row["vector"]))
        # Cosine similarity
        score = float(np.dot(query_vec, vec) / (np.linalg.norm(query_vec) * np.linalg.norm(vec) + 1e-9))
        results.append((row, score))

    results.sort(key=lambda x: x[1], reverse=True)
    return results[:limit]
