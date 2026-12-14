"""An intake whose recorded repo no decompose can sync: inside the worktrees root, or not on the host."""

from collections.abc import Mapping
from pathlib import PurePosixPath

BAD_REPO_CAUSE = "decompose_bad_repo"


def bad_repo_reason(repo: str, worktrees_root: str, exists_on_host: bool) -> str | None:
    """Why `repo` cannot be synced, naming it; None for an empty or usable repo. Only the root's own path parts count as under it."""
    if not repo:
        return None
    root = PurePosixPath(worktrees_root)
    path = PurePosixPath(repo)
    if worktrees_root and (path == root or root in path.parents):
        return f"repo {repo} is inside the worktrees root {worktrees_root}, not a checkout a decompose can sync"
    if not exists_on_host:
        return f"repo {repo} does not exist on the host"
    return None


def bad_repo_facts(repos: Mapping[str, str], worktrees_root: str, exists: Mapping[str, bool]) -> dict[str, str]:
    """Intake path to its reason, for each intake in `repos` whose repo is bad; an intake missing from `exists` is taken to exist."""
    reasons = {path: bad_repo_reason(repo, worktrees_root, exists.get(path, True)) for path, repo in repos.items()}
    return {path: reason for path, reason in reasons.items() if reason is not None}
