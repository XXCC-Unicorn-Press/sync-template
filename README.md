# sync-template

`sync-template` is a CLI tool designed for managing and synchronizing projects derived from template repositories. It helps you seamlessly merge updates from the template project into your existing project while protecting your local modifications using `.syncignore`.

## Core Features

- **Rapid Initialization**: Quickly create new projects from a template repository using `git clone --depth 1`.
- **Auto-configuration**: Automatically sets the template repository as a remote named `template`.
- **Shortcut Support**: Use `gh:<owner>/<repo>` for GitHub or `glab:<owner>/<repo>` for GitLab shortcuts.
- **Smart Synchronization**: Detects the template's default branch, fetches updates, and merges them without committing (supports unrelated histories).
- **.syncignore Protection**: Uses the project's rules from before the merge to preserve protected files and directories, including during conflicts.
- **Safety Checks**: Requires a clean working tree and checks for in-progress Git operations and ignored local files that incoming changes could overwrite.
- **Merge Preview**: Shows incoming template changes and protected paths without modifying the working tree or index.

## Installation

Ensure your system has [uv](https://docs.astral.sh/uv/) and Git installed. uv can manage the required Python version (3.13+).

To install from PyPI:
```bash
uv tool install sync-template
```

To install from source:
```bash
git clone https://github.com/XXCC-Unicorn-Press/sync-template.git
cd sync-template
uv tool install .
```

## Usage

### 1. Initialize a New Project

Create a new project from a Git template repository:

```bash
sync-template init gh:user/my-python-template my-new-project
```

Or initialize within an **existing repository** by adding the `template` remote:

```bash
cd my-existing-repo
sync-template init gh:user/my-python-template --existing
```

Running `init --existing` again updates the existing template URL while preserving its other remote settings.

The `init` command supports:
- Full HTTPS URLs: `https://github.com/user/repo.git`
- SSH URLs: `git@github.com:user/repo.git`
- GitHub shortcuts: `gh:user/repo`
- GitLab shortcuts: `glab:user/repo`

### 2. Configure Ignore Rules

Create a `.syncignore` file in the project root. Rules use Git's ignore syntax, including `!` negations and directory matching.

Example:
```text
# Ignore configuration files
config.json
# Ignore the entire content directory (including additions, modifications, and deletions)
content/
# Ignore specific local-only scripts
scripts/local_only.sh
```

To protect a directory's contents except for one file, use `content/*` followed by `!content/public.txt`. An excluded parent directory prevents re-including a file beneath it.

Rules are loaded before each merge. If the template changes `.syncignore`, the new rules take effect on the next sync. Removing an ignore rule does not replay previously merged template changes.

### 3. Sync Updates

When the template repository has updates, run the following in your project root:

```bash
sync-template sync
```

By default, it syncs the template repository's current default branch. To sync a different branch, use the `--branch` parameter:

```bash
sync-template sync --branch develop
```

Preview incoming template changes first:

```bash
sync-template sync --dry-run
```

The preview fetches template refs and lists incoming additions, modifications, and deletions relative to the common ancestor. It marks paths protected by `.syncignore` and leaves the working tree and index unchanged. The actual merge can still require conflict resolution.

Review and commit a successful merge. If any conflicts remain, the command exits with status 1 and lists the unresolved paths. Resolve them before committing, or run `git merge --abort` to abandon the merge.

## How It Works

1. **Workflow Check**: Requires a checked-out branch with an initial commit, a clean working tree, and no unfinished merge, rebase, or cherry-pick.
2. **Fetch Updates**: Fetches template branches and removes stale tracking refs. If the selected template commit is already included in the project, the command reports that it is up to date.
3. **Merge Preparation**: Loads the current `.syncignore` rules and checks for incoming changes that collide with ignored untracked local files.
4. **Merge Attempt**: Merges the selected template commit with `--no-commit`, `--no-ff`, and `--allow-unrelated-histories`.
5. **Apply Ignore Logic**: Restores changed protected paths from the pre-merge commit using Git's index and working tree operations. New protected files are removed, and only empty directories created during the sync are cleaned up. If a file/directory replacement conflicts with a protected local path, preserving the local path takes precedence.
6. **Finalization**: Reports whether conflicts remain and leaves the merge ready for review and commit.

## Development & Contribution

This project uses uv for dependency management and builds. Run `uv sync --locked` from the project root to set up the development environment.

- **Run CLI**: `uv run sync-template --help`
- **Run Tests**: `uv run pytest`
- **Linting Check**: `uv run ruff check .`
- **Format Code**: `uv run ruff format .`
- **Install Git Hooks**: `uv run pre-commit install --hook-type pre-commit --hook-type pre-push`
- **Build Package**: `uv build`

## License

This project is licensed under the [MIT License](LICENSE).
