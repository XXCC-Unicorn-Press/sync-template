from pathlib import Path
from unittest.mock import patch

import pytest
from git import Repo
from git.exc import GitCommandError
from typer.testing import CliRunner

from sync_template.config import get_syncignore_spec, is_ignored
from sync_template.git import GitManager
from sync_template.main import app


def commit_files(repo: Repo, files: dict[str, str], message: str):
    root = Path(repo.working_tree_dir)
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    repo.git.add("--all")
    repo.git.commit("-m", message)


def template_project(tmp_path, files, branch="main"):
    template_path = tmp_path / "template"
    template = Repo.init(template_path, initial_branch=branch)
    commit_files(template, files, "Initial template")
    project_path = tmp_path / "project"
    project = GitManager.clone(template_path.as_uri(), project_path).repo
    return template, project


def run_sync(project, monkeypatch, *args):
    monkeypatch.chdir(project.working_tree_dir)
    return CliRunner().invoke(app, ["sync", *args])


def test_uses_ignore_rules_from_before_merge(tmp_path, monkeypatch):
    template, project = template_project(
        tmp_path, {".syncignore": "local.txt\n", "local.txt": "local content\n"}
    )
    commit_files(
        template,
        {".syncignore": "# Updated rules\n", "local.txt": "template content\n"},
        "Change rules and file together",
    )

    result = run_sync(project, monkeypatch)

    assert result.exit_code == 0, result.output
    assert Path(project.working_dir, "local.txt").read_text() == "local content\n"
    assert Path(project.working_dir, ".syncignore").read_text() == "# Updated rules\n"


def test_conflicts_are_reported_after_protected_paths_are_restored(
    tmp_path, monkeypatch
):
    template, project = template_project(
        tmp_path,
        {
            ".syncignore": "protected.txt\n",
            "protected.txt": "old\n",
            "shared.txt": "old\n",
        },
    )
    commit_files(
        project, {"protected.txt": "local\n", "shared.txt": "local\n"}, "Local edits"
    )
    commit_files(
        template,
        {"protected.txt": "remote\n", "shared.txt": "remote\n"},
        "Template edits",
    )

    result = run_sync(project, monkeypatch)

    assert result.exit_code == 1
    assert "Unresolved merge conflicts" in result.output
    assert "Sync complete" not in result.output
    assert set(project.index.unmerged_blobs()) == {"shared.txt"}
    assert Path(project.working_dir, "protected.txt").read_text() == "local\n"


def test_resolved_merge_must_be_committed_before_resync(tmp_path, monkeypatch):
    template, project = template_project(
        tmp_path, {".syncignore": "protected.txt\n", "protected.txt": "old\n"}
    )
    commit_files(project, {"protected.txt": "local\n"}, "Local edit")
    commit_files(template, {"protected.txt": "remote\n"}, "Template edit")
    result = run_sync(project, monkeypatch)
    assert result.exit_code == 0, result.output
    assert not project.index.unmerged_blobs()
    assert Path(project.git_dir, "MERGE_HEAD").is_file()

    with patch.object(GitManager, "fetch_template") as fetch:
        result = run_sync(project, monkeypatch)
        assert result.exit_code == 1
        assert "Finish or abort" in result.output
        fetch.assert_not_called()

    project.git.commit("--no-edit")
    result = run_sync(project, monkeypatch)
    assert result.exit_code == 0
    assert "Already up to date" in result.output


def test_up_to_date_sync_preserves_empty_directories(tmp_path, monkeypatch):
    _, project = template_project(tmp_path, {".syncignore": "generated/\n"})
    directory = Path(project.working_dir, "generated", "empty")
    directory.mkdir(parents=True)
    original_head = project.head.commit

    result = run_sync(project, monkeypatch)

    assert result.exit_code == 0
    assert "Already up to date" in result.output
    assert directory.is_dir()
    assert project.head.commit == original_head
    assert not Path(project.git_dir, "MERGE_HEAD").exists()


