"""The routing fetch of origin for one checkout, serialised by a file lock in its git directory.

Two launches on one host fetch the same checkout at once; git then fails one of them with "cannot lock ref". The lock
`cox-fetch.lock` makes the second caller wait, and a short retry covers a fetch started outside this helper."""

from __future__ import annotations

import fcntl
import time
from collections.abc import Callable
from pathlib import Path

from harness.ref_lock_fault import REF_LOCK_TEXT

Run = Callable[[list[str]], tuple[int, str]]

LOCK_NAME = "cox-fetch.lock"
RETRIES = 3
BACKOFF_BASE_SECONDS = 0.2


# git 2.53 reports the same two-fetchers race as "fetching ref <ref> failed: reference already exists".
_RACED_REF_TEXT = "failed: reference already exists"


def is_ref_lock_failure(out: str) -> bool:
    """True when git's output says another fetch held or raced it for a ref, the one failure a retry can cure."""
    lowered = out.lower()
    return REF_LOCK_TEXT in lowered or ("fetching ref" in lowered and _RACED_REF_TEXT in lowered)


def backoff_seconds(retry: int) -> float:
    """The wait before retry number `retry` (1 is the first): 0.2, 0.4, 0.8 seconds, doubling."""
    return BACKOFF_BASE_SECONDS * 2 ** (max(retry, 1) - 1)


def next_wait(code: int, out: str, retry: int) -> float | None:
    """Seconds to wait before retry number `retry` after a fetch that gave `code` and `out`; None when it is not to be retried."""
    return backoff_seconds(retry) if code != 0 and is_ref_lock_failure(out) and retry <= RETRIES else None


def git_dir_of(repo: str, run: Run) -> Path | None:
    """Edge. The absolute git directory of `repo` when `run` reports one that exists on this host, else None."""
    code, out = run(["git", "-C", repo, "rev-parse", "--absolute-git-dir"])
    path = Path(out.strip()) if code == 0 and out.strip() else None
    return path if path is not None and path.is_dir() else None


def fetch_once(repo: str, run: Run) -> tuple[int, str]:
    """Edge. One `git fetch origin` in `repo`, holding the exclusive lock in its git directory for the fetch only.

    Blocks while another caller holds the lock. With no local git directory the fetch runs unlocked."""
    argv = ["git", "-C", repo, "fetch", "origin"]
    git_dir = git_dir_of(repo, run)
    if git_dir is None:
        return run(argv)
    with (git_dir / LOCK_NAME).open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            return run(argv)
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def fetch_origin(repo: str, run: Run, sleep: Callable[[float], None] = time.sleep) -> tuple[int, str]:
    """Edge. `git fetch origin` in `repo` under the checkout's fetch lock; its exit code and output.

    A ref-lock failure is retried up to RETRIES times with a growing wait, the lock released while waiting;
    the last result is returned unchanged once the retries are spent. Any other failure returns at once."""
    code, out = fetch_once(repo, run)
    retry = 1
    while (wait := next_wait(code, out, retry)) is not None:
        sleep(wait)
        code, out = fetch_once(repo, run)
        retry += 1
    return code, out
