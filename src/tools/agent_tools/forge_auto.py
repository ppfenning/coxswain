"""The auto forge: each repository's own forge, from its `origin`.

A repository whose `origin` is on github.com lands through `forge_github`, with a
pull request and its checks. One whose `origin` is on the host of `FORGEJO_BASE_URL` lands through
`forge_forgejo`. Any other repository, including one with no remote
at all, lands through `forge_local`: its own checks are the gate and the default
branch moves by a fast-forward. One profile can then hold both kinds of project.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agent_tools import bounded_run, forge, forge_forgejo, forge_github, forge_local
from agent_tools.forge import ForgeNotSupported

__all__ = [
    "find_branch_prs",
    "find_open_prs",
    "forge_of",
    "mark_draft",
    "mark_ready",
    "merge",
    "merge_state",
    "open_pr",
    "poll_checks",
    "pr_state",
    "pr_url",
    "push",
    "retarget",
    "update_branch",
    "update_pr",
    "wait_checks",
]


def _forge_for_url(url: str, env: Mapping[str, str]):
    """`forge_forgejo` when `url` is on the host of `FORGEJO_BASE_URL`, `forge_github` for github.com, else `forge_local`."""
    host = forge_forgejo.origin_host(url)
    if host is not None and host == forge_forgejo.url_host(env.get(forge_forgejo.BASE_URL_ENV, "")):
        return forge_forgejo
    return forge_github if "github.com" in url else forge_local


def forge_of(repo: Path | str):
    """The forge of `origin`: forgejo on the `FORGEJO_BASE_URL` host, github on github.com, else local (no origin included)."""
    done = bounded_run.completed(["git", "-C", str(repo), "remote", "get-url", "origin"], capture_output=True, text=True)
    url = done.stdout.strip() if done.returncode == 0 else ""
    return _forge_for_url(url, os.environ)


def find_open_prs(repo: Path | str, branch: str) -> list[int] | str:
    return forge_of(repo).find_open_prs(Path(repo), branch)


def find_branch_prs(repo: Path | str, branch: str) -> list[dict] | str:
    return forge.branch_prs(forge_of(repo), Path(repo), branch)


def push(repo: Path | str, branch: str, expected_tip: str | None = None) -> tuple[bool, str]:
    lease = {"expected_tip": expected_tip} if expected_tip else {}
    return forge_of(repo).push(Path(repo), branch, **lease)


def open_pr(repo: Path | str, title: str, body: str, *, head: str | None = None, base: str | None = None, draft: bool = False) -> tuple[bool, str]:
    # draft is forwarded only when set, so a forge from before it existed still opens a plain PR
    extra = {"draft": True} if draft else {}
    return forge_of(repo).open_pr(Path(repo), title, body, head=head, base=base, **extra)


def update_pr(repo: Path | str, title: str, body: str, *, head: str) -> tuple[bool, str]:
    return forge_of(repo).update_pr(Path(repo), title, body, head=head)


def mark_ready(repo: Path | str, *, head: str) -> tuple[bool, str]:
    return forge_of(repo).mark_ready(Path(repo), head=head)


def mark_draft(repo: Path | str, *, head: str) -> tuple[bool, str]:
    return forge_of(repo).mark_draft(Path(repo), head=head)


def retarget(repo: Path | str, branch: str, base: str) -> tuple[bool, str]:
    return forge_of(repo).retarget(Path(repo), branch, base)


def pr_state(url: str) -> dict[str, object]:
    return forge.pr_state(_forge_for_url(url, os.environ), url)


def pr_url(repo: Path | str, number: int) -> str | None:
    fn = getattr(forge_of(repo), "pr_url", None)
    return fn(Path(repo), number) if callable(fn) else None


def wait_checks(repo: Path | str, timeout_s: float, *, ref: str = "HEAD") -> tuple[bool, str]:
    return forge_of(repo).wait_checks(Path(repo), timeout_s, ref=ref)


def poll_checks(repo: Path | str, *, ref: str = "HEAD", memo: Mapping[str, Any] | None = None) -> tuple[str, str, dict]:
    return forge_of(repo).poll_checks(Path(repo), ref=ref, memo=memo)


def merge_state(pr: int, *, repo: Path | str | None = None) -> str:
    if repo is None:
        raise ForgeNotSupported("auto forge: a PR number alone does not name a repository, so it cannot pick a forge")
    return forge_of(repo).merge_state(pr, repo=repo)


def update_branch(pr: int, *, repo: Path | str | None = None) -> None:
    if repo is None:
        raise ForgeNotSupported("auto forge: a PR number alone does not name a repository, so it cannot pick a forge")
    forge_of(repo).update_branch(pr, repo=repo)


def merge(repo: Path | str, step: Mapping[str, Any]) -> tuple[bool, str]:
    return forge_of(repo).merge(Path(repo), step)