def test_remove_only_new_empty_directories(tmp_path, monkeypatch):
    template, project = template_project(tmp_path, {".syncignore": "generated/\n"})
    existing = Path(project.working_dir, "generated", "existing")
    existing.mkdir(parents=True)
    commit_files(
        template,
        {"generated/existing/new.txt": "new\n", "generated/new/deep/file.txt": "new\n"},
        "Add generated files",
    )

    result = run_sync(project, monkeypatch)

    assert result.exit_code == 0, result.output
    assert existing.is_dir()
    assert not any(existing.iterdir())
    assert not Path(project.working_dir, "generated", "new").exists()
    assert not project.index.unmerged_blobs()


def test_ignored_local_file_is_not_overwritten(tmp_path, monkeypatch):
    template, project = template_project(tmp_path, {".gitignore": "cache.txt\n"})
    cache = Path(project.working_dir, "cache.txt")
    cache.write_text("local cache\n")
    (Path(template.working_dir) / "cache.txt").write_text("versioned cache\n")
    template.git.add("-f", "cache.txt")
    template.git.commit("-m", "Track cache")

    result = run_sync(project, monkeypatch)

    assert result.exit_code == 1
    assert cache.read_text() == "local cache\n"
    assert not Path(project.git_dir, "MERGE_HEAD").exists()


def test_ignored_directory_contents_survive_an_incoming_file(tmp_path, monkeypatch):
    template, project = template_project(tmp_path, {".gitignore": "generated/\n"})
    local_file = Path(project.working_dir, "generated", "local.txt")
    local_file.parent.mkdir()
    local_file.write_text("local\n")
    commit_files(template, {"generated": "template file\n"}, "Add template file")

    result = run_sync(project, monkeypatch)

    assert result.exit_code == 1
    assert "collide with ignored local files" in result.output
    assert local_file.read_text() == "local\n"


def test_protected_file_and_directory_type_changes(tmp_path, monkeypatch):
    template, project = template_project(
        tmp_path,
        {
            ".syncignore": "layout\nstorage/\n",
            "layout": "local file\n",
            "storage/keep.txt": "local directory\n",
        },
    )
    root = Path(template.working_dir)
    (root / "layout").unlink()
    (root / "storage" / "keep.txt").unlink()
    (root / "storage").rmdir()
    commit_files(
        template,
        {"layout/new.txt": "new\n", "storage": "new file\n"},
        "Change path types",
    )

    result = run_sync(project, monkeypatch)

    assert result.exit_code == 0, result.output
    assert Path(project.working_dir, "layout").read_text() == "local file\n"
    assert (
        Path(project.working_dir, "storage", "keep.txt").read_text()
        == "local directory\n"
    )
    assert not project.index.unmerged_blobs()


def test_protected_filenames_are_literal(tmp_path, monkeypatch):
    template, project = template_project(
        tmp_path,
        {
            ".syncignore": "report\\[1\\].txt\nwith space.txt\n",
            "report[1].txt": "old\n",
            "report1.txt": "old\n",
            "with space.txt": "old\n",
        },
    )
    commit_files(
        template,
        {"report[1].txt": "new\n", "report1.txt": "new\n", "with space.txt": "new\n"},
        "Update files",
    )

    result = run_sync(project, monkeypatch)

    assert result.exit_code == 0, result.output
    assert Path(project.working_dir, "report[1].txt").read_text() == "old\n"
    assert Path(project.working_dir, "report1.txt").read_text() == "new\n"
    assert Path(project.working_dir, "with space.txt").read_text() == "old\n"


