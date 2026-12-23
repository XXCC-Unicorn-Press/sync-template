from pathlib import Path, PurePosixPath

from pathspec import GitIgnoreSpec


def get_syncignore_spec(root_dir: Path) -> GitIgnoreSpec:
    """Read the project's current .syncignore rules."""
    ignore_file = root_dir / ".syncignore"
    if not ignore_file.exists():
        return GitIgnoreSpec.from_lines([])

    with ignore_file.open(encoding="utf-8-sig") as f:
        return GitIgnoreSpec.from_lines(f)


def is_ignored(path: str, spec: GitIgnoreSpec) -> bool:
    """Check if a path matches the .syncignore specification."""
    # Git cannot re-include a file underneath an excluded parent directory.
    for parent in PurePosixPath(path).parents:
        if parent != PurePosixPath(".") and spec.match_file(f"{parent}/"):
            return True
    return spec.match_file(path)
