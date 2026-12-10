"""The forge registry: where a land's push, pull request, checks and merge go.

A forge is a module that defines these five functions. Each returns
`(ok: bool, detail: str)` except the first. A sixth, `pr_state`, is optional.

    find_open_prs(repo: Path, branch: str) -> list[int] | str
        Numbers of the open PRs whose head is `branch`, or the reason they
        could not be listed.
    push(repo: Path, branch: str)
        Publish `branch` from `repo`; `detail` is the branch on success.
    open_pr(repo: Path, title: str, body: str, *, head=None, base=None)
        Open a PR from `head` into `base`, or from the checked-out branch when
        they are None; `detail` is its address.
    wait_checks(repo: Path, timeout_s: float, *, ref="HEAD")
        Block until the checks of `ref`'s commit are green, failed, or
        `timeout_s` passes.
    merge(repo: Path, step: dict)
        Merge the PR of `step["branch"]` and delete its branch; `step` is the
        plan step. Updates the local default branch. A repo on any branch but
        `step["branch"]` keeps its checkout; a repo on `step["branch"]` ends on
        the default branch, since git cannot delete a checked-out branch.

    poll_checks(repo: Path, *, ref="HEAD", memo=None) -> (state, detail, memo)
        One read of `ref`'s checks, no wait: `green`, `pending`, `failed`,
        `rerun` when a failure was rerun, or `error` when the checks stayed
        unreadable. `memo` is what earlier polls saw of this commit
        (`land.poll_memo`), handed back updated, so the bounds `wait_checks`
        keeps in its loop hold across the lander's passes. A forge without it
        is waited on with `wait_checks`, as before.

    pr_state(url: str) -> dict
        `{"state": "open" | "merged" | "closed" | "unknown", "merged_at": UTC
        ISO string or None}` for the PR at `url`. Never raises. Callers reach it
        through this module's `pr_state(module, url)`, which answers `unknown`
        for a forge without a pull-request host or without this function.

    list_open_prs_by_prefix(repo: Path, prefix: str) -> list[dict] | str
        `{"number", "head"}` per open PR whose head starts with `prefix`, or the
        reason they could not be listed. A listing that may be cut off is a reason.
    find_branch_prs(repo: Path, branch: str) -> list[dict] | str
        `{"number", "state"}` per PR of any state headed at `branch`, `state` being
        `open`, `merged` or `closed`; or the reason they could not be listed. A forge
        with it also takes `push(repo, branch, expected_tip=...)`, a lease on that tip.
        The land uses both to replace a branch only closed PRs left behind.
    close_pr(repo: Path, number: int, comment: str) -> (ok, detail)
        Post `comment`, then close PR `number`; `(True, "already closed")` when it is.
    delete_branch(repo: Path, branch: str) -> (ok, detail)
        Delete `branch` on the host; `(True, "already gone")` when it is missing.
        Callers reach these three through this module's dispatchers of the same
        names, which answer a "not supported" reason or `(False, reason)` for a
        forge without them.

    green_commits(repo: Path, candidates: Sequence[str]) -> tuple[str, ...] | str
        The commits among `candidates` (newest first) whose CI passed, or why that
        could not be read. The edge upgrade asks the forge of its checkout's origin
        (`forge_auto.forge_of`); for a forge without it, it asks `gh run list`.

    merge_state(pr: int, *, repo=None) -> str
        GitHub's `mergeStateStatus` for PR `pr`, unchanged and upper case: CLEAN,
        BEHIND, DIRTY, BLOCKED, UNSTABLE and the rest. Raises `ForgeError` when it
        cannot be read. `repo` is the repository the call runs in, so the host's tool finds its remote.
    update_branch(pr: int, *, repo=None) -> None
        Merge the base branch into the head of PR `pr`. Raises `ForgeError`, with
        the host's message, on failure.

    A forge with no pull-request host raises `ForgeNotSupported` from `merge_state`
    and `update_branch`.

`open_pr` and `wait_checks` must accept the keywords above; `missing_refs`
names a forge that predates them, so a land can refuse before its first step.

The profile's `forge` key names the forge and `DEFAULT` applies when it is
absent. `agent_tools.forge_<name>` is built in (`local`, `github`, and `auto`,
which picks one of those two per repository from its `origin`); a package can
register more under the `coxswain.forges` entry-point group.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import inspect
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Protocol, cast

DEFAULT = "local"
ENTRY_POINT_GROUP = "coxswain.forges"


class ForgeError(Exception):
    """A forge operation that returns a value or nothing failed; the message is the host's own."""


