from importlib import metadata
from pathlib import Path
from typing import Annotated

import typer
from git.exc import GitError

from .git import GitManager

app = typer.Typer(help="CLI tool to synchronize projects with their templates.")


def version_callback(value: bool):
    if value:
        name = "sync-template"
        try:
            version = metadata.version(name)
        except metadata.PackageNotFoundError:
            version = "unknown"

        typer.echo(f"{name} v{version}")
        typer.echo("Copyright (c) 2026 XXCC Unicorn Press Editorial Board")
        typer.echo("Author: XXCC Unicorn Press Editorial Board")
        typer.echo("Website: https://xxcc-unicorn-press.github.io")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=version_callback,
            is_eager=True,
            help="Show version and exit.",
        ),
    ] = False,
):
    """sync-template CLI tool."""


@app.command()
def init(
    url: Annotated[
        str, typer.Argument(help="Template repository URL or shortcut (gh:, glab:)")
    ],
    dest: Annotated[
        Path | None,
        typer.Argument(help="Destination directory (defaults to repo name)"),
    ] = None,
    existing: Annotated[
        bool,
        typer.Option(
            "--existing", help="Initialize on an existing repository (skip clone)"
        ),
    ] = False,
):
    """Initialize a new project from a template."""
    try:
        for prefix, host in (("gh:", "github.com"), ("glab:", "gitlab.com")):
            if url.startswith(prefix):
                repo_path = url.removeprefix(prefix).removesuffix(".git")
                if "/" not in repo_path or not all(repo_path.split("/")):
                    raise typer.BadParameter("Use an owner/repository shortcut.")
                url = f"https://{host}/{repo_path}.git"
                break

        if dest is None:
            if existing:
                dest = Path.cwd()
            else:
                repo_name = url.rstrip("/\\").replace("\\", "/").rsplit("/", 1)[-1]
                repo_name = repo_name.rsplit(":", 1)[-1].removesuffix(".git")
                if repo_name in {"", ".", ".."}:
                    raise typer.BadParameter("Specify a destination directory.")
                dest = Path(repo_name)

        if existing:
            typer.echo(
                f"Setting up template remote in existing repository at {dest}..."
            )
            GitManager.setup_remote(url, dest)
        else:
            if dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
                raise typer.BadParameter(
                    f"Destination {dest} is not an empty directory."
                )
            typer.echo(f"Creating project from {url} in {dest}...")
            GitManager.clone(url, dest)
        typer.echo("Project initialized successfully.")
    except (GitError, OSError, ValueError, typer.BadParameter) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.command()
def sync(
    branch: Annotated[
        str | None,
        typer.Option(help="Template branch (defaults to the remote's default branch)"),
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Preview incoming changes without merging")
    ] = False,
):
    """Sync updates from the template repository."""
    try:
        git_manager = GitManager(Path.cwd())
        git_manager.ensure_ready()
        git_manager.fetch_template()
        if not git_manager.merge_with_ignore(branch, dry_run=dry_run):
            raise typer.Exit(code=1)
    except (GitError, OSError, ValueError, typer.BadParameter) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


if __name__ == "__main__":
    app()
