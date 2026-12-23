import os
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

import typer
from git import Commit, Repo
from git.exc import GitCommandError

from .config import get_syncignore_spec, is_ignored


class GitManager:
    def __init__(self, path: Path):
        self.repo = Repo(path)

    @classmethod
    def clone(cls, url: str, dest: Path) -> "GitManager":
        """Clone a template repository as a new project."""
        repo = Repo.clone_from(url, dest, depth=1, origin="template")
        # A shallow clone initially fetches only the default branch. Allow later
        # syncs to fetch any template branch, including newly created branches.
        repo.git.config(
            "remote.template.fetch", "+refs/heads/*:refs/remotes/template/*"
        )
        # A derived project can configure its own upstream independently.
        if repo.head.is_valid() and not repo.head.is_detached:
            repo.active_branch.set_tracking_branch(None)
        return cls(dest)

    @classmethod
    def setup_remote(cls, url: str, path: Path) -> "GitManager":
        """Set up template remote for an existing git repository."""
        manager = cls(path)
        if manager.repo.bare:
            raise typer.BadParameter("A working tree is required.")
        try:
            remote = manager.repo.remote("template")
        except ValueError:
            manager.repo.create_remote("template", url)
        else:
            typer.echo("Remote 'template' already exists. Updating its URL.")
            remote.set_url(url)
        return manager

    @property
    def root(self) -> Path:
        if self.repo.working_tree_dir is None:
            raise typer.BadParameter("A working tree is required.")
        return Path(self.repo.working_tree_dir)

    def ensure_ready(self):
        """Require a clean working tree without an in-progress Git operation."""
        if self.repo.bare or not self.repo.head.is_valid():
            raise typer.BadParameter(
                "A working tree with an initial commit is required."
            )
        git_dir = Path(self.repo.git_dir)
        operation_paths = (
            "MERGE_HEAD",
            "CHERRY_PICK_HEAD",
            "REVERT_HEAD",
            "rebase-apply",
            "rebase-merge",
            "sequencer",
        )
        if any((git_dir / name).exists() for name in operation_paths):
            raise typer.BadParameter("Finish or abort the current Git operation first.")
        if self.repo.head.is_detached:
            raise typer.BadParameter("Check out a project branch before syncing.")
        if self.repo.is_dirty(untracked_files=True):
            raise typer.BadParameter(
                "Working directory is not clean. Commit, stash, "
                "or remove untracked files first."
            )

    def fetch_template(self):
        """Fetch updates from the template remote, removing stale tracking refs."""
        try:
            remote = self.repo.remote("template")
        except ValueError as exc:
            raise typer.BadParameter(
                "Configure a template remote with init first."
            ) from exc
        remote.fetch(prune=True)

    def _target(self, branch: str | None) -> tuple[str, Commit]:
        if branch is None:
            refs = self.repo.git.ls_remote("--symref", "template", "HEAD")
            for line in refs.splitlines():
                if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD"):
                    branch = line.removeprefix("ref: refs/heads/").removesuffix(
                        "\tHEAD"
                    )
                    break
            if branch is None:
                raise typer.BadParameter(
                    "Cannot determine the template's default branch. Specify --branch."
                )

        try:
            self.repo.git.check_ref_format(f"refs/heads/{branch}")
            ref = f"refs/remotes/template/{branch}"
            target = self.repo.git.show_ref("--verify", "--hash", ref)
        except GitCommandError as exc:
            raise typer.BadParameter(
                f"Template branch {branch!r} was not found."
            ) from exc
        return f"template/{branch}", self.repo.commit(target)

    def _incoming_changes(self, head: Commit, target: Commit) -> dict[str, str]:
        """List template changes relative to the common ancestor for previews."""
        bases = self.repo.merge_base(head, target)
        if not bases:
            paths = self.repo.git.ls_tree("-r", "--name-only", "-z", target.hexsha)
            return {path: "A" for path in paths.split("\0") if path}

        output = self.repo.git.diff(
            "--name-status", "--no-renames", "-z", bases[0].hexsha, target.hexsha
        )
        fields = output.split("\0")[:-1]
        return dict(zip(fields[1::2], fields[::2], strict=True))

    @staticmethod
    def _parent_dirs(paths: Iterable[str]) -> set[PurePosixPath]:
        return {
            parent
            for path in paths
            for parent in PurePosixPath(path).parents
            if parent != PurePosixPath(".")
        }

    def _empty_dirs_before_merge(self, paths: Iterable[str]) -> set[PurePosixPath]:
        """Remember existing empty directories that incoming changes might use."""
        existing = {PurePosixPath(".")}
        empty = set()
        for parent in sorted(self._parent_dirs(paths), key=lambda p: len(p.parts)):
            directory = self.root / parent
            if (
                parent.parent in existing
                and not directory.is_symlink()
                and directory.is_dir()
            ):
                existing.add(parent)
                if not any(directory.iterdir()):
                    empty.add(parent)
        return empty

    def _ignored_collisions(self, incoming: dict[str, str]) -> set[str]:
        """Find ignored local files that would collide with incoming paths."""
        # Avoid relying solely on Git's merge option: ignored data is not part of
        # HEAD and cannot be recovered by aborting a merge after an overwrite.
        with self.repo.config_reader() as config:
            ignore_case = config.get_value("core", "ignorecase", False)

        def path_key(path: str) -> str:
            normalized = PurePosixPath(path).as_posix()
            return normalized.casefold() if ignore_case else normalized

        files = {path_key(path) for path, status in incoming.items() if status != "D"}
        if not files:
            return set()
        parents = {str(parent) for parent in self._parent_dirs(files)}
        ignored = self.repo.git.ls_files(
            "--others", "--ignored", "--exclude-standard", "-z"
        )
        collisions = set()
        for path in ignored.split("\0"):
            if not path:
                continue
            key = path_key(path)
            if (
                key in files
                or key in parents
                or any(str(parent) in files for parent in PurePosixPath(key).parents)
            ):
                collisions.add(path)
        return collisions

    def _restore_protected_paths(self, head: Commit, paths: set[str]):
        """Restore only changed, protected paths to their pre-merge Git state."""
        if not paths:
            return

        # An ancestor pathspec already covers its descendants. This also avoids
        # overlapping requests when a file becomes a directory (or vice versa).
        paths = {
            path
            for path in paths
            if not any(str(parent) in paths for parent in PurePosixPath(path).parents)
        }

        # Git handles additions, deletions, and unmerged entries in one operation.
        # NUL-separated literal pathspecs support unusual names and large path sets.
        with TemporaryDirectory() as temp:
            pathspec_file = Path(temp) / "paths"
            pathspec_file.write_bytes(
                b"".join(os.fsencode(path) + b"\0" for path in sorted(paths))
            )
            with self.repo.git.custom_environment(GIT_LITERAL_PATHSPECS="1"):
                self.repo.git.restore(
                    f"--source={head.hexsha}",
                    "--staged",
                    "--worktree",
                    "--no-overlay",
                    f"--pathspec-from-file={pathspec_file}",
                    "--pathspec-file-nul",
                )

    def merge_with_ignore(
        self, branch: str | None = None, *, dry_run: bool = False
    ) -> bool:
        """Merge template updates and report whether all conflicts were resolved."""
        self.ensure_ready()
        head = self.repo.head.commit
        template_ref, target = self._target(branch)
        if self.repo.is_ancestor(target, head):
            typer.echo("Already up to date.")
            return True

        spec = get_syncignore_spec(self.root)
        incoming = self._incoming_changes(head, target)
        collisions = self._ignored_collisions(incoming)
        if collisions:
            typer.echo("Incoming changes collide with ignored local files:", err=True)
            for path in sorted(collisions):
                typer.echo(f"  {path!r}", err=True)
            typer.echo("Move these files to a safe location before syncing.", err=True)
            return False

        if dry_run:
            typer.echo(f"Incoming changes from {template_ref} (merge preview):")
            for path, status in sorted(incoming.items()):
                action = "protected" if is_ignored(path, spec) else "merge"
                typer.echo(f"  {status} {path!r} ({action})")
            typer.echo("Preview complete. The working tree and index are unchanged.")
            return True

        previously_empty = self._empty_dirs_before_merge(incoming)
        typer.echo(f"Merging from {template_ref}...")
        try:
            self.repo.git.merge(
                "--no-commit",
                "--no-ff",
                "--allow-unrelated-histories",
                "--no-overwrite-ignore",
                "--no-autostash",
                "-m",
                f"Merge {template_ref}",
                target.hexsha,
            )
        except GitCommandError:
            if (
                not (Path(self.repo.git_dir) / "MERGE_HEAD").exists()
                or not self.repo.index.unmerged_blobs()
            ):
                raise
            typer.echo("Merge has conflicts. Applying .syncignore rules.")

        try:
            changed = self.repo.git.diff(
                "--cached", "--name-only", "--no-renames", "-z", head.hexsha, "--"
            )
            changed_paths = set(changed.split("\0")) - {""}
            changed_paths.update(self.repo.index.unmerged_blobs())
            protected = {path for path in changed_paths if is_ignored(path, spec)}
            self._restore_protected_paths(head, protected)
            # Restore only pre-existing empty directories that Git removed when
            # restoring paths. Never walk or delete unrelated directories.
            for parent in previously_empty & self._parent_dirs(protected):
                directory = self.root / parent
                if (
                    not directory.exists()
                    and not directory.is_symlink()
                    and not any(
                        (self.root / ancestor).is_symlink()
                        for ancestor in parent.parents
                    )
                ):
                    directory.mkdir(parents=True, exist_ok=True)
        except (GitCommandError, OSError) as exc:
            raise typer.BadParameter(
                "Failed to restore protected paths. "
                "Review git status or run git merge --abort."
            ) from exc

        if protected:
            typer.echo(f"Restored {len(protected)} protected paths.")

        unresolved = self.repo.index.unmerged_blobs()
        if unresolved:
            typer.echo("Unresolved merge conflicts:", err=True)
            for path in sorted(unresolved):
                typer.echo(f"  {path!r}", err=True)
            typer.echo(
                "Resolve the conflicts and commit, or run git merge --abort.", err=True
            )
            return False

        typer.echo("Sync complete. Please review changes and commit.")
        return True
