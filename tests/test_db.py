"""Basic tests for the database layer."""

from pathlib import Path
import tempfile

from starred_manager.db import (
    get_connection,
    init_db,
    upsert_repo,
    get_repo_by_full_name,
    add_tags,
    get_tags_for_repo,
    set_note,
)


def test_init_and_upsert():
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "test.db"
        conn = get_connection(db_path)
        init_db(conn)

        repo = {
            "id": 12345,
            "full_name": "test/owner-repo",
            "name": "owner-repo",
            "owner": {"login": "test"},
            "description": "A test repository",
            "html_url": "https://github.com/test/owner-repo",
            "language": "Python",
            "stargazers_count": 42,
            "topics": ["cli", "tools"],
            "starred_at": None,
            "synced_at": "2026-01-01T00:00:00Z",
        }
        upsert_repo(conn, repo)
        conn.commit()

        row = get_repo_by_full_name(conn, "test/owner-repo")
        assert row is not None
        assert row["stargazers_count"] == 42
        assert row["language"] == "Python"

        add_tags(conn, row["id"], ["python", "cli"])
        conn.commit()
        tags = get_tags_for_repo(conn, row["id"])
        assert set(tags) == {"python", "cli"}

        set_note(conn, row["id"], "My favorite tool")
        conn.commit()
        row = get_repo_by_full_name(conn, "test/owner-repo")
        assert row["note"] == "My favorite tool"

        conn.close()
