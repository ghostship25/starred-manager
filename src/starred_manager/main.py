"""CLI entrypoint for starred-manager."""

from __future__ import annotations

import json
import csv
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table
from rich.panel import Panel

from . import __version__
from .db import (
    init_db,
    get_connection,
    get_repo_by_full_name,
    list_repos,
    search_repos,
    add_tags,
    remove_tags,
    get_tags_for_repo,
    set_note,
    clear_note,
)
from .github import sync_starred, GitHubError
from .semantic import index_embeddings, semantic_search

app = typer.Typer(
    name="starred",
    help="Local starred GitHub repos manager with tags, notes and search.",
    add_completion=False,
    no_args_is_help=True,
)
console = Console()


def version_callback(value: bool):
    if value:
        console.print(f"starred-manager {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        None, "--version", "-V", callback=version_callback, is_eager=True
    ),
):
    """Local starred GitHub repos manager."""
    # Ensure DB is ready on every command
    init_db()


# ---------------------------------------------------------------------------
# sync
# ---------------------------------------------------------------------------

@app.command()
def sync():
    """Pull your latest starred repositories from GitHub."""
    try:
        with get_connection() as conn:
            count = sync_starred(conn)
        console.print(f"[green]✓[/green] Synced [bold]{count}[/bold] starred repositories.")
    except GitHubError as e:
        console.print(f"[red]Error:[/red] {e}")
        raise typer.Exit(1)


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------

@app.command("list")
def list_cmd(
    tag: Optional[str] = typer.Option(None, "--tag", "-t", help="Filter by tag"),
    language: Optional[str] = typer.Option(None, "--lang", "-l", help="Filter by language"),
    limit: int = typer.Option(50, "--limit", help="Max number of results"),
    favorite: bool = typer.Option(False, "--favorite", "-f", help="Show only favorites"),
):
    """List starred repositories (with optional filters)."""
    with get_connection() as conn:
        rows = list_repos(conn, tag=tag, language=language, favorite_only=favorite, limit=limit)

    if not rows:
        console.print("[yellow]No repositories found.[/yellow]")
        return

    table = Table(title="Starred Repositories", show_lines=False)
    table.add_column("Full name", style="cyan", no_wrap=True)
    table.add_column("Language", style="magenta")
    table.add_column("Stars", justify="right")
    table.add_column("Tags", style="green")
    table.add_column("Note", style="dim", max_width=40)

    with get_connection() as conn:
        for row in rows:
            tags = ", ".join(get_tags_for_repo(conn, row["id"]))
            note = (row["note"] or "")[:37] + "..." if row["note"] and len(row["note"]) > 40 else (row["note"] or "")
            table.add_row(
                row["full_name"],
                row["language"] or "-",
                str(row["stargazers_count"]),
                tags or "-",
                note or "-",
            )

    console.print(table)
    console.print(f"\n[dim]Showing {len(rows)} repositories[/dim]")


# ---------------------------------------------------------------------------
# search
# ---------------------------------------------------------------------------

@app.command()
def search(
    text: str = typer.Argument(..., help="Text to search for"),
    limit: int = typer.Option(30, "--limit", help="Max number of results"),
):
    """Search across name, description, tags and notes."""
    with get_connection() as conn:
        rows = search_repos(conn, text, limit=limit)

    if not rows:
        console.print(f"[yellow]No results for[/yellow] '{text}'")
        return

    table = Table(title=f"Search results for '{text}'")
    table.add_column("Full name", style="cyan")
    table.add_column("Language")
    table.add_column("Stars", justify="right")
    table.add_column("Tags", style="green")

    with get_connection() as conn:
        for row in rows:
            tags = ", ".join(get_tags_for_repo(conn, row["id"]))
            table.add_row(
                row["full_name"],
                row["language"] or "-",
                str(row["stargazers_count"]),
                tags or "-",
            )

    console.print(table)


# ---------------------------------------------------------------------------
# tag commands
# ---------------------------------------------------------------------------

tag_app = typer.Typer(help="Manage tags on repositories")
app.add_typer(tag_app, name="tag")


@tag_app.command("add")
def tag_add(
    repo: str = typer.Argument(..., help="Full name (owner/repo)"),
    tags: list[str] = typer.Argument(..., help="One or more tags"),
):
    """Add tags to a repository."""
    with get_connection() as conn:
        row = get_repo_by_full_name(conn, repo)
        if not row:
            console.print(f"[red]Repository not found:[/red] {repo}")
            console.print("Run [bold]starred sync[/bold] first.")
            raise typer.Exit(1)
        add_tags(conn, row["id"], tags)
        conn.commit()
        current = get_tags_for_repo(conn, row["id"])

    console.print(f"[green]✓[/green] Tags for [cyan]{repo}[/cyan]: {', '.join(current)}")


@tag_app.command("remove")
def tag_remove(
    repo: str = typer.Argument(..., help="Full name (owner/repo)"),
    tags: list[str] = typer.Argument(..., help="Tags to remove"),
):
    """Remove tags from a repository."""
    with get_connection() as conn:
        row = get_repo_by_full_name(conn, repo)
        if not row:
            console.print(f"[red]Repository not found:[/red] {repo}")
            raise typer.Exit(1)
        remove_tags(conn, row["id"], tags)
        conn.commit()
        current = get_tags_for_repo(conn, row["id"])

    console.print(f"[green]✓[/green] Remaining tags for [cyan]{repo}[/cyan]: {', '.join(current) or '(none)'}")