class ForgeNotSupported(ForgeError):
    """The forge has no pull-request host, so the operation has no meaning for it."""


class ForgeModule(Protocol):
    """A forge module as the lander calls it: the five functions of the registry, and `pr_state`."""

    def find_open_prs(self, repo: Path, branch: str) -> Sequence[object] | str: ...

    def push(self, repo: Path, branch: str) -> tuple[bool, str]: ...

    def open_pr(self, repo: Path, title: str, body: str, *, head: str | None = None,
                base: str | None = None) -> tuple[bool, str]: ...

    def wait_checks(self, repo: Path, timeout_s: float, *, ref: str = "HEAD") -> tuple[bool, str]: ...

    def merge(self, repo: Path, step: Mapping[str, object]) -> tuple[bool, str]: ...

    def pr_state(self, url: str) -> Mapping[str, object]: ...


def forge_name(profile: Mapping[str, object]) -> str:
    return str(profile.get("forge") or DEFAULT)


REF_KEYWORDS = {"open_pr": ("head", "base"), "wait_checks": ("ref",)}


def missing_refs(module) -> list[str]:
    """`fn(keyword)` for each ref keyword a forge's function does not accept; empty for a current forge."""
    def accepts(fn, name: str) -> bool:
        params = inspect.signature(fn).parameters
        return name in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    return [f"{fn}({name})" for fn, names in REF_KEYWORDS.items() for name in names
            if not accepts(getattr(module, fn), name)]


def pr_state(module: object, url: str) -> dict[str, object]:
    """`module.pr_state(url)`, or `unknown` for a forge that has no such function."""
    fn = getattr(module, "pr_state", None)
    return fn(url) if fn else {"state": "unknown", "merged_at": None}


NOT_SUPPORTED = "not supported by this forge"


def list_open_prs_by_prefix(module, repo, prefix: str) -> list[dict] | str:
    """`module.list_open_prs_by_prefix(repo, prefix)`, or a reason for a forge that has no such function."""
    fn = getattr(module, "list_open_prs_by_prefix", None)
    return fn(repo, prefix) if fn else NOT_SUPPORTED


def branch_prs(module: object, repo: Path | str, branch: str) -> list[dict[str, object]] | str:
    """`module.find_branch_prs(repo, branch)`, or a reason for a forge that has no such function."""
    if callable(fn := getattr(module, "find_branch_prs", None)):
        return cast("list[dict[str, object]] | str", fn(repo, branch))
    return NOT_SUPPORTED


def close_pr(module, repo, number: int, comment: str) -> tuple[bool, str]:
    """`module.close_pr(repo, number, comment)`, or `(False, reason)` for a forge that has no such function."""
    fn = getattr(module, "close_pr", None)
    return fn(repo, number, comment) if fn else (False, NOT_SUPPORTED)


def delete_branch(module: object, repo: Path | str, branch: str) -> tuple[bool, str]:
    """`module.delete_branch(repo, branch)`, or `(False, reason)` for a forge that has no such function."""
    fn = getattr(module, "delete_branch", None)
    return fn(repo, branch) if fn else (False, NOT_SUPPORTED)


def forge_for(name: str) -> ForgeModule | None:
    """The built-in `agent_tools.forge_<name>`, else the forge an installed package registers under `coxswain.forges`; None for neither."""
    try:
        return cast(ForgeModule, importlib.import_module(f"agent_tools.forge_{name}"))  # a dynamic import: no stub to check
    except ImportError:
        pass
    registered = [ep for ep in importlib.metadata.entry_points(group=ENTRY_POINT_GROUP) if ep.name == name]
    return registered[0].load() if registered else None
