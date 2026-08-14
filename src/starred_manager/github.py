"""GitHub API client for fetching starred repositories."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Generator

import httpx
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, TaskProgressColumn


class GitHubError(Exception):
    pass


def get_token() -> str:
    token = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")
    if not token:
        # Try loading from config file
        config_path = Path.home() / ".config" / "starred-manager" / ".env"
        if config_path.exists():
            from dotenv import load_dotenv
            load_dotenv(config_path)
            token = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")

    if not token:
        raise GitHubError(
            "No GitHub token found.\n"
            "Set GITHUB_TOKEN environment variable or create ~/.config/starred-manager/.env"
        )
    return token


def fetch_starred_repos(token: str | None = None) -> Generator[dict[str, Any], None, None]:
    """
    Yield all starred repositories for the authenticated user.
    Handles pagination automatically.
    """
    token = token or get_token()
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    url = "https://api.github.com/user/starred"
    params = {"per_page": 100}

    with httpx.Client(headers=headers, timeout=30.0) as client:
        while url:
            response = client.get(url, params=params)
            if response.status_code == 401:
                raise GitHubError("Invalid or expired GitHub token.")
            if response.status_code != 200:
                raise GitHubError(f"GitHub API error {response.status_code}: {response.text}")

            repos = response.json()
            for repo in repos:
                # starred_at is only present when using the starred endpoint with proper Accept
                yield repo

            # Pagination
            link = response.headers.get("Link", "")
            next_url = None
            if 'rel="next"' in link:
                for part in link.split(","):
                    if 'rel="next"' in part:
                        next_url = part[part.find("<") + 1 : part.find(">")]
                        break
            url = next_url
            params = {}  # next link already contains query params


def sync_starred(conn, show_progress: bool = True) -> int:
    """
    Fetch all starred repos and upsert them into the database.
    Returns the number of repositories synced.
    """
    from .db import upsert_repo

    token = get_token()
    now = datetime.now(timezone.utc).isoformat()

    count = 0
    if show_progress:
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TaskProgressColumn(),
            transient=True,
        ) as progress:
            task = progress.add_task("Syncing starred repos...", total=None)
            for repo in fetch_starred_repos(token):
                repo["synced_at"] = now
                # starred_at may not always be present depending on Accept header
                if "starred_at" not in repo:
                    repo["starred_at"] = None
                upsert_repo(conn, repo)
                count += 1
                progress.update(task, description=f"Synced {count} repos...")
    else:
        for repo in fetch_starred_repos(token):
            repo["synced_at"] = now
            if "starred_at" not in repo:
                repo["starred_at"] = None
            upsert_repo(conn, repo)
            count += 1

    conn.commit()
    return count