# ---------------------------------------------------------------------------
# note commands
# ---------------------------------------------------------------------------

note_app = typer.Typer(help="Manage personal notes on repositories")
app.add_typer(note_app, name="note")


@note_app.command("set")
def note_set(
    repo: str = typer.Argument(..., help="Full name (owner/repo)"),
    text: str = typer.Argument(..., help="Note content"),
):
    """Set or update a personal note on a repository."""
    with get_connection() as conn:
        row = get_repo_by_full_name(conn, repo)
        if not row:
            console.print(f"[red]Repository not found:[/red] {repo}")
            raise typer.Exit(1)
        set_note(conn, row["id"], text)
        conn.commit()

    console.print(f"[green]✓[/green] Note saved for [cyan]{repo}[/cyan]")


@note_app.command("clear")
def note_clear(
    repo: str = typer.Argument(..., help="Full name (owner/repo)"),
):
    """Remove the note from a repository."""
    with get_connection() as conn:
        row = get_repo_by_full_name(conn, repo)
        if not row:
            console.print(f"[red]Repository not found:[/red] {repo}")
            raise typer.Exit(1)
        clear_note(conn, row["id"])
        conn.commit()

    console.print(f"[green]✓[/green] Note cleared for [cyan]{repo}[/cyan]")


# ---------------------------------------------------------------------------
# export
# ---------------------------------------------------------------------------

@app.command()
def export(
    format: str = typer.Option("json", "--format", "-f", help="json or csv"),
    output: Optional[Path] = typer.Option(None, "--output", "-o", help="Output file"),
):
    """Export all repositories with tags and notes."""
    with get_connection() as conn:
        rows = list_repos(conn, limit=10000)
        data = []
        for row in rows:
            tags = get_tags_for_repo(conn, row["id"])
            data.append({
                "full_name": row["full_name"],
                "description": row["description"],
                "language": row["language"],
                "stars": row["stargazers_count"],
                "url": row["html_url"],
                "topics": row["topics"],
                "tags": tags,
                "note": row["note"],
            })

    if format == "json":
        content = json.dumps(data, indent=2, ensure_ascii=False)
        if output:
            output.write_text(content, encoding="utf-8")
            console.print(f"[green]✓[/green] Exported {len(data)} repos to {output}")
        else:
            console.print(content)
    elif format == "csv":
        if not output:
            output = Path("starred_export.csv")
        with output.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=["full_name", "description", "language", "stars", "url", "topics", "tags", "note"])
            writer.writeheader()
            for item in data:
                item["tags"] = ", ".join(item["tags"])
                writer.writerow(item)
        console.print(f"[green]✓[/green] Exported {len(data)} repos to {output}")
    else:
        console.print("[red]Format must be 'json' or 'csv'[/red]")
        raise typer.Exit(1)


# ---------------------------------------------------------------------------
# stats
# ---------------------------------------------------------------------------

@app.command()
def stats():
    """Show simple statistics about your starred repositories."""
    with get_connection() as conn:
        total = conn.execute("SELECT COUNT(*) FROM repos").fetchone()[0]
        with_notes = conn.execute("SELECT COUNT(*) FROM repos WHERE note IS NOT NULL AND note != ''").fetchone()[0]
        tagged = conn.execute("SELECT COUNT(DISTINCT repo_id) FROM repo_tags").fetchone()[0]
        languages = conn.execute(
            "SELECT language, COUNT(*) as cnt FROM repos WHERE language IS NOT NULL GROUP BY language ORDER BY cnt DESC LIMIT 10"
        ).fetchall()

    console.print(Panel.fit(
        f"[bold]Total starred:[/bold] {total}\n"
        f"[bold]With notes:[/bold]   {with_notes}\n"
        f"[bold]With tags:[/bold]    {tagged}",
        title="Overview",
    ))

    if languages:
        table = Table(title="Top languages")
        table.add_column("Language")
        table.add_column("Count", justify="right")
        for lang, cnt in languages:
            table.add_row(lang, str(cnt))
        console.print(table)


# ---------------------------------------------------------------------------
# Semantic search (optional – requires sentence-transformers)
# ---------------------------------------------------------------------------

@app.command()
def index(
    force: bool = typer.Option(False, "--force", help="Re-index even if embeddings exist"),
):
    """Build local embeddings for semantic search (requires sentence-transformers)."""
    with get_connection() as conn:
        count = index_embeddings(conn, force=force)
    if count:
        console.print(f"[green]✓[/green] Indexed [bold]{count}[/bold] repositories for semantic search.")


@app.command("semantic")
def semantic_cmd(
    query: str = typer.Argument(..., help="Natural language query"),
    limit: int = typer.Option(15, "--limit", "-n", help="Number of results"),
):
    """Semantic search over your starred repos (e.g. 'local llm tools')."""
    with get_connection() as conn:
        results = semantic_search(conn, query, limit=limit)

    if not results:
        return

    table = Table(title=f"Semantic results for '{query}'")
    table.add_column("Score", justify="right", style="yellow")
    table.add_column("Full name", style="cyan")
    table.add_column("Language")
    table.add_column("Stars", justify="right")
    table.add_column("Tags", style="green")

    with get_connection() as conn:
        for row, score in results:
            tags = ", ".join(get_tags_for_repo(conn, row["id"]))
            table.add_row(
                f"{score:.3f}",
                row["full_name"],
                row["language"] or "-",
                str(row["stargazers_count"]),
                tags or "-",
            )

    console.print(table)


if __name__ == "__main__":
    app()
