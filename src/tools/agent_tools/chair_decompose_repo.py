"""An intake whose recorded repo no decompose can sync: one inside the worktrees root, where a lane's clone lives."""

from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import cast

BAD_REPO_CAUSE = "decompose_bad_repo"
DEFAULT_WORKTREES_ROOT = "~/worktrees"


def worktrees_root_setting(cartridge: Mapping[str, object]) -> str:
    """The `landing_areas.worktree_root` a lane creates its worktrees under, as the cartridge states it."""
    areas = cartridge.get("landing_areas")
    root = cast("Mapping[str, object]", areas).get("worktree_root") if isinstance(areas, Mapping) else None
    return root if isinstance(root, str) and root else DEFAULT_WORKTREES_ROOT


def bad_repo_reason(repo: str, worktrees_root: str) -> str | None:
    """Why `repo` cannot be synced, naming it; None for an empty or usable repo. Only the root's own path parts count as under it."""
    if not repo or not worktrees_root:
        return None
    root = PurePosixPath(worktrees_root)
    path = PurePosixPath(repo)
    if path == root or root in path.parents:
        return f"repo {repo} is inside the worktrees root {worktrees_root}, not a checkout a decompose can sync"
    return None