@pytest.mark.parametrize(
    ("patterns", "path"),
    [
        ("generated/\n!generated/keep.txt\n", "generated/keep.txt"),
        ("generated/*\n!generated/keep.txt\n", "generated/keep.txt"),
        ("generated/*\n!generated/open/\n", "generated/open/keep.txt"),
        ("*.txt\n!/keep.txt\n", "keep.txt"),
        ("/generated/\n", "other/generated/file.txt"),
    ],
)
def test_syncignore_matches_git_negation_rules(tmp_path, patterns, path):
    repo = Repo.init(tmp_path / "rules")
    root = Path(repo.working_dir)
    (root / ".gitignore").write_text(patterns)
    (root / ".syncignore").write_text(patterns)
    try:
        repo.git.check_ignore("--no-index", "--quiet", "--", path)
    except GitCommandError as exc:
        assert exc.status == 1
        ignored_by_git = False
    else:
        ignored_by_git = True
    assert is_ignored(path, get_syncignore_spec(root)) == ignored_by_git


def test_syncignore_accepts_utf8_bom(tmp_path):
    (tmp_path / ".syncignore").write_text("local.txt\n", encoding="utf-8-sig")
    assert is_ignored("local.txt", get_syncignore_spec(tmp_path))


def test_default_branch_and_read_only_preview(tmp_path, monkeypatch):
    template, project = template_project(
        tmp_path,
        {".syncignore": "protected.txt\n", "protected.txt": "old\n"},
        branch="develop",
    )
    template.git.checkout("-b", "feature")
    commit_files(template, {"feature.txt": "feature\n"}, "Feature change")
    template.git.checkout("develop")
    commit_files(
        template,
        {"protected.txt": "new\n", "develop.txt": "develop\n"},
        "Default branch update",
    )
    original_head = project.head.commit
    original_index = project.git.ls_files("--stage", "-z")

    preview = run_sync(project, monkeypatch, "--dry-run")
    assert preview.exit_code == 0, preview.output
    assert "template/develop" in preview.output
    assert "'protected.txt' (protected)" in preview.output
    assert "'develop.txt' (merge)" in preview.output
    assert "feature.txt" not in preview.output
    assert not Path(project.working_dir, "develop.txt").exists()
    assert project.head.commit == original_head
    assert project.git.ls_files("--stage", "-z") == original_index
    assert not Path(project.git_dir, "MERGE_HEAD").exists()

    preview = run_sync(project, monkeypatch, "--dry-run", "--branch", "feature")
    assert preview.exit_code == 0, preview.output
    assert "template/feature" in preview.output
    assert "feature.txt" in preview.output

    result = run_sync(project, monkeypatch)
    assert result.exit_code == 0, result.output
    assert Path(project.working_dir, "develop.txt").read_text() == "develop\n"


def test_update_remote_preserves_settings_and_tracking_refs(tmp_path):
    _, project = template_project(tmp_path, {"README.md": "hello\n"})
    ref = project.refs["template/main"].commit
    project.git.config("remote.template.tagOpt", "--no-tags")

    GitManager.setup_remote(
        "https://example.com/new-template.git", Path(project.working_dir)
    )

    assert project.remote("template").url == "https://example.com/new-template.git"
    assert project.git.config("--get", "remote.template.tagOpt") == "--no-tags"
    assert project.refs["template/main"].commit == ref
    assert project.active_branch.tracking_branch() is None


def test_cli_checks_dirty_worktree_before_fetch(tmp_path, monkeypatch):
    _, project = template_project(tmp_path, {"README.md": "hello\n"})
    Path(project.working_dir, "local.txt").write_text("local\n")
    with patch.object(GitManager, "fetch_template") as fetch:
        result = run_sync(project, monkeypatch)
    assert result.exit_code == 1
    assert "Working directory is not clean" in result.output
    fetch.assert_not_called()


def test_cli_errors_are_clean_for_missing_repository_or_invalid_destination(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    result = runner.invoke(app, ["sync"])
    assert result.exit_code == 1
    assert "Error:" in result.output
    (tmp_path / "file.txt").write_text("existing file\n")
    result = runner.invoke(app, ["init", "gh:owner/repo", "file.txt"])
    assert result.exit_code == 1
    assert "not an empty directory" in result.output
