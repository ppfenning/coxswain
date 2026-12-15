"""The maintainer's release edge, moved out of the published `cox dev` group:
`uv run --frozen python -m devtools release|release-check|notes-draft|backfill-github-releases|commands`,
run from the coxswain checkout (`--frozen`, or the version bump rewrites uv.lock
and the release refuses a dirty checkout). Dash and the Homebrew tap are read
from checkouts beside it (`--root`, default the checkout's parent) or from
`--checkout dash=PATH` / `--checkout homebrew-coxswain=PATH`."""

from __future__ import annotations

import argparse
import contextlib
import importlib.metadata
import importlib.util
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.request
from collections.abc import Callable, Collection, Mapping
from pathlib import Path

from agent_tools import release_version
from devtools import (
    release,
    release_check,
    release_check_cli,
    release_check_index,
    release_check_manifest,
    release_check_notes,
    release_check_pages,
    release_check_readmes,
    release_clean,
    release_migrations,
    release_notes_blanks,
    release_notes_draft,
    release_notes_index,
    release_notes_opener,
    release_notes_prs,
    release_pr_checks,
    release_progress,
    release_rehearsal_gate,
    release_resume,
)

# the umbrella's own README is not the command table's; render tools' by default
TOOLS_README = Path(__file__).resolve().parent.parent / "src" / "tools" / "README.md"
# the canonical clean checker; the release runs it over every tree it pins
CHECK_CLEAN = Path(__file__).resolve().parent.parent / ".github" / "check_clean.py"

_runs_verdict = release_pr_checks.runs_verdict
_await_checks = release_pr_checks.await_checks
_await_required = release_pr_checks.await_required


def _read_text_or_none(p: Path):
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        return None


def _load_manifest(path: Path) -> dict | None:
    """The parsed manifest, or None on a missing or unparseable file — never
    a traceback; the caller turns None into a named, exit-2 refusal."""
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return None


# `gh pr checks --watch` waits out a whole CI run, so the release's own runner has the longest bound; a git call that
# only reads a ref or a status has a short one.
_RUN_SECONDS = 3600
_GIT_SECONDS = 120
_ARCHIVE_SECONDS = 600


def _bounded(argv: list, cwd: str | None, seconds: float, text: bool = True) -> subprocess.CompletedProcess:
    """`subprocess.run` with captured output and a `seconds` bound; a call that runs past it exits 124, naming it."""
    try:
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=text, timeout=seconds)
    except subprocess.TimeoutExpired:
        message = f"timed out after {seconds:.0f}s: {' '.join(map(str, argv))}"
        return subprocess.CompletedProcess(argv, 124, "" if text else b"", message if text else message.encode())


def _real_run(argv: list, cwd: str | None) -> tuple:
    """The subprocess wrapper `install_exec.execute` calls at the edge;
    stdout and stderr are folded together since the caller only prints."""
    result = _bounded(argv, cwd, _RUN_SECONDS)
    return result.returncode, result.stdout + result.stderr


def _remote_tags(repo: str) -> list[str] | None:
    """The tags on `repo`'s GitHub remote, or None when git could not read the
    remote. None is not `[]`: the planner refuses on None, so an unreachable or
    misnamed remote can never look like a clean one."""
    result = _bounded(["git", "ls-remote", "--tags", f"https://github.com/{repo}.git"], None, _GIT_SECONDS)
    return None if result.returncode != 0 else release.parse_ls_remote(result.stdout)


_RELEASE_DETAIL = {
    "refuse": lambda step: step["detail"],
    "note": lambda step: step["detail"],
    "tag": lambda step: f"{step['repo']} -> {step['tag']}",
    "bump_version": lambda step: f"pyproject.toml, uv.lock, manifest.toml {step['from']} -> {step['to']} on {step['branch']}",
    "bump_cargo": lambda step: f"Cargo.toml {step['from']} -> {step['to']} on {step['branch']}",
    "bump_pyproject": lambda step: f"pyproject.toml {step['from']} -> {step['to']} on {step['branch']}",
    "push": lambda step: step["branch"],
    "pr_create": lambda step: step["title"],
    "wait_checks": lambda step: "gh pr checks --watch",
    "merge": lambda step: "gh pr merge --squash, then pull the default branch",
    "notes": lambda step: step["path"],
    "commit_index": lambda step: f"{' '.join(step['paths'])} on {step['branch']}",
    "tag_self": lambda step: step["tag"],
    "release_branch": lambda step: f"cut {step['branch']} from the rehearsed origin commit",
    "merge_back": lambda step: f"merge {step['branch']} back into the default branch",
    "wait_workflows": lambda step: step["tag"],
    "pinned": lambda step: step["tag"],
    "tap_formula_pr": lambda step: f"{step['repo']} {step['path']} from {step['index_url']}",
    "rejoin": lambda step: f"{step['from']} -> {step['tag']} ({step['commits']} commits)",
    "github_release": lambda step: (f"{step['repo']} -> "
        f"{' '.join(release.github_release_create_argv(step['tag'], step['title'], step['notes_path']))}"),
}


def _release_detail(step: dict) -> str:
    """One line of detail per step kind; an unknown kind shows itself rather than raising."""
    fmt = _RELEASE_DETAIL.get(step["kind"])
    return fmt(step) if fmt is not None else str(step)


def _default_branch(directory: str, run) -> str:
    """`directory`'s default branch, read from `origin/HEAD` — `"main"` when
    that symbolic ref can't be read (a plain checkout with no such ref set,
    or a directory the fake runner in tests never populated one for)."""
    ref_rc, ref_out = run(["git", "-C", directory, "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], None)
    return ref_out.strip().rsplit("/", 1)[-1] if ref_rc == 0 and ref_out.strip() else "main"


def _tap_branch_base(directory: str, run) -> tuple[bool, str]:
    """`(True, "origin/<default>")` once `git fetch origin` succeeds in the tap
    checkout, else `(False, detail)`. The formula bump branches from that
    fetched ref, never the local HEAD: the 0.22.0 cut branched from a clone
    still on the 0.20.0 formula and conflicted with master at 0.21.0. A failed
    fetch refuses rather than trusting the remote-tracking refs already cached."""
    fetch_rc, fetch_out = run(release.fetch_argv(directory), None)
    if fetch_rc != 0:
        return False, fetch_out.strip() or "fetch origin failed"
    return True, f"origin/{_default_branch(directory, run)}"


def _commits(n: int) -> str:
    return f"{n} commit" + ("" if n == 1 else "s")


def sync_refusal(ahead: int, behind: int, ref: str) -> str | None:
    """None when HEAD is level with `ref`, else a phrase naming how far apart they are."""
    if ahead == 0 and behind == 0:
        return None
    if behind == 0:
        return f"ahead of {ref} by {_commits(ahead)}"
    if ahead == 0:
        return f"behind {ref} by {_commits(behind)}"
    return f"ahead of {ref} by {_commits(ahead)} and behind by {_commits(behind)}"


def parse_counts(out: str) -> tuple[int, int] | None:
    """`(ahead, behind)` from `rev-list --left-right --count HEAD...<ref>` stdout:
    the first line that is exactly two integers. Any other line is noise."""
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and all(part.isdigit() for part in parts):
            return int(parts[0]), int(parts[1])
    return None


def _stdout_run(argv: list, cwd: str | None) -> tuple:
    """Like `_real_run`, but stdout only: git writes progress and warnings to
    stderr, and a number parsed out of folded output would read them too."""
    result = _bounded(argv, cwd, _RUN_SECONDS)
    return result.returncode, result.stdout


def _fetch_checkout(directory: str, run) -> tuple[bool, str]:
    """`(True, "")` once `git fetch origin` succeeds in `directory`, else
    `(False, reason)` naming it. A failed fetch refuses; it never raises."""
    rc, out = run(release.fetch_argv(directory), None)
    return (True, "") if rc == 0 else (False, f"{directory}: fetch origin failed: {out.strip() or 'no output'}")


def _sync_gate(directory: str, default: str, count_run) -> str | None:
    """A refusal when `directory`'s HEAD is not `origin/<default>`, else None."""
    ref = f"origin/{default}"
    rc, out = count_run(["git", "-C", directory, "rev-list", "--left-right", "--count", f"HEAD...{ref}"], None)
    counts = parse_counts(out) if rc == 0 else None
    if counts is None:
        return f"{directory}: could not compare HEAD with {ref}"
    refusal = sync_refusal(*counts, ref)
    return None if refusal is None else f"{directory} is {refusal}"


def _checkout_ready(directory: str, run, fetched: bool = False, count_run=None) -> tuple[bool, str]:
    """Fetched, clean, on its default branch and level with `origin/<default>`,
    or `(False, reason)` — checked before a single tag is made, since a release
    must never tag some components and stop partway through a checkout that
    turns out dirty or out of date. `fetched` skips the fetch a caller already
    ran; `count_run` is the stdout-only runner for the commit counts (default `run`)."""
    if not fetched:
        fetch_ok, fetch_reason = _fetch_checkout(directory, run)
        if not fetch_ok:
            return False, fetch_reason
    status_rc, status_out = run(["git", "-C", directory, "status", "--porcelain"], None)
    if status_rc != 0:
        return False, status_out.strip() or f"could not read status for {directory}"
    if status_out.strip():
        return False, f"{directory} is dirty"
    _, branch_out = run(["git", "-C", directory, "rev-parse", "--abbrev-ref", "HEAD"], None)
    current = branch_out.strip()
    default = _default_branch(directory, run)
    if current != default:
        return False, f"{directory} is on {current}, not {default}"
    refusal = _sync_gate(directory, default, count_run or run)
    return (True, "") if refusal is None else (False, refusal)


def _dirty_files(directory: str, run) -> list[str]:
    """Paths `git status --porcelain` reports as changed in `directory`."""
    _, out = run(["git", "-C", directory, "status", "--porcelain"], None)
    return [line.strip().split(None, 1)[-1] for line in out.splitlines() if line.strip()]


_EXTRAS_REQUIREMENTS = "src/tools/agent_tools/extras-requirements.txt"


def _pypi_release(package: str, pin: str, fetch: Callable[[str], dict], sleep: Callable[[float], object]) -> dict:
    """The PyPI JSON of `package` at `pin`; the OSError or ValueError of a failed fetch is re-raised naming the package."""
    try:
        return _fetch_with_retry(fetch, f"https://pypi.org/pypi/{package}/{pin}/json", sleep)
    except (OSError, ValueError) as exc:
        raise ValueError(f"{package}: {exc}") from exc


def _fetch_index(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=30) as response:
        return json.load(response)


def _fetch_with_retry(fetch: Callable[[str], dict], url: str, sleep: Callable[[float], object],
                      attempts: int = 5, delay_s: float = 30.0) -> dict:
    """`fetch(url)`, tried `attempts` times with `delay_s` between tries (five tries over two minutes by default);
    the last OSError or ValueError is raised once none succeeded."""
    for attempt in range(1, attempts + 1):
        try:
            return fetch(url)
        except (OSError, ValueError):
            if attempt == attempts:
                raise
            sleep(delay_s)
    raise ValueError("attempts must be at least 1")


def _fetch_text(url: str) -> str:
    with urllib.request.urlopen(url, timeout=30) as response:
        return response.read().decode()


def _release_step_dir(component: str, root: str, overrides: dict, umbrella: str) -> str:
    """The checkout a `bump_*`/`push`/`pr_create`/`wait_checks`/`merge`/`tag`
    step runs against: the coxswain checkout for its own steps (component
    `coxswain`), otherwise that component's own checkout (dash)."""
    return umbrella if component == release.UMBRELLA else release.component_dir(root, component, overrides)


def _checkout_back(directory: str, rev_rc: int, before: str, run) -> None:
    """Checks `directory` out to the branch the `rev-parse` read as `before`; nothing when it was unreadable or detached."""
    if rev_rc == 0 and before.strip() not in ("", "HEAD"):
        run(["git", "-C", directory, "checkout", before.strip()], None)


def _release_bump(directory: str, branch: str, commit_subject: str, paths: list[str], write, run,
                   start_point: str | None = None) -> tuple[bool, str]:
    """Checks out `branch` from the default branch in `directory` (or from
    `start_point` when given — the tap step's fetched `origin/<default>`,
    never the local checkout's own HEAD), and only once that succeeds calls
    `write()` to rewrite `paths` on disk — `write` never runs, and nothing on
    the default branch is ever touched, when the checkout itself fails (a
    stale local `branch` left by an earlier partial run, a hook, a
    permission error). Then stages `paths` and commits them with
    `commit_subject`. `(False, detail)` names the first git call that
    failed."""
    co_rc, co_out = run(release.checkout_branch_argv(directory, branch, start_point), None)
    if co_rc != 0:
        return False, co_out.strip() or "checkout failed"
    write()
    add_rc, add_out = run(release.add_argv(directory, *paths), None)
    if add_rc != 0:
        return False, add_out.strip() or "add failed"
    commit_rc, commit_out = run(release.commit_argv(directory, commit_subject, *paths), None)
    if commit_rc != 0:
        return False, commit_out.strip() or "commit failed"
    return True, "committed"


def _release_bump_cargo(directory: str, to: str, branch: str, commit_subject: str, run,
                         start_point: str | None = None) -> tuple[bool, str]:
    """`_release_bump` for a `bump_cargo` step: rewrites Cargo.toml's
    `[package]` version and, when Cargo.lock exists, that package's own
    `[[package]]` stanza, in one commit, only once `branch` is checked out.
    Which files exist is read before the checkout, so `paths` is known up front."""
    cargo_path = Path(directory) / "Cargo.toml"
    lock_path = Path(directory) / "Cargo.lock"
    package_name = tomllib.loads(cargo_path.read_text()).get("package", {}).get("name")
    paths = ["Cargo.toml", "Cargo.lock"] if lock_path.exists() and package_name else ["Cargo.toml"]

    def write():
        cargo_path.write_text(release.bumped_version_line(cargo_path.read_text(), to))
        if "Cargo.lock" in paths:
            lock_path.write_text(release.bumped_cargo_lock_text(lock_path.read_text(), package_name, to))

    return _release_bump(directory, branch, commit_subject, paths, write, run, start_point)


def _release_bump_pyproject(directory: str, path: Path, to: str, branch: str, commit_subject: str,
                             run, start_point: str | None = None) -> tuple[bool, str]:
    """`_release_bump` for a `bump_pyproject` step: rewrites `path`'s version
    line to `to`, only once `branch` is checked out."""
    def write():
        path.write_text(release.bumped_version_line(path.read_text(), to))
    return _release_bump(directory, branch, commit_subject, ["pyproject.toml"], write, run, start_point)


def _release_bump_version(umbrella: str, manifest_file: Path, to: str, branch: str, commit_subject: str,
                           rejoining: set, run, extra_files: dict[str, str] | None = None,
                           start_point: str | None = None) -> tuple[bool, str]:
    """`_release_bump` for a `bump_version` step: rewrites `manifest_file`'s
    version and the tags of the components this release tags, the root
    `pyproject.toml`'s version line and, when `uv.lock` also exists, the
    `coxswain` `[[package]]` stanza's version — all only once `branch` is
    checked out. Which of the checkout's files exist is read before the
    checkout (a read touches nothing), so `paths` is known up front without
    ever writing early.
    `extra_files` (path to text, e.g. the release index) are written in `write()`, after the checkout."""
    pyproject_path = Path(umbrella) / "pyproject.toml"
    lock_path = Path(umbrella) / "uv.lock"
    paths = ["manifest.toml", *(extra_files or {})]
    package_name = None
    if pyproject_path.exists():
        package_name = tomllib.loads(pyproject_path.read_text()).get("project", {}).get("name")
        paths.append("pyproject.toml")
        if lock_path.exists() and package_name:
            paths.append("uv.lock")

    def write():
        manifest_file.write_text(release.bumped_manifest_text(manifest_file.read_text(), to, rejoining=rejoining))
        if "pyproject.toml" in paths:
            pyproject_path.write_text(release.bumped_version_line(pyproject_path.read_text(), to))
        if "uv.lock" in paths:
            lock_path.write_text(release.bumped_uv_lock_text(lock_path.read_text(), package_name, to))
        for rel, text in (extra_files or {}).items():
            (Path(umbrella) / rel).write_text(text)

    return _release_bump(umbrella, branch, commit_subject, paths, write, run, start_point)


def _base_start(step: dict) -> str | None:
    """`origin/<base>` when the step carries a `base`, else None (cut from local HEAD)."""
    return f"origin/{step['base']}" if step.get("base") else None


def _fetch_tag_ref(directory: str, ref: str | None, run) -> tuple[bool, str]:
    """Fetches origin in `directory` when a tag step names a `ref`; nothing otherwise."""
    if not ref:
        return True, ""
    rc, out = run(release.fetch_argv(directory), None)
    return rc == 0, out.strip() or "fetch failed"


def _component_declares_tag_trigger(directory: str) -> bool:
    """True when any `.github/workflows/*.y*ml` file under `directory`
    triggers on a pushed tag — read at the edge, decided by the pure
    `release.declares_tag_trigger`."""
    workflows_dir = Path(directory) / ".github" / "workflows"
    if not workflows_dir.is_dir():
        return False
    paths = sorted(workflows_dir.glob("*.yml")) + sorted(workflows_dir.glob("*.yaml"))
    return any(release.declares_tag_trigger(p.read_text(encoding="utf-8")) for p in paths)


def _wait_workflows(directory: str, tag: str, component: str, run,
                     timeout_s: float = 900, sleep=time.sleep, now=time.monotonic) -> tuple[bool, str]:
    """A component with no tag-triggered workflow has nothing to wait on and
    returns immediately, before ever polling — otherwise it would stall for
    the full `timeout_s` on every release. Otherwise polls `gh run list
    --branch <tag> --json status,conclusion,name,url,event,headBranch`,
    keeping only the runs the tag itself started — event `push` on that
    exact `headBranch` — until every one has concluded or `timeout_s`
    passes; zero matching runs inside that loop is always still pending.
    Any run whose conclusion is not `success` after that fails, naming
    `component`, that run's `name` and its `url`; so does a timeout with
    zero matching runs, since a declared trigger means one was expected."""
    if not _component_declares_tag_trigger(directory):
        return True, "no tag-triggered workflow for this component"
    started = now()
    while True:
        # `gh` infers the repository from its working directory; from the
        # release root (not a git repository) it fails before asking GitHub —
        # the first real 0.7.0 cut stopped on exactly that after tagging one component.
        gh_rc, gh_out = run(["gh", "run", "list", "--branch", tag, "--json",
                              "status,conclusion,name,url,event,headBranch"], directory)
        if gh_rc != 0:
            return False, gh_out.strip() or "gh run list failed"
        all_runs = json.loads(gh_out) if gh_out.strip() else []
        runs = [r for r in all_runs if r.get("event") == "push" and r.get("headBranch") == tag]
        pending = any(r.get("status") != "completed" for r in runs)
        timed_out = now() - started >= timeout_s
        if (not runs or pending) and not timed_out:
            sleep(10)
            continue
        if not runs:
            return False, f"{component}: no workflow run started for {tag} within {timeout_s:.0f}s"
        failed = next((r for r in runs if r.get("conclusion") != "success"), None)
        if failed is not None:
            return False, f"{component}: {failed.get('name')} did not succeed ({failed.get('url')})"
        return True, f"{len(runs)} run(s) green for {tag}"


def _previous_release_tag(umbrella: str, name: str, version: str, run) -> str | None:
    """`name`'s tag in the manifest of the release before `version` — the
    latest `docs/releases/*.md` stem below `version`, read via `git show
    v<previous>:manifest.toml` through the injected `run` — or None when
    `version` is the first release this umbrella has notes for."""
    releases_dir = Path(umbrella) / "docs" / "releases"
    versions = release.versions_oldest_first(p.stem for p in releases_dir.glob("*.md") if p.stem != "index")
    target_key = release.release_key(version)
    earlier = [v for v in versions if v != version and (
        target_key is None or (k := release.release_key(v)) is None or k < target_key)]
    if not earlier:
        return None
    show_rc, show_out = run(["git", "-C", umbrella, "show", f"v{earlier[-1]}:manifest.toml"], None)
    if show_rc != 0:
        return None
    return tomllib.loads(show_out).get("components", {}).get(name, {}).get("tag")


def _github_release_notes_text(umbrella: str, notes_path: str, heading: str, from_tag: str | None,
                                link: str | None, notes_text: str | None = None) -> str:
    """The `github_release` step's own body for a component or crew section:
    `notes_path`'s text under `heading`, `unchanged since <from_tag>` when
    that section is absent and a previous release named a tag, or `first
    release` when none did — followed by the link line back to the umbrella
    release. The backfill command builds every body it creates or edits
    through this same function, so a rerun's comparison is apples to apples."""
    section = (release.extract_release_notes_text(notes_text, heading) if notes_text is not None
               else release.extract_release_notes(str(Path(umbrella) / notes_path), heading))
    fallback = f"unchanged since {from_tag}\n" if from_tag else "first release\n"
    body = section if section is not None else fallback
    link_line = f"\nSee the full release notes: {link}\n" if link else "\n"
    return body + link_line


_PROOF_APPEAR_SECONDS = 300
_PROOF_FINISH_SECONDS = 3600


def _poll[T](probe: Callable[[], T | None], sleep: Callable[[float], object], now: Callable[[], float],
             seconds: float, interval: float) -> T | None:
    """The first non-None `probe()`, or None once `seconds` have passed on the `now` clock."""
    deadline = now() + seconds
    while True:
        found = probe()
        if found is not None or now() >= deadline:
            return found
        sleep(interval)


def _install_proof_ids(run, umbrella: str) -> list[int] | None:
    rc, out = run(release.install_proof_list_argv(), umbrella)
    return release.install_proof_ids(out) if rc == 0 else None


def _tap_install_proof(run, umbrella: str, branch: str, version: str, sleep, now) -> str | None:
    """None only when the one run this dispatch started concludes as `tap_may_merge` accepts; else the failure line."""
    before = _install_proof_ids(run, umbrella)
    if before is None:
        return "install proof not dispatched: the existing runs could not be listed, so a new run cannot be told apart"
    rc, out = run(release.install_proof_dispatch_argv(branch, version), umbrella)
    if rc != 0:
        return f"install proof not dispatched ({umbrella} must hold .github/workflows/install-proof.yml): {out.strip()}"

    def appeared():
        after = _install_proof_ids(run, umbrella)
        return (release.new_install_proof_runs(before, after) or None) if after is not None else None

    new = _poll(appeared, sleep, now, _PROOF_APPEAR_SECONDS, 5)
    if new is None or len(new) != 1:
        return ("install proof run did not appear after dispatch" if new is None else
                f"install proof is ambiguous: runs {new} all started after the dispatch")

    def finished():
        rc, out = run(release.install_proof_view_argv(new[0]), umbrella)
        result = release.install_proof_result(out) if rc == 0 else (None, None)
        return result if result[0] is not None else None

    result = _poll(finished, sleep, now, _PROOF_FINISH_SECONDS, 15)
    if result is None:
        return f"install proof run {new[0]} did not finish within {_PROOF_FINISH_SECONDS}s; it may still be running"
    after = _install_proof_ids(run, umbrella)
    if after is None or release.new_install_proof_runs(before, after) != new:
        return f"install proof is ambiguous: another run started after the dispatch besides {new[0]}"
    conclusion, url = result
    return None if release.tap_may_merge(conclusion) else f"install proof concluded {conclusion}: {url or new[0]}"


def _tagged_checkouts(steps: list[dict], root: str, overrides: dict, umbrella: str) -> list[tuple[str, str]]:
    """`(name, directory)` for every checkout a tag, rejoin or tag_self step will tag."""
    tagged = [(s["component"], release.component_dir(root, s["component"], overrides))
              for s in steps if s["kind"] in ("tag", "rejoin")]
    return tagged + ([("coxswain", umbrella)] if any(s["kind"] == "tag_self" for s in steps) else [])


def _origin_ref_sha(directory: str, ref: str, run) -> tuple[bool, str | None, str]:
    """`(ok, sha, detail)` for `ref` on origin: the peeled commit for a tag, None when origin does not list it."""
    rc, out = run(release.ls_remote_ref_argv(directory, ref), None)
    if rc != 0:
        return False, None, out.strip() or f"ls-remote {ref} failed"
    return True, release.parse_ls_remote_ref(out, ref), ""


def _cargo_version(text: str) -> str | None:
    return tomllib.loads(text).get("package", {}).get("version")


def _manifest_version(text: str) -> str | None:
    return tomllib.loads(text).get("coxswain", {}).get("version")


def _version_at_base(step: dict, directory: str, path: str, read, run) -> str | None:
    """The version `read` finds in `path` at `origin/<base>`; None when the file is absent or unparseable there."""
    rc, out = run(release.show_file_argv(directory, f"origin/{step['base']}", path), None)
    if rc != 0:
        return None
    try:
        return read(out)
    except tomllib.TOMLDecodeError:
        return None


def _existing_tag(step: dict, directory: str, version: str, run) -> tuple[str, str]:
    """Resume check for a tag step carrying `ref`: `("tag", "")` when origin lacks the tag,
    `("done", sha)` when it peels to the head of `origin/<ref>`, `("failed", detail)` otherwise."""
    if not step.get("ref"):
        return "tag", ""
    tag = f"v{version}"
    ok, tag_sha, detail = _origin_ref_sha(directory, f"refs/tags/{tag}", run)
    if not ok:
        return "failed", detail
    if tag_sha is None:
        return "tag", ""
    ok, head, detail = _origin_ref_sha(directory, f"refs/heads/{step['ref']}", run)
    if not ok:
        return "failed", detail
    if head == tag_sha:
        return "done", tag_sha
    return "failed", f"{tag} is at {tag_sha} but origin/{step['ref']} is at {head or 'nothing'}"


def _same_notes(published: str, notes: str) -> bool:
    """Release bodies compare equal ignoring CRLF line endings and trailing whitespace, which the forge adds or strips."""
    return published.replace("\r\n", "\n").rstrip() == notes.replace("\r\n", "\n").rstrip()


def _holds(directory: str, default: str, sha: str, run) -> bool:
    """True when `origin/<default>` in `directory` already holds `sha`; False when it does not or git cannot tell."""
    rc, out = run(["git", "-C", directory, "rev-list", "--count", f"origin/{default}..{sha}"], None)
    return rc == 0 and release_progress.holds(out)


def _open_prs(directory: str, branch: str, base: str, run) -> int | None:
    """How many open pull requests run from `branch` into `base`; None when `gh` failed or printed something else."""
    rc, out = run(["gh", "pr", "list", "--head", branch, "--base", base, "--state", "open", "--json", "number"],
                  directory)
    return release_progress.open_pull_requests(out) if rc == 0 else None


def _merge_back_facts(branch: str, directory: str, run) -> tuple[release_progress.MergeBack | None, str]:
    """What origin and the checkout say of `branch`'s merge-back, read without changing either; `(None, why)` on a
    failed ls-remote or fetch."""
    ok, head, detail = _origin_ref_sha(directory, f"refs/heads/{branch}", run)
    if not ok:
        return None, detail
    default = _default_branch(directory, run)
    rev_rc, current = run(["git", "-C", directory, "rev-parse", "--abbrev-ref", "HEAD"], None)
    checked_out = current.strip() if rev_rc == 0 else ""
    if head is None:
        return release_progress.MergeBack(branch, default, None, checked_out=checked_out), ""
    fetch_rc, fetch_out = run(release.fetch_argv(directory), None)
    if fetch_rc != 0:
        return None, fetch_out.strip()
    merged = _holds(directory, default, head, run)
    open_prs = 0 if merged else _open_prs(directory, branch, default, run)
    return release_progress.MergeBack(branch, default, head, merged, open_prs, checked_out), ""


def _merge_back(step: dict, directory: str, run, sleep, now) -> tuple[bool, str]:
    """Merges the release branch back into the default branch with a merge commit, so the tag stays an ancestor of it.
    `release_progress.merge_back_next` judges the facts first: a branch origin no longer lists, or one the default
    branch already holds, is done, and a checkout left on it goes back to the default branch."""
    branch = step["branch"]
    facts, detail = _merge_back_facts(branch, directory, run)
    if facts is None:
        return False, detail
    default = facts.default
    decided = release_progress.merge_back_next(facts)
    if decided.action == "fail":
        return False, decided.detail
    if decided.action == "done":
        if decided.restore:
            for argv in (release.checkout_ref_argv(directory, default), release.pull_argv(directory, default)):
                rc, out = run(argv, None)
                if rc != 0:
                    return False, out.strip()
        return True, decided.detail
    rc, out = run(release.checkout_tracking_argv(directory, branch), None)
    if rc != 0:
        return False, out.strip()
    if decided.action == "open_and_merge":
        title = f"Merge {branch} back into {default}"
        body = f"Merges {branch} back into {default} so the release tag stays an ancestor of {default}."
        pr_rc, pr_out = run(release.pr_create_argv(title, body, default, branch), directory)
        if pr_rc != 0:
            return False, pr_out.strip()
    wc_ok, wc_out = release_pr_checks.await_pr_checks(
        directory, branch, branch, default, facts.branch_head, run, sleep, now)
    if not wc_ok:
        return False, wc_out if branch in wc_out else f"{branch}: {wc_out}"
    rq_ok, rq_out = _await_required(default, branch, directory, run, sleep, now)
    if not rq_ok:
        return False, rq_out if branch in rq_out else f"{branch}: {rq_out}"
    for argv, cwd in ((release.pr_merge_argv(branch, "merge"), directory),
                      (release.checkout_ref_argv(directory, default), None),
                      (release.pull_argv(directory, default), None)):
        rc, out = run(argv, cwd)
        if rc != 0:
            return False, out.strip()
    return True, f"{branch} merged into {default}"


def _tap_facts(step: dict, version: str, directory: str, run) -> tuple[release_progress.Tap | None, str]:
    """What the tap clone and its origin hold of this version's formula PR, read after one fetch and without
    changing either; `(None, why)` when the fetch or ls-remote fails."""
    fetched, base = _tap_branch_base(directory, run)
    if not fetched:
        return None, base
    default = base.removeprefix("origin/")
    branch = step["branch"]
    ok, head, detail = _origin_ref_sha(directory, f"refs/heads/{branch}", run)
    if not ok:
        return None, detail
    _, local = run(["git", "-C", directory, "for-each-ref", "--format=%(refname)", f"refs/heads/{branch}"], None)
    return release_progress.Tap(
        version=version, default=default, branch=branch,
        base_formula=release_resume.file_at(directory, base, step["path"], run),
        branch_head=head,
        branch_formula=release_resume.file_at(directory, f"origin/{branch}", step["path"], run) if head else None,
        open_prs=_open_prs(directory, branch, default, run) if head else 0,
        local_branch=local.strip() == f"refs/heads/{branch}"), ""


def _tap_bumped(step: dict, version: str, umbrella: str, formula: Path, sleep, fetch_index,
                fetch_text) -> tuple[Callable[[], None] | None, str]:
    """`(write, "")`, where `write()` rewrites `formula` for `version` from what PyPI and dash's release list, or
    `(None, why)` naming the first fetch or pin that failed. Nothing in the tap clone is touched here."""
    try:
        sdist = release.sdist_from_index(_fetch_with_retry(fetch_index, step["index_url"], sleep))
    except (OSError, ValueError) as exc:
        sdist, detail = None, str(exc)
    else:
        detail = "the index lists no sdist"
    if sdist is None:
        return None, f"{step['index_url']}: {detail}"
    # A dash pinned by this release keeps its tag, so its tarballs live under that release, not this one.
    towpath_at = step.get("towpath_version") or version
    texts = {}
    for asset_url in release.towpath_asset_urls(towpath_at).values():
        try:
            texts[f"{asset_url}.sha256"] = fetch_text(f"{asset_url}.sha256")
        except (OSError, ValueError):
            texts[f"{asset_url}.sha256"] = None
    towpath, reason = release.towpath_assets(towpath_at, texts)
    if towpath is None:
        return None, reason
    # The formula carries pure psycopg on libpq, so only the psycopg pin and release document are read.
    try:
        psycopg_version = release.psycopg_pin((Path(umbrella) / _EXTRAS_REQUIREMENTS).read_text())
    except (OSError, ValueError) as exc:
        return None, f"psycopg: {exc}"
    try:
        psycopg = release.psycopg_assets(_pypi_release("psycopg", psycopg_version, fetch_index, sleep))
    except (KeyError, OSError, ValueError) as exc:
        return None, str(exc)

    def write():
        formula.write_text(release.bumped_formula_text(formula.read_text(), version, *sdist, towpath=towpath,
                                                       psycopg=psycopg))
    return write, ""


def _tap_formula_pr(step: dict, version: str, root: str, overrides: dict, umbrella: str, run, sleep, now,
                    fetch_index, fetch_text) -> bool:
    """The tap step, one printed line per outcome; False when it failed.

    The tap clone is fetched and read first, and `release_progress.tap_next` judges what is left: a formula already
    at this version on the default branch is done with nothing fetched from PyPI; a branch origin already holds at
    this version only gets its pull request (when none is open) and the install proof; otherwise the formula is
    bumped on a branch cut from `origin/<default>` (a stale local branch of the same name is cut again), pushed, put
    up as a pull request and proved. Every refusal of a fetch from PyPI or dash comes before any branch is cut."""
    directory = release.component_dir(root, release.TAP_CHECKOUT, overrides)
    # The tap PR is left for the maintainer, so the checkout goes back to the branch it was on on every path out
    # of the step: the next cut refuses a tap clone that sits on an old release branch.
    rev_rc, before = run(["git", "-C", directory, "rev-parse", "--abbrev-ref", "HEAD"], None)
    facts, detail = _tap_facts(step, version, directory, run)
    if facts is None:
        print(f"FAILED tap_formula_pr tap: {detail}")
        return False
    action, detail = release_progress.tap_next(facts)
    if action == "fail":
        print(f"FAILED tap_formula_pr tap: {detail}")
        return False
    if action == "done":
        print(f"tap_formula_pr tap: {detail}")
        return True
    body = f"Bumps the formula to {version} on PyPI.\n\n{release.pr_footer(version)}"
    if action in ("bump", "recut"):
        write, reason = _tap_bumped(step, version, umbrella, Path(directory) / step["path"], sleep, fetch_index,
                                    fetch_text)
        if write is None:
            print(f"FAILED tap_formula_pr tap: {reason}")
            return False
    try:
        if action in ("bump", "recut"):
            if action == "recut":
                rc, out = run(["git", "-C", directory, "branch", "-D", step["branch"]], None)
                if rc != 0:
                    print(f"FAILED tap_formula_pr tap: {out.strip()}")
                    return False
            try:
                ok, detail = _release_bump(directory, step["branch"], step["title"], [step["path"]], write, run,
                                           start_point=f"origin/{facts.default}")
            except (ValueError, KeyError) as exc:
                ok, detail = False, f"the formula could not be bumped: {exc}"
            if not ok:
                print(f"FAILED tap_formula_pr tap: {detail}")
                return False
            calls = ((release.push_branch_argv(directory, step["branch"]), None),
                     (release.pr_create_argv(step["title"], body), directory))
        else:
            print(f"tap_formula_pr tap: {detail}")
            calls = (((release.pr_create_argv(step["title"], body, facts.default, step["branch"]), directory),)
                     if action == "open_and_prove" else ())
        for argv, cwd in calls:
            rc, out = run(argv, cwd)
            if rc != 0:
                print(f"FAILED tap_formula_pr tap: {out.strip()}")
                return False
        # The flow never merges the tap PR, so the proof gates nothing to merge here: a proof that does not
        # pass fails the release and the PR stays open for the maintainer, who merges it only after a pass.
        proof_failure = _tap_install_proof(run, umbrella, step["branch"], version, sleep, now)
        if proof_failure is not None:
            print(f"FAILED tap_formula_pr tap: {proof_failure}; the tap PR is left open")
            return False
    except Exception as exc:  # the edge: any failure becomes a step result, never a traceback
        print(f"FAILED tap_formula_pr tap: {exc}")
        return False
    finally:
        _checkout_back(directory, rev_rc, before, run)
    print(f"tap_formula_pr tap: {step['title']}")
    return True


def _release_execute(steps: list[dict], version: str, root: str, overrides: dict, umbrella: str, run,
                      manifest: dict, manifest_path: str, sleep=time.sleep, now=time.monotonic,
                      fetch_index=_fetch_index, fetch_text=_fetch_text,
                      prefetched: frozenset = frozenset(), count_run=None,
                      rehearsed: Mapping[str, str] | None = None, merged_back: Collection[str] = (),
                      files: Mapping[str, str | None] | None = None) -> int:
    """Runs `steps` for real, through `run`. `prefetched` names the checkouts
    `_release` already fetched, which are not fetched again; `count_run` is the
    stdout-only runner for the sync gate's commit counts. Every checkout that will be
    tagged or branched — every component, the umbrella when `tag_self` is in
    the plan, and any component or the umbrella a `bump_pyproject` or
    `bump_version` step will branch — and the umbrella's release note are
    all checked before a single tag is made. Then each `tag` step's tag and
    push run in turn, and `tag_self` tags and pushes the umbrella; a
    `pinned` step runs no git command at all, since its component keeps the
    tag the manifest already names. A `bump_pyproject`/`bump_cargo`/`bump_version` step
    checks out its `branch`, rewrites the version on disk and commits it —
    a no-op, printing "already at <version>", when the file already reads
    `to`, and every later `push`/`pr_create`/`wait_checks`/`merge` step for
    that same component no-ops the same way rather than push a branch
    nothing was committed to. `merge` squash-merges and, once that lands,
    switches the checkout back to its default branch and pulls it — the very
    next step for that same directory is the pre-existing `tag`/`tag_self`
    executor, which tags HEAD with no ref, so without this the tag would
    land on the stale pre-squash commit a `bump_*` step
    left checked out on `release/<version>` instead of what actually merged.
    A `github_release` step checks `gh release view` first and edits an
    existing release instead of creating one. One line per step; the first
    failure stops the rest.
    Release-branch fields, all optional; a step without them runs as above.
    A `release_branch` step pushes the commit `rehearsed[component]` (keyed by
    component name, `coxswain` for the umbrella) to `refs/heads/<branch>` on
    origin, then fetches origin in that checkout; no rehearsed sha for the
    component prints `FAILED release_branch` and returns 2. A `bump_pyproject`,
    `bump_cargo`, `bump_version` or `commit_index` step carrying `base`
    cuts its bump `branch` from `origin/<base>` instead of the local HEAD.
    A `pr_create` step carrying `base` opens its pull request against that
    branch (`push`, `wait_checks` and `merge` accept `base` and need nothing
    from it), and a `merge` carrying `base` switches the checkout to `base`
    and pulls it, rather than the default branch, so the local release branch
    holds the squash commit. A `tag`, `tag_self` or `rejoin` step carrying
    `ref` fetches origin first and tags `origin/<ref>` instead of HEAD; the
    tag push is unchanged.
    A rerun skips what is already done. A `release_branch` origin lists with the
    rehearsed sha as an ancestor is done; listed without it, it fails. A
    `bump_*` step with `base` whose file reads `to` at `origin/<base>` is
    already bumped. A `tag`, `tag_self` or `rejoin` step with `ref` whose tag
    origin lists is done when it peels to the head of `origin/<ref>` and fails
    otherwise. A `github_release` whose body equals its notes is done.
    A `merge_back` step merges `branch` into the default branch with a merge
    commit and returns the checkout to the default branch, or is done when
    origin no longer lists `branch` or the default branch already holds it.
    A repo in `merged_back` (`release_progress.merged_back`: its cut is over) prints each of its cut, bump, tag and
    merge-back steps as done and runs none of them, so a rerun after a finished merge-back recreates no branch."""
    refused = [s for s in steps if s["kind"] == "refuse"]
    if refused:
        for refusal in refused:
            print(f"refuse {refusal['component']}: {refusal['detail']}")
        return 2

    for name, directory in _tagged_checkouts([s for s in steps if not release_progress.skips_cut_step(s, merged_back)],
                                             root, overrides, umbrella):
        ready, reason = _checkout_ready(directory, run, directory in prefetched, count_run)
        if not ready:
            print(f"refuse {name}: {reason}")
            return 2

    for notes_step in (s for s in steps if s["kind"] == "notes"):
        exists = (files.get(notes_step["path"]) is not None
                  if files is not None and notes_step["path"] in files
                  else (Path(umbrella) / notes_step["path"]).exists())
        if not exists:
            print(f"refuse notes: {notes_step['path']} missing under {umbrella}")
            return 2

    # A component whose bump step no-ops (the file was
    # already at the target version) has nothing to push, PR, wait on or
    # merge; its later land steps no-op the same way rather than push a
    # branch nothing was ever committed to.
    already_bumped: dict[str, str] = {}
    # The index text `notes` rendered, written only by the step that commits it, after its checkout.
    pending_index: str | None = None

    for step in steps:
        kind = step["kind"]
        if release_progress.skips_cut_step(step, merged_back):
            print(f"{kind} {step['component']}: already merged back into the default branch")
            continue
        if kind in ("tag", "rejoin"):
            directory = release.component_dir(root, step["component"], overrides)
            fetched, fetch_out = _fetch_tag_ref(directory, step.get("ref"), run)
            if not fetched:
                print(f"FAILED tag {step['component']}: {fetch_out}")
                return 2
            existing, existing_detail = _existing_tag(step, directory, version, run)
            if existing == "failed":
                print(f"FAILED tag {step['component']}: {existing_detail}")
                return 2
            if existing == "done":
                print(f"{kind} {step['component']}: {step['tag']} already at {existing_detail}")
                continue
            tag_ref = f"origin/{step['ref']}" if step.get("ref") else None
            tag_rc, tag_out = run(release.tag_argv(directory, version, tag_ref), None)
            if tag_rc != 0:
                print(f"FAILED tag {step['component']}: {tag_out.strip()}")
                return 2
            push_rc, push_out = run(release.push_argv(directory, version), None)
            if push_rc != 0:
                print(f"FAILED push {step['component']}: {push_out.strip()}")
                return 2
            print(f"{kind} {step['component']}: {step['tag']}")
        elif kind == "release_branch":
            sha = (rehearsed or {}).get(step["component"])
            if not sha:
                print(f"FAILED release_branch {step['component']}: no rehearsed sha for {step['component']}")
                return 2
            directory = _release_step_dir(step["component"], root, overrides, umbrella)
            listed, head, rb_detail = _origin_ref_sha(directory, f"refs/heads/{step['branch']}", run)
            if not listed:
                print(f"FAILED release_branch {step['component']}: {rb_detail}")
                return 2
            if head is not None:
                fetch_rc, fetch_out = run(release.fetch_argv(directory), None)
                if fetch_rc != 0:
                    print(f"FAILED release_branch {step['component']}: {fetch_out.strip()}")
                    return 2
                anc_rc, anc_out = run(release.is_ancestor_argv(directory, sha, head), None)
                if anc_rc == 0:
                    print(f"release_branch {step['component']}: {step['branch']} already at {head}, which holds {sha}")
                    continue
                print(f"FAILED release_branch {step['component']}: {step['branch']} is at {head}, "
                      f"which does not hold the rehearsed {sha}" if anc_rc == 1 else
                      f"FAILED release_branch {step['component']}: {anc_out.strip()}")
                return 2
            for argv in (release.release_branch_push_argv(directory, sha, step["branch"]),
                         release.fetch_argv(directory)):
                rb_rc, rb_out = run(argv, None)
                if rb_rc != 0:
                    print(f"FAILED release_branch {step['component']}: {rb_out.strip()}")
                    return 2
            print(f"release_branch {step['component']}: {step['branch']} at {sha}")
        elif kind == "notes":
            index_path = Path(umbrella) / "docs" / "releases" / "index.md"
            existing = (files.get(_RELEASE_INDEX) or ""
                        if files is not None and _RELEASE_INDEX in files
                        else index_path.read_text() if index_path.exists() else "")
            new_index = release.release_index_text(existing, version, manifest, tagged=release.rejoined(steps))
            pending_index = new_index if new_index != existing else None
            print(f"notes notes: {step['path']}")
        elif kind == "note":
            print(f"note {step['component']}: {step['detail']}")
        elif kind == "pinned":
            print(f"pinned {step['component']}: {step['tag']}")
        elif kind == "bump_pyproject":
            directory = release.component_dir(root, step["component"], overrides)
            path = Path(directory) / "pyproject.toml"
            current = (_version_at_base(step, directory, "pyproject.toml", release.component_version, run)
                       if step.get("base") else release.component_version(path.read_text()))
            if current == step["to"]:
                already_bumped[step["component"]] = step["to"]
                print(f"bump_pyproject {step['component']}: already at {step['to']}")
                continue
            ok, detail = _release_bump_pyproject(directory, path, step["to"], step["branch"],
                                                  step["commit_subject"], run, _base_start(step))
            if not ok:
                print(f"FAILED bump_pyproject {step['component']}: {detail}")
                return 2
            print(f"bump_pyproject {step['component']}: {step['from']} -> {step['to']}")
        elif kind == "bump_cargo":
            directory = release.component_dir(root, step["component"], overrides)
            current = (_version_at_base(step, directory, "Cargo.toml", _cargo_version, run)
                       if step.get("base") else _cargo_version((Path(directory) / "Cargo.toml").read_text()))
            if current == step["to"]:
                already_bumped[step["component"]] = step["to"]
                print(f"bump_cargo {step['component']}: already at {step['to']}")
                continue
            ok, detail = _release_bump_cargo(directory, step["to"], step["branch"], step["commit_subject"], run,
                                              _base_start(step))
            if not ok:
                print(f"FAILED bump_cargo {step['component']}: {detail}")
                return 2
            print(f"bump_cargo {step['component']}: {step['from']} -> {step['to']}")
        elif kind == "bump_version":
            manifest_file = Path(manifest_path)
            current = (_version_at_base(step, umbrella, os.path.relpath(manifest_path, umbrella), _manifest_version, run)
                       if step.get("base") else _manifest_version(manifest_file.read_text()))
            if current == step["to"]:
                already_bumped[step["component"]] = step["to"]
                print(f"bump_version {step['component']}: already at {step['to']}")
                continue
            ok, detail = _release_bump_version(umbrella, manifest_file, step["to"], step["branch"],
                                                step["commit_subject"], release.rejoined(steps), run,
                                                {"docs/releases/index.md": pending_index} if pending_index else None,
                                                _base_start(step))
            if not ok:
                print(f"FAILED bump_version {step['component']}: {detail}")
                return 2
            print(f"bump_version {step['component']}: {step['from']} -> {step['to']}")
        elif kind == "commit_index":
            if pending_index is None:
                already_bumped[step["component"]] = version
                print(f"commit_index {step['component']}: nothing changed")
                continue
            # The index is written here, after the branch checkout, never by the notes step.
            ok, detail = _release_bump(umbrella, step["branch"], step["commit_subject"], step["paths"],
                                       lambda p=step["paths"][0], t=pending_index: (Path(umbrella) / p).write_text(t),
                                       run, _base_start(step))
            if not ok:
                print(f"FAILED commit_index {step['component']}: {detail}")
                return 2
            print(f"commit_index {step['component']}: {' '.join(step['paths'])} on {step['branch']}")
        elif kind == "push":
            if step["component"] in already_bumped:
                print(f"push {step['component']}: already at {already_bumped[step['component']]}")
                continue
            directory = _release_step_dir(step["component"], root, overrides, umbrella)
            push_rc, push_out = run(release.push_branch_argv(directory, step["branch"]), None)
            if push_rc != 0:
                print(f"FAILED push {step['component']}: {push_out.strip()}")
                return 2
            print(f"push {step['component']}: {step['branch']}")
        elif kind == "pr_create":
            if step["component"] in already_bumped:
                print(f"pr_create {step['component']}: already at {already_bumped[step['component']]}")
                continue
            directory = _release_step_dir(step["component"], root, overrides, umbrella)
            pr_rc, pr_out = run(release.pr_create_argv(step["title"], step["body"], step.get("base")), directory)
            if pr_rc != 0:
                print(f"FAILED pr_create {step['component']}: {pr_out.strip()}")
                return 2
            print(f"pr_create {step['component']}: {step['title']}")
        elif kind == "wait_checks":
            if step["component"] in already_bumped:
                print(f"wait_checks {step['component']}: already at {already_bumped[step['component']]}")
                continue
            directory = _release_step_dir(step["component"], root, overrides, umbrella)
            branch = next((s["branch"] for s in steps if s["kind"] == "push" and s["component"] == step["component"]), "")
            pr_base = step.get("base") or (_default_branch(directory, run) if branch else None)
            head_sha = release_pr_checks.pr_head_sha(directory, run) if branch else None
            wc_ok, wc_out = release_pr_checks.await_pr_checks(
                directory, None, branch, pr_base, head_sha, run, sleep, now)
            if not wc_ok:
                print(f"FAILED wait_checks {step['component']}: {wc_out}")
                return 2
            rq_ok, rq_out = _await_required(pr_base or _default_branch(directory, run), branch or None,
                                            directory, run, sleep, now)
            if not rq_ok:
                print(f"FAILED wait_checks {step['component']}: {rq_out}")
                return 2
            print(f"wait_checks {step['component']}: {wc_out}")
        elif kind == "merge":
            if step["component"] in already_bumped:
                print(f"merge {step['component']}: already at {already_bumped[step['component']]}")
                continue
            directory = _release_step_dir(step["component"], root, overrides, umbrella)
            dirty = _dirty_files(directory, run)
            if dirty:
                print(f"FAILED merge {step['component']}: {directory} has uncommitted changes: {', '.join(dirty)}")
                return 2
            merge_rc, merge_out = run(release.pr_merge_argv(), directory)
            if merge_rc != 0:
                print(f"FAILED merge {step['component']}: {merge_out.strip()}")
                return 2
            # `gh pr merge --squash` lands the bump as a brand-new commit on
            # the default branch upstream; it does not touch this local
            # checkout, which the `bump_*` step left on
            # `release/<version>`. The very next step for this same directory
            # is the pre-existing `tag`/`tag_self` executor, which tags HEAD
            # with no ref — so without switching back and pulling here, it
            # would tag the stale pre-squash commit on the release branch,
            # not what actually landed, and leave the checkout parked off
            # the default branch for the next release to refuse.
            # A step carrying `base` landed on that release branch instead, so
            # the checkout switches to it and the local release branch holds
            # the squash commit.
            default = step.get("base") or _default_branch(directory, run)
            co_rc, co_out = run(release.checkout_ref_argv(directory, default), None)
            if co_rc != 0:
                print(f"FAILED merge {step['component']}: {co_out.strip()}")
                return 2
            pull_rc, pull_out = run(release.pull_argv(directory, default), None)
            if pull_rc != 0:
                print(f"FAILED merge {step['component']}: {pull_out.strip()}")
                return 2
            print(f"merge {step['component']}: merged")
        elif kind == "tag_self":
            fetched, fetch_out = _fetch_tag_ref(umbrella, step.get("ref"), run)
            if not fetched:
                print(f"FAILED tag_self coxswain: {fetch_out}")
                return 2
            existing, existing_detail = _existing_tag(step, umbrella, version, run)
            if existing == "failed":
                print(f"FAILED tag_self coxswain: {existing_detail}")
                return 2
            if existing == "done":
                print(f"tag_self coxswain: {step['tag']} already at {existing_detail}")
                continue
            self_ref = f"origin/{step['ref']}" if step.get("ref") else None
            self_tag_rc, self_tag_out = run(release.tag_argv(umbrella, version, self_ref), None)
            if self_tag_rc != 0:
                print(f"FAILED tag_self coxswain: {self_tag_out.strip()}")
                return 2
            self_push_rc, self_push_out = run(release.push_argv(umbrella, version), None)
            if self_push_rc != 0:
                print(f"FAILED push coxswain: {self_push_out.strip()}")
                return 2
            print(f"tag_self coxswain: {step['tag']}")
        elif kind == "wait_workflows":
            directory = umbrella if step["component"] == "coxswain" else release.component_dir(root, step["component"], overrides)
            ok, detail = _wait_workflows(directory, step["tag"], step["component"], run)
            if not ok:
                # docs/design/release-discipline.md §2 says exit code 1; every
                # other failure branch in this function returns 2, and that
                # file-wide convention wins here for consistency with its siblings.
                print(f"FAILED wait_workflows {step['component']}: {detail}")
                return 2
            print(f"wait_workflows {step['component']}: {detail}")
        elif kind == "github_release":
            directory = umbrella if step["component"] == "coxswain" else release.component_dir(root, step["component"], overrides)
            notes_text = files.get(step["notes_path"]) if files is not None and step["notes_path"] in files else None
            if step["heading"] is None:
                if notes_text is not None:
                    with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False) as tmp:
                        tmp.write(notes_text)
                    notes_path = tmp.name
                else:
                    notes_path = str(Path(umbrella) / step["notes_path"])
            else:
                bumped = any(s["kind"] == "tag" and s["component"] == step["component"] for s in steps)
                from_tag = (_previous_release_tag(umbrella, step["component"], version, run)
                            if bumped else step.get("from"))
                text = _github_release_notes_text(umbrella, step["notes_path"], step["heading"], from_tag,
                                                  step.get("link"), notes_text=notes_text)
                with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False) as tmp:
                    tmp.write(text)
                notes_path = tmp.name
            view_rc, _ = run(release.github_release_view_argv(step["tag"]), directory)
            if view_rc == 0:
                body_rc, body_out = run(release.github_release_body_argv(step["tag"]), directory)
                if body_rc == 0 and _same_notes(body_out, Path(notes_path).read_text()):
                    print(f"github_release {step['component']}: {step['tag']} already published")
                    continue
            argv = (release.github_release_edit_argv(step["tag"], notes_path) if view_rc == 0 else
                    release.github_release_create_argv(step["tag"], step["title"], notes_path))
            gr_rc, gr_out = run(argv, directory)
            if gr_rc != 0:
                print(f"FAILED github_release {step['component']}: {gr_out.strip()}")
                return 2
            print(f"github_release {step['component']}: {step['tag']}")
        elif kind == "merge_back":
            directory = _release_step_dir(step["component"], root, overrides, umbrella)
            mb_ok, mb_detail = _merge_back(step, directory, run, sleep, now)
            if not mb_ok:
                print(f"FAILED merge_back {step['component']}: {mb_detail}")
                return 2
            print(f"merge_back {step['component']}: {mb_detail}")
        elif kind == "tap_formula_pr":
            if not _tap_formula_pr(step, version, root, overrides, umbrella, run, sleep, now, fetch_index, fetch_text):
                return 2
        else:
            print(f"FAILED {kind} {step.get('component', '')}: no executor for this step kind")
            return 2
    return 0


def _maintainer_remote_url(directory: str) -> str | None:
    """`git -C <directory> remote get-url origin`, or None when git could
    not read it — an unreadable remote is not a maintainer's checkout."""
    result = _bounded(["git", "-C", directory, "remote", "get-url", "origin"], None, _GIT_SECONDS)
    return result.stdout.strip() if result.returncode == 0 else None


def _repository_url() -> str | None:
    """The `coxswain` distribution's own `Repository` project URL, from installed
    package metadata — a live read that survives shipping as a wheel, unlike a
    `pyproject.toml` path that only resolves in a checkout. `None` when the
    package (or that URL) can't be found, e.g. an uninstalled checkout."""
    try:
        urls = importlib.metadata.metadata(release.UMBRELLA).get_all("Project-URL") or []
    except importlib.metadata.PackageNotFoundError:
        return None
    for entry in urls:
        name, _, url = entry.partition(",")
        if name.strip() == "Repository":
            return url.strip()
    return None


def _tap_state(directory: str) -> str:
    """`clean`, `dirty` or `absent`; a checkout whose status git cannot read is `absent`."""
    if not (Path(directory) / ".git").exists():
        return "absent"
    result = _bounded(["git", "-C", directory, "status", "--porcelain"], None, _GIT_SECONDS)
    return "absent" if result.returncode != 0 else "dirty" if result.stdout.strip() else "clean"


def _release_cut_event(version: str, steps: list[dict]):
    """The release_cut event: names every component a tag, rejoin or tag_self step cut, in plan order."""
    from agent_tools.notify_core import Event

    cut = [step["component"] for step in steps if step["kind"] in ("tag", "rejoin", "tag_self")]
    body = f"Release {version} cut: " + (", ".join(cut) if cut else "no components tagged")
    return Event(kind="release_cut", key=f"release_cut:{version}", title=f"Release {version} cut", body=body)


def _notify_config(profile_path: str | None):
    """(NotifyConfig, state file) from the profile, or (None, None) when it cannot notify.

    Runs after the release is cut, so any failure here must be (None, None), never an exception."""
    if not profile_path:
        return None, None
    try:
        from agent_tools import route
        from agent_tools.notify_core import config_from_profile

        profile = route.parse_profile(Path(profile_path).read_text())
        workspace_dir = profile.get("workspace_dir")
        if not profile.get("notify") or not workspace_dir:
            return None, None
        return config_from_profile(profile), Path(str(workspace_dir)).expanduser() / "notify-sent.json"
    except Exception:
        return None, None


def _profile_path(flag: str | None, environ: Mapping[str, str]) -> str | None:
    return flag or environ.get("AGENT_TOOLS_PROFILE")


def _release_failed_event(version: str, failed: str, now: float):
    """The release_failed event; keyed per attempt by `now`, since the notify state file drops a key already sent."""
    from agent_tools.notify_core import Event

    return Event(kind="release_failed", key=f"release_failed:{version}:{int(now)}", title=f"Release {version} failed",
                 body=f"Release {version} stopped: {failed}")


def _release_tap_event(version: str, steps: list[dict]):
    """The release_tap event for a `--tap-only` run, which tags nothing and only opens the tap PR."""
    from agent_tools.notify_core import Event

    titles = ", ".join(step["title"] for step in steps if step["kind"] == "tap_formula_pr")
    return Event(kind="release_tap", key=f"release_tap:{version}", title=f"Release {version} tap PR opened",
                 body=f"Release {version} tap formula PR opened: {titles}")


def _failed_step(output: str) -> str | None:
    """`FAILED <kind>` or `refuse <component>` from the first such line the executor printed, else None."""
    line = next((ln for ln in output.splitlines() if ln.startswith(("FAILED ", "refuse "))), None)
    return " ".join(line.split()[:2]).rstrip(":") if line is not None else None


class _Tee:
    """Passes writes through to `stream` and keeps them, so the failed step can be read back after the run."""

    def __init__(self, stream) -> None:
        self.stream, self.text = stream, ""

    def write(self, data: str) -> int:
        self.text += data
        return self.stream.write(data)

    def flush(self) -> None:
        self.stream.flush()


def _after_release(rc: int, version: str, steps: list[dict], config, state_path, now: float, post=None,
                   failed: str | None = None) -> int:
    """Return rc unchanged; push the release_cut event after a successful cut, or the release_failed event
    naming `failed` after a stopped one. A stop with no named step pushes nothing. Name a failed push."""
    if config is None or (rc != 0 and failed is None):
        return rc
    tap_only = bool(steps) and all(step["kind"] == "tap_formula_pr" for step in steps)
    event = (_release_failed_event(version, failed, now) if rc != 0 else
             _release_tap_event(version, steps) if tap_only else _release_cut_event(version, steps))
    key = event.key
    try:
        from agent_tools.notify_dispatch import dispatch

        extra = {"post": post} if post is not None else {}
        pushed = dispatch([event], config, state_path, now, **extra)
        if key not in pushed:
            print(f"notify: {key} was not delivered")
    except Exception as exc:
        print(f"notify: {key} failed: {exc}")
    return rc


def _load_checker(path: Path = CHECK_CLEAN):
    """The checker module loaded from its file, so the release runs exactly the
    rules CI runs and no second copy of them can drift."""
    spec = importlib.util.spec_from_file_location("check_clean", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tree_hits(directory: str, ref: str, checker, active) -> list[str] | None:
    """The checker's hit lines over `ref` as `git archive` exports it from
    `directory` — tracked files only, exactly what the tag ships — or None
    when git could not export it."""
    with tempfile.TemporaryDirectory() as tmp:
        archive, tree = Path(tmp) / "tree.tar", Path(tmp) / "tree"
        result = _bounded(["git", "-C", directory, "archive", "--format=tar", "-o", str(archive), ref], None,
                          _ARCHIVE_SECONDS, text=False)
        if result.returncode != 0:
            return None
        tree.mkdir()
        with tarfile.open(archive) as tar:
            tar.extractall(tree, filter="data")
        return list(checker.hits(tree, active))


def _clean_gate(steps: list[dict], root: str, overrides: dict, umbrella: str,
                environ: Mapping[str, str], *, version: str | None = None,
                rehearsed: Mapping[str, str] | None = None, resuming: Collection[str] = (),
                merged_back: Collection[str] = (), has_record: bool = False,
                existing_tags: Mapping[str, Collection[str] | None] | None = None,
                run=None) -> tuple[list[dict], str | None]:
    """`refuse` steps for every personal reference in a tree the plan pins,
    and the checker's one line when the names rule is skipped. The names rule
    reads COXSWAIN_CLEAN_DENY from `environ`, the same variable CI passes."""
    checker = _load_checker()
    try:
        active, skipped = checker.rules(environ)
    except re.error:
        return release_clean.unusable_deny(), None
    runner = run or _real_run
    results = {}
    for component, ref in release_clean.clean_targets(steps):
        directory = umbrella if component == release_clean.UMBRELLA else release.component_dir(root, component, overrides)
        default_ref = f"origin/{_default_branch(directory, runner)}"
        branch_ref: str | None = None
        tag_ref: str | None = None
        if ref is None and version is not None:
            if component in merged_back:
                tag_ref = f"v{version}"
            elif component in resuming:
                branch = release.release_branch_name(version)
                if _origin_ref_sha(directory, f"refs/heads/{branch}", runner)[1] is not None:
                    branch_ref = f"origin/{branch}"
                elif f"v{version}" in ((existing_tags or {}).get(component) or ()):
                    tag_ref = f"v{version}"
        at = release_clean.resolve_ref(
            ref, default_ref=default_ref, branch_ref=branch_ref, tag_ref=tag_ref,
            rehearsed_sha=(rehearsed or {}).get(component), use_rehearsed=has_record)
        results[component] = (at, _tree_hits(directory, at, checker, active))
    return release_clean.refusals(results), skipped


_RUN_LIST = ["gh", "run", "list", "--workflow", "release-rehearsal.yml", "--event", "workflow_dispatch",
             "--limit", str(release_rehearsal_gate.WINDOW), "--json", "databaseId,displayTitle,conclusion,createdAt"]


def _gh_json(run, argv: list, cwd: str):
    """The parsed JSON `argv` prints, or None when `gh` fails or prints something else."""
    rc, out = run(argv, cwd)
    try:
        return json.loads(out) if rc == 0 else None
    except ValueError:
        return None


def _origin_sha(directory: str, run) -> str:
    """`origin/<default>`'s commit in `directory`, or "" when git could not read it."""
    rc, out = run(["git", "-C", directory, "rev-parse", f"origin/{_default_branch(directory, run)}"], None)
    return out.strip() if rc == 0 else ""


def _cut_record(umbrella: str, version: str, run) -> Mapping | None:
    """The rehearsal record this version's cut left at origin, or None when absent, unreadable or malformed."""
    text = release_resume.read_record(umbrella, version, run)
    return None if text is None else release_rehearsal_gate.parse_record(text)


def _recorded_run(run, run_id: int, umbrella: str) -> tuple[Mapping | None, list]:
    """The one run `gh run view` shows for `run_id` and its jobs; `(None, [])` when `gh` fails."""
    view = _gh_json(run, ["gh", "run", "view", str(run_id), "--json", "conclusion,jobs"], umbrella)
    return (view, view.get("jobs") or []) if isinstance(view, dict) else (None, [])


def _rehearsed_shas(plan_steps: list[dict], resuming: Collection[str], version: str, root: str, overrides: dict,
                    umbrella: str, run, existing_tags: Mapping[str, Collection[str] | None] | None = None,
                    record: Mapping | None = None) -> dict[str, str]:
    """The commit each cut repo is rehearsed at: `origin/<default>`'s, or for a repo in `resuming` the merge base of
    that and `origin/release/<version>`, since the default branch has moved on since the branch was cut.
    A resuming component that already has `v<version>` on its remote is no longer tagged by the plan, so it is
    rehearsed at the commit that tag points at. "" when git could not read it.
    A `record` of the cut names the commits it was rehearsed at, and those win; a name it leaves empty is read live."""
    tagged = {step["component"] for step in plan_steps if step["kind"] == "tag"}
    peeled = {name for name in resuming
              if name != release.UMBRELLA and name not in tagged and f"v{version}" in ((existing_tags or {}).get(name) or ())}
    directories = {release.UMBRELLA: umbrella} | {
        name: release.component_dir(root, name, overrides) for name in sorted(tagged | peeled)}

    def sha_of(name: str, directory: str) -> str:
        if name in peeled:
            rc, out = run(["git", "-C", directory, "rev-parse", f"v{version}^{{commit}}"], None)
            return out.strip() if rc == 0 else ""
        if name not in resuming:
            return _origin_sha(directory, run)
        default = _default_branch(directory, run)
        rc, out = run(release.merge_base_argv(directory, f"origin/{default}",
                                              f"origin/{release.release_branch_name(version)}"), None)
        return out.strip() if rc == 0 else ""
    recorded = {release.UMBRELLA: record["coxswain"], "dash": record["dash"]} if record else {}
    return {name: recorded[name] if name in recorded else sha_of(name, directory)
            for name, directory in directories.items()}


def _resuming(manifest: dict, version: str, pinned_commits: dict, umbrella: str, root: str, overrides: dict,
              run, existing_tags: Mapping[str, Collection[str] | None] | None = None) -> tuple[set[str], set[str]]:
    """`(resuming, merged_back)` over the umbrella (`coxswain`) and the tagged components, judged by
    `release_progress`. A repo whose origin lists `release/<version>` is resuming; so is one whose cut is over (no
    branch, `v<version>` listed and already on `origin/<default>`), which is also in `merged_back`. While the
    umbrella's branch is still listed, a component with `v<version>` and no branch has merged back and deleted it.
    An origin that cannot be read is not resuming: a tag collision there refuses."""
    ref = f"refs/heads/{release.release_branch_name(version)}"
    directories = {release.UMBRELLA: umbrella} | {
        name: release.component_dir(root, name, overrides)
        for name in release.tagged_components(manifest, version, pinned_commits)}
    listed = {name for name, directory in directories.items() if _origin_ref_sha(directory, ref, run)[1] is not None}
    tagged = {name for name in directories if f"v{version}" in ((existing_tags or {}).get(name) or ())}

    def finished(name: str) -> bool:
        directory = directories[name]
        tag_sha = _origin_ref_sha(directory, f"refs/tags/v{version}", run)[1]
        in_default = tag_sha is not None and _holds(directory, _default_branch(directory, run), tag_sha, run)
        return release_progress.merged_back(None, tag_sha, in_default)

    done = {name for name in sorted(tagged - listed) if finished(name)}
    return release_progress.resuming(listed, tagged, done, release.UMBRELLA), done


def _rehearsal_steps(a: argparse.Namespace, plan_steps: list[dict], root: str, overrides: dict, umbrella: str,
                     run, shas: Mapping[str, str] | None = None, record: Mapping | None = None,
                     notes_text: str | None = None) -> list[dict]:
    """The rehearsal gate's steps. This edge reads the origin commit of the coxswain checkout (and of dash when
    the plan tags it), the checkout's tags, the notes and `gh`; `release_rehearsal_gate.decide` judges.
    `shas` are those commits when the caller already computed them (`_rehearsed_shas`).
    A `record` of the cut is judged by `decide_recorded`, fetching only its run and jobs by id: no title is built
    and no run is listed. Without one, a pass carries the `run_title` it matched, for the record the cut writes.
    `notes_text` is the release's notes page when a resume read it from the release; else the checkout's is read.
    An override skips the `gh` calls."""
    if notes_text is None:
        notes_text = _read_text_or_none(Path(umbrella) / "docs" / "releases" / f"{a.version}.md") or ""
    declared = release_migrations.parse_declaration(notes_text)
    if isinstance(declared, release_migrations.MigrationError):
        return [{"kind": "refuse", "component": "rehearsal", "detail": declared.message}]
    if record is not None:
        if shas is None:
            shas = _rehearsed_shas(plan_steps, (), a.version, root, overrides, umbrella, run, record=record)
        found, jobs = (None, []) if a.allow_no_rehearsal is not None else _recorded_run(run, record["run_id"], umbrella)
        return release_rehearsal_gate.decide_recorded(record, found, jobs, declared or (), a.allow_no_rehearsal,
                                                      notes_text, shas=shas)
    if shas is None:
        shas = _rehearsed_shas(plan_steps, (), a.version, root, overrides, umbrella, run)
    _, tag_out = run(["git", "-C", umbrella, "tag", "--list"], None)
    previous = release_notes_prs.previous_tag(tag_out.split(), a.version) or ""
    runs = [] if a.allow_no_rehearsal is not None else _gh_json(run, _RUN_LIST, umbrella)
    if runs is None:
        return [{"kind": "refuse", "component": "rehearsal", "detail": "gh run list for release-rehearsal.yml failed"}]

    def jobs_of(found):
        view = _gh_json(run, ["gh", "run", "view", str(found["databaseId"]), "--json", "jobs"], umbrella)
        return view.get("jobs", []) if isinstance(view, dict) else []
    title = release_rehearsal_gate.run_title(shas.get("coxswain") or "", shas.get("dash") or release_rehearsal_gate.PINNED,
                                             previous, declared or ())
    steps = release_rehearsal_gate.decide(runs, jobs_of, shas, previous, declared or (), a.allow_no_rehearsal,
                                          notes_text)
    return [{**step, "run_title": title} if "run_id" in step else step for step in steps]


def _checkouts(a: argparse.Namespace) -> tuple[Path, str, str, dict]:
    """`(manifest_path, umbrella, root, overrides)`: the manifest (default `manifest.toml` here), the coxswain
    checkout holding it (`--umbrella` overrides), the directory beside it where dash and the tap are looked
    for (`--root`, default the checkout's parent), and the `--checkout NAME=PATH` overrides."""
    manifest_path = Path(a.manifest) if a.manifest else Path("manifest.toml")
    umbrella = str(Path(getattr(a, "umbrella", None) or manifest_path.resolve().parent))
    root = a.root or str(Path(umbrella).resolve().parent)
    overrides = dict(pair.split("=", 1) for pair in (a.checkout or []))
    return manifest_path, umbrella, root, overrides


def _index_changed(umbrella: str, version: str, manifest: dict, tagged: set[str], index_text: str | None = None) -> bool:
    """True when `tagged` renders a different index than `index_text`, else than the file on disk; absent reads as empty."""
    index_path = Path(umbrella) / "docs" / "releases" / "index.md"
    existing = index_text if index_text is not None else index_path.read_text() if index_path.exists() else ""
    return release.release_index_text(existing, version, manifest, tagged=tagged) != existing


_RELEASE_PYPROJECT = "pyproject.toml"
_RELEASE_INDEX = "docs/releases/index.md"


def _release_state(umbrella: str, version: str, run) -> tuple[Mapping | None, str | None, str | None]:
    """`(record, branch_sha, tag_sha)`: what origin holds of this release, each None when absent or unreadable."""
    return (_cut_record(umbrella, version, run), release_resume.release_branch_sha(umbrella, version, run),
            _origin_ref_sha(umbrella, f"refs/tags/v{version}", run)[1])


def _release_source(version: str, record: Mapping | None, branch_sha: str | None, tag_sha: str | None) -> str | None:
    """The ref a resume reads the release's files at: origin's release branch, else the recorded commit, else the tag.
    None when the release has no state, and the checkout's files are then the release's."""
    if branch_sha:
        return f"origin/{release.release_branch_name(version)}"
    return (record or {}).get("coxswain") or (f"v{version}" if tag_sha else None)


def _release_files(umbrella: str, source: str, version: str, run) -> dict[str, str | None]:
    """`manifest.toml`, the version's notes page, `pyproject.toml` and the releases index as they are at `source`."""
    paths = ("manifest.toml", f"docs/releases/{version}.md", _RELEASE_PYPROJECT, _RELEASE_INDEX)
    return {path: release_resume.file_at(umbrella, source, path, run) for path in paths}


def _release_facts(files: Mapping[str, str | None], version: str) -> dict:
    """The facts `gather_version_facts` reads off the working tree, taken from the release's files instead."""
    pyproject = files.get(_RELEASE_PYPROJECT)
    try:
        parsed = tomllib.loads(pyproject) if pyproject else {}
    except tomllib.TOMLDecodeError:
        parsed = {}
    return {"notes_text": files.get(f"docs/releases/{version}.md") or "", "umbrella_pyproject": parsed}


def _release(a: argparse.Namespace) -> int:
    manifest_path, umbrella, root, overrides = _checkouts(a)
    manifest = _load_manifest(manifest_path)
    if manifest is None:
        print(f"refusing: no manifest at {manifest_path}")
        return 2
    remote = _maintainer_remote_url(umbrella)
    if remote is None or not release.is_maintainer_remote(remote):
        print(f"refuse: {umbrella} is not a {release.UMBRELLA_REPO} checkout (devtools release runs on a maintainer's machine)")
        return 2
    component_dirs = release_check.component_dirs_for(umbrella, manifest, overrides, root)
    # The notes text is the first gate: a blank refuses before any git step runs, the fetch included.
    blanks = [] if a.tap_only else release.gate(release_check.run_checks(release_check.gather_version_facts(
        manifest, str(manifest_path), {}, umbrella), (release_check.check_notes_blanks,)), None)
    state = None
    if blanks:
        # Blanks in the checkout's page refuse a release with no state. A release with state is judged on its own
        # notes by the drift gate below, so a main holding a draft for a newer version cannot refuse its resume.
        state = _release_state(umbrella, a.version, _stdout_run)
        if _release_source(a.version, *state) is not None:
            blanks = []
    if blanks:
        for step in blanks:
            print(f"refuse {step['component']}: {step['detail']}")
        return 2 if a.dry_run else _after_release(2, a.version, blanks, *_notify_config(_profile_path(a.profile, os.environ)),
                                                  time.time(), failed=f"refuse {blanks[0]['component']}")
    # Fetch once per checkout before anything is planned, so no plan reads stale refs. A tap-only
    # resume runs after the cut and fetches only the tap clone, in its own step.
    fetch_failures: dict[str, str] = {}
    prefetched: frozenset = frozenset()
    if not a.tap_only:
        results = {directory: _fetch_checkout(directory, _real_run)
                   for directory in dict.fromkeys([*component_dirs.values(), umbrella])}
        fetch_failures = {directory: reason for directory, (ok, reason) in results.items() if not ok}
        prefetched = frozenset(directory for directory, (ok, _) in results.items() if ok)
    # A release with state (its record, its origin branch, its tag) is read from that, so a checkout that has moved
    # on cannot refuse it. One lookup of the record feeds the files, the rehearsal gate and the rehearsed commits.
    state = state or ((None, None, None) if a.tap_only else _release_state(umbrella, a.version, _stdout_run))
    record = state[0]
    source = None if a.tap_only else _release_source(a.version, *state)
    files = {} if source is None else _release_files(umbrella, source, a.version, _stdout_run)
    if source is not None:
        try:
            manifest = tomllib.loads(files["manifest.toml"] or "")
        except tomllib.TOMLDecodeError:
            manifest = {}
        if not manifest:
            print(f"refusing: no readable manifest.toml at {source}")
            return 2
        component_dirs = release_check.component_dirs_for(umbrella, manifest, overrides, root)
    plan = release_check.facts_plan(umbrella, manifest, component_dirs)
    facts = {**plan, **release_check.gather_version_facts(manifest, str(manifest_path), component_dirs, umbrella),
             **(_release_facts(files, a.version) if source is not None else {})}
    components = manifest.get("components", {})
    umbrella_slug = release.umbrella_release_slug(manifest, _repository_url())
    existing_tags = {name: _remote_tags(spec["repo"]) for name, spec in components.items() if spec.get("repo")}
    existing_tags[release.UMBRELLA] = _remote_tags(umbrella_slug)
    comp_refs: dict[str, str | None] = {}
    comp_pyprojects: dict[str, tuple[str | None, dict | None]] = {}
    comp_cargos: dict[str, tuple[str | None, dict | None]] = {}
    if source is not None:
        for name, spec in components.items():
            if not spec.get("repo"):
                continue
            comp_ref = release_resume.component_release_ref(
                component_dirs[name], a.version, existing_tags.get(name), _real_run)
            comp_refs[name] = comp_ref
            if comp_ref is not None:
                py_pair = release_resume.component_toml_at(component_dirs[name], comp_ref, "pyproject.toml", _stdout_run)
                cargo_pair = release_resume.component_toml_at(component_dirs[name], comp_ref, "Cargo.toml", _stdout_run)
                comp_pyprojects[name] = py_pair
                comp_cargos[name] = cargo_pair
                if py_pair[1] is not None:
                    facts["component_pyprojects"][name] = py_pair[1]
                elif cargo_pair[1] is not None:
                    facts["component_pyprojects"][name] = {}
                if cargo_pair[1] is not None:
                    facts["component_cargos"][name] = cargo_pair[1]
    drifts = release_check.run_checks(facts)
    pinned_commits = {}
    for name, spec in components.items():
        if spec.get("repo"):
            directory = component_dirs[name]
            # origin/<default>, not HEAD: a component with only remote commits is changed, not pinned.
            ref = f"origin/{_default_branch(directory, _real_run)}"
            rc, out = _stdout_run(["git", "-C", directory, "rev-list", f"{spec['tag']}..{ref}", "--count"], None)
            count = int(out.strip()) if rc == 0 and out.strip().isdigit() else 0
            branch_ref = f"origin/{release.release_branch_name(a.version)}"
            if source is not None and (spec.get("tag") == f"v{a.version}" or comp_refs.get(name) == branch_ref):
                count = max(count, 1)
            pinned_commits[name] = count
    component_versions = {}
    cargo_versions = {}
    for name, directory in component_dirs.items():
        py_text, py_doc = comp_pyprojects.get(name, (None, None))
        cargo_text, cargo_doc = comp_cargos.get(name, (None, None))
        if py_text is not None and py_doc is not None:
            found = release.component_version(py_text)
            if found is not None:
                component_versions[name] = found
            continue
        if cargo_text is not None and cargo_doc is not None:
            found = cargo_doc.get("package", {}).get("version")
            if found is not None:
                cargo_versions[name] = found
            continue
        pyproject_path = Path(directory) / "pyproject.toml"
        if not pyproject_path.exists():
            found = facts.get("component_cargos", {}).get(name, {}).get("package", {}).get("version")
            if found is not None:
                cargo_versions[name] = found
            continue
        found = release.component_version(pyproject_path.read_text())
        if found is not None:
            component_versions[name] = found
    repository_url = _repository_url()
    tap_state = _tap_state(release.component_dir(root, release.TAP_CHECKOUT, overrides))

    resuming, merged_back = (set(), set()) if a.tap_only else _resuming(
        manifest, a.version, pinned_commits, umbrella, root, overrides, _real_run, existing_tags)
    for name in sorted(merged_back):
        print(f"resume {name}: v{a.version} is on the default branch and release/{a.version} is gone; its cut is done")

    def plan_for(index_changed: bool) -> list[dict]:
        return release.release_plan(
            manifest, a.version, existing_tags, component_versions=component_versions, pinned_commits=pinned_commits,
            repository_url=repository_url, tap_state=tap_state, cargo_versions=cargo_versions,
            tap_only=a.tap_only, index_changed=index_changed, resuming=resuming)

    # `rejoined` is the tagged set the executor's notes step renders with, so the two renderings agree.
    plan_steps = plan_for(False)
    index_text = files.get(_RELEASE_INDEX) or "" if source is not None else None
    if not a.tap_only and _index_changed(umbrella, a.version, manifest, release.rejoined(plan_steps), index_text):
        plan_steps = plan_for(True)
    # The drift gate guards a cut; a tap-only resume runs after the cut landed and reads only PyPI and the tap clone.
    # One lookup of the rehearsed commits feeds both the rehearsal gate and the executor's `release_branch` steps.
    rehearsed = {} if a.tap_only else _rehearsed_shas(plan_steps, resuming, a.version, root, overrides, umbrella,
                                                     _stdout_run, existing_tags, record)
    steps = plan_steps if a.tap_only else (_rehearsal_steps(a, plan_steps, root, overrides, umbrella, _stdout_run,
                                                            rehearsed, record,
                                                            files.get(f"docs/releases/{a.version}.md") or ""
                                                            if source is not None else None)
                                           + release.gate(drifts, a.allow_doc_drift, plan_steps) + plan_steps)
    if not a.tap_only:
        # Every tree the release pins, the coxswain checkout's included, is checked at that exact ref, dry run or not.
        unclean, skipped = _clean_gate(
            plan_steps, root, overrides, umbrella, os.environ,
            version=a.version, rehearsed=rehearsed, resuming=resuming, merged_back=merged_back,
            has_record=record is not None, existing_tags=existing_tags, run=_real_run)
        if skipped:
            print(skipped)
        steps = unclean + steps
    if a.dry_run:
        for step in steps:
            if step["kind"] == "tap_formula_pr":
                # Read-only: the dry run names the base from the cached origin/HEAD and never runs `git fetch`.
                default = _default_branch(release.component_dir(root, release.TAP_CHECKOUT, overrides), _real_run)
                print(f"tap_formula_pr {step['component']}: {_release_detail(step)}")
                print(f"tap_formula_pr {step['component']}: would fetch origin, then branch {step['branch']} "
                      f"from origin/{default} (default branch {default})")
                print("tap_formula_pr tap: formula depends on libpq; no psycopg-binary wheel is fetched")
                print("tap_formula_pr tap: pyarrow is left out of the formula; caveats say traces are kept as "
                      "JSON and the traces extra gives Parquet")
                print(f"tap_formula_pr tap: would run install-proof.yml with tap_ref={step['branch']} "
                      f"version={a.version}; any conclusion but success exits non-zero, and the tap PR is "
                      "left open for the maintainer to merge")
            else:
                print(f"{step['kind']} {step['component']}: {_release_detail(step)}")
        refused = 0
        for name, directory in ([] if a.tap_only else _tagged_checkouts(steps, root, overrides, umbrella)):
            reason = fetch_failures.get(directory) or _sync_gate(
                directory, _default_branch(directory, _real_run), _stdout_run)
            if reason:
                refused += 1
                print(f"refuse {name}: {reason}")
        return 2 if refused or any(step["kind"] == "refuse" for step in steps) else 0
    path = _profile_path(a.profile, os.environ)
    passed = next((step for step in steps if "run_id" in step), None)
    if record is None and passed is not None and not any(step["kind"] == "refuse" for step in steps):
        # A passing rehearsal is recorded before any release step runs, so a resume judges that run, not a title.
        made = release_rehearsal_gate.new_record(a.version, rehearsed["coxswain"], rehearsed.get("dash", ""),
                                                 passed["run_id"], passed["run_title"])
        ok, detail = release_resume.write_record(umbrella, a.version, rehearsed["coxswain"],
                                                 release_rehearsal_gate.record_text(made), _real_run)
        if not ok:
            ref = release_resume.record_ref(a.version)
            print(f"refuse rehearsal: could not record the rehearsal at {ref}: {detail}")
            return _after_release(2, a.version, steps, *_notify_config(path), time.time(), failed="refuse rehearsal")
    printed = _Tee(sys.stdout)
    with contextlib.redirect_stdout(printed):
        # A tap-only resume tags nothing, so it has no sync gate to feed.
        gate = {} if a.tap_only else {"prefetched": prefetched, "count_run": _stdout_run, "rehearsed": rehearsed,
                                      "merged_back": merged_back, **({"files": files} if source is not None else {})}
        rc = _release_execute(steps, a.version, root, overrides, umbrella, _real_run, manifest, str(manifest_path),
                              **gate)
    failed = (_failed_step(printed.text) or f"exit {rc}") if rc != 0 else None
    return _after_release(rc, a.version, steps, *_notify_config(path), time.time(), failed=failed)


def _backfill_github_releases(a: argparse.Namespace) -> int:
    """Walks the checkout's docs/releases/<version>.md files oldest-first,
    creating or editing the GitHub Release for every tagged repo at that
    version whose body doesn't already match the one this command would
    write, so a rerun touches nothing already current. Each version's own
    manifest.toml — `git show v<version>:manifest.toml`, falling back to the
    manifest at HEAD when that tag predates the file — decides every
    component's tag; a component not tagged at that version is skipped, since
    its release was already backfilled at the version it was actually cut and
    a later cut must never rewrite it. Through 0.47.0 the manifest named the
    tools, graphs, cartridges and crew repositories too; their checkouts are
    looked for under `--root` the same way dash's is. `from_tag` carries
    forward the last tag this walk saw for a component, mirroring the live
    step's own pre-bump `spec["tag"]` read rather than the already-bumped
    value that version's own manifest now shows. The first failed `gh` write
    stops the walk, the same as the live `github_release` step."""
    umbrella = str(Path(a.umbrella or "."))
    root = a.root or str(Path(umbrella).resolve().parent)
    head_manifest = _load_manifest(Path(umbrella) / "manifest.toml") or {}
    repository_url = _repository_url()
    releases_dir = Path(umbrella) / "docs" / "releases"
    versions = release.versions_oldest_first(p.stem for p in releases_dir.glob("*.md") if p.stem != "index")
    previous_tag: dict[str, str] = {}
    for version in versions:
        show_rc, show_out = _real_run(["git", "-C", umbrella, "show", f"v{version}:manifest.toml"], None)
        manifest = tomllib.loads(show_out) if show_rc == 0 else head_manifest
        slug = release.umbrella_release_slug(manifest, repository_url)
        notes_path = f"docs/releases/{version}.md"
        link = f"https://github.com/{slug}/releases/tag/v{version}"
        items = [("coxswain", slug, f"v{version}", umbrella, None, None, f"coxswain {version}")]
        for name, spec in manifest.get("components", {}).items():
            if not spec.get("repo"):
                continue
            # Through 0.47.0 a component without `lockstep = false` was cut with every release; from the first
            # CalVer release on, only the manifest's own tag says a component was tagged at that version.
            tagged_here = spec.get("tag") == f"v{version}" or (
                not release_version.is_calver(version) and spec.get("lockstep", True))
            tag = f"v{version}"
            from_tag = previous_tag.get(name, spec.get("tag"))
            previous_tag[name] = spec.get("tag")
            if tagged_here:
                items.append((name, spec["repo"], tag, release.component_dir(root, name),
                              f"## coxswain-{name}", from_tag, f"coxswain-{name} {version}"))
        for _name, repo, tag, directory, heading, from_tag, title in items:
            if not Path(directory).is_dir():
                # An old manifest can name a component that has no checkout
                # here (the 0.2.0 `hud`); its release is not ours to write.
                print(f"skipped {repo} {tag}: no checkout at {directory}")
                continue
            text = (Path(umbrella, notes_path).read_text(encoding="utf-8") if heading is None else
                    _github_release_notes_text(umbrella, notes_path, heading, from_tag, link))
            view_rc, view_out = _real_run(release.github_release_body_argv(tag), directory)
            state = "created" if view_rc != 0 else ("already-current" if view_out.strip() == text.strip() else "edited")
            prefix = "would " if a.dry_run else ""
            shown = {"created": "create", "edited": "edit"}.get(state, state) if a.dry_run else state
            if state != "already-current" and not a.dry_run:
                with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False) as tmp:
                    tmp.write(text)
                argv = (release.github_release_create_argv(tag, title, tmp.name) if state == "created" else
                        release.github_release_edit_argv(tag, tmp.name))
                write_rc, write_out = _real_run(argv, directory)
                if write_rc != 0:
                    print(f"FAILED {repo} {tag}: {write_out.strip()}")
                    return 2
            print(f"{prefix}{shown} {repo} {tag}")
    return 0


def _release_check(a: argparse.Namespace) -> int:
    manifest_path, umbrella, root, overrides = _checkouts(a)
    manifest = _load_manifest(manifest_path)
    if manifest is None:
        print(f"refusing: no manifest at {manifest_path}")
        return 2
    component_dirs = release_check.component_dirs_for(umbrella, manifest, overrides, root)
    plan = release_check.facts_plan(umbrella, manifest, component_dirs)
    facts = {
        **plan,
        **release_check_cli.gather_cli_facts(umbrella),
        **release_check_manifest.gather_manifest_facts(manifest, str(manifest_path), plan["component_docs"], plan["release_notes"]),
        **release_check_notes.gather_notes_facts(umbrella, manifest, subprocess.run, component_dirs),
        **release_check_pages.gather_page_facts(umbrella, manifest, subprocess.run, component_dirs),
        **release_check_readmes.gather_readmes_facts(
            plan["readmes"], manifest, release_check_readmes.resolve_docs_base(str(Path(umbrella) / "mkdocs.yml"))
        ),
        **release_check.gather_version_facts(manifest, str(manifest_path), component_dirs, umbrella),
        **release_check_index.gather_release_index_facts(umbrella),
    }
    drifts = release_check.run_checks(facts)
    rendered = release_check.render(drifts, len(release_check.CHECKS))
    print(json.dumps({"checks_run": len(release_check.CHECKS), "drifts": release_check.to_json(drifts)}) if a.json else rendered)
    return 0


def _text_run(argv: list[str]) -> str:
    """stdout of `argv`; a failing command raises, so a draft never reads half a window."""
    return subprocess.run(argv, capture_output=True, text=True, check=True).stdout


def _claude_complete(prompt: str) -> str:
    """The `--cheap-opener` model call: one non-interactive `claude -p` on the haiku tier."""
    return subprocess.run(["claude", "-p", "--model", "haiku"], input=prompt, capture_output=True, text=True,
                          check=True).stdout.strip()


_DRAFT_FAILURES = (subprocess.CalledProcessError, OSError, ValueError, KeyError)


def _bumped_components(steps: list[dict]) -> list[str]:
    """Components the plan tags: a `tag` or `rejoin` step names each one; `pinned` and the umbrella's `tag_self` do not."""
    return [step["component"] for step in steps if step["kind"] in ("tag", "rejoin")]


def _draft_plan(manifest: dict, version: str, root: str, overrides: dict, run: Callable[[list[str]], str],
                umbrella_slug: str = release.UMBRELLA_REPO) -> list[dict]:
    """`release.release_plan` fed the way `_release` feeds it: remote tags per repo (the coxswain repository's
    under `coxswain`), commits past each pin. The tap is not this command's concern, so it reads as clean."""
    def as_pair(argv: list, cwd: str | None) -> tuple:
        try:
            return 0, run(argv)
        except _DRAFT_FAILURES:
            return 1, ""

    components = {name: spec for name, spec in manifest.get("components", {}).items() if spec.get("repo")}
    existing_tags = {}
    for name, repo in [*((name, spec["repo"]) for name, spec in components.items()), (release.UMBRELLA, umbrella_slug)]:
        try:
            existing_tags[name] = release.parse_ls_remote(run(["git", "ls-remote", "--tags", f"https://github.com/{repo}.git"]))
        except _DRAFT_FAILURES:
            existing_tags[name] = None
    pinned_commits = {}
    for name, spec in components.items():
        directory = release.component_dir(root, name, overrides)
        # origin/<default>, not HEAD: a component with only remote commits is changed, not pinned.
        rc, out = as_pair(["git", "-C", directory, "rev-list", f"{spec['tag']}..origin/{_default_branch(directory, as_pair)}",
                           "--count"], None)
        pinned_commits[name] = int(out.strip()) if rc == 0 and out.strip().isdigit() else 0
    return release.release_plan(manifest, version, existing_tags, pinned_commits=pinned_commits)


def _opened(text: str, version: str, complete: Callable[[str], str]) -> str:
    """`text` with the opener blank filled from its own bullets; the marker stays, with the reason printed, when no draft passes."""
    bullets = [line[2:] for line in text.splitlines() if line.startswith("- ")]
    try:
        opener = release_notes_opener.draft_opener(version, bullets, complete)
    except _DRAFT_FAILURES as exc:
        print(f"opener left blank: the model call failed: {exc}")
        return text
    if opener is None:
        print("opener left blank: the draft broke the opener rules twice (3 to 5 sentences, no banned words or marks)")
        return text
    return release_notes_blanks.replace_blank(text, "opener", opener)


def _release_notes_draft(a: argparse.Namespace, run: Callable[[list[str]], str] = _text_run,
                         complete: Callable[[str], str] | None = None) -> int:
    """`notes-draft <version>`: write docs/releases/<version>.md from the PRs merged since each bumped
    component's previous tag, then register it in the releases index and the nav. Reads and writes live
    here; the modules compute. A finished file (no blanks left) is refused, never overwritten."""
    manifest_path, umbrella_dir, root, overrides = _checkouts(a)
    manifest = _load_manifest(manifest_path)
    if manifest is None:
        print(f"refusing: no manifest at {manifest_path}")
        return 2
    umbrella = Path(umbrella_dir)
    notes_path = umbrella / "docs" / "releases" / f"{a.version}.md"
    index_path = umbrella / "docs" / "releases" / "index.md"
    nav_path = umbrella / "mkdocs.yml"
    existing = _read_text_or_none(notes_path)
    if existing is not None and not release_notes_blanks.find_blanks(existing):
        print(f"refuse: {notes_path} has no blanks left; a finished file is never overwritten")
        return 2
    umbrella_slug = release.umbrella_release_slug(manifest, _repository_url())
    try:
        steps = _draft_plan(manifest, a.version, root, overrides, run, umbrella_slug)
        refusals = [step["detail"] for step in steps if step["kind"] == "refuse"]
        if refusals:
            print("\n".join(f"refuse: {detail}" for detail in refusals))
            return 2
        components = manifest.get("components", {})
        bumped = _bumped_components(steps)
        windows = {name: release_notes_prs.gather_component_prs(
            run, name, components[name]["repo"], release.component_dir(root, name, overrides), a.version) for name in bumped}
        windows[release_notes_draft.UMBRELLA] = release_notes_prs.gather_component_prs(
            run, release_notes_draft.UMBRELLA, umbrella_slug, str(umbrella), a.version)
    except _DRAFT_FAILURES as exc:
        print(f"refuse: could not gather the merged PRs: {exc}")
        return 2
    # The manifest still names the previous version until the cut bumps it; the draft describes this one.
    this_release = {**manifest, "coxswain": {**manifest.get("coxswain", {}), "version": a.version}}
    # unknown: where migration files live; none are read, so Upgrading says "no migrations" until a path is named.
    facts = release_notes_prs.upgrade_facts(this_release, [])
    listed = [(name, a.version if name in bumped else spec["tag"].removeprefix("v"))
              for name, spec in components.items() if spec.get("tag")]
    text = release_notes_draft.render_notes(a.version, {name: prs for name, (_, prs) in windows.items()}, listed, facts)
    if a.cheap_opener:
        text = _opened(text, a.version, complete or _claude_complete)
    index_text, nav_text = _read_text_or_none(index_path), _read_text_or_none(nav_path)
    missing = [str(path) for path, body in ((index_path, index_text), (nav_path, nav_text)) if body is None]
    if missing:
        print(f"refuse: cannot read {', '.join(missing)}")
        return 2
    tags = [(name, f"v{a.version}" if name in bumped else spec["tag"]) for name, spec in components.items() if spec.get("tag")]
    try:
        registered = [(index_path, release_notes_index.add_index_rows(index_text, a.version, tags)),
                      (nav_path, release_notes_index.add_nav_line(nav_text, a.version))]
    except ValueError as exc:
        print(f"refuse: {exc}")
        return 2
    notes_path.parent.mkdir(parents=True, exist_ok=True)
    for path, body in [(notes_path, text), *registered]:
        if _read_text_or_none(path) != body:
            path.write_text(body, encoding="utf-8")
    print(f"wrote {notes_path}")
    print(f"blanks still to fill: {', '.join(release_notes_blanks.find_blanks(text)) or 'none'}")
    return 0


def _dev_commands(a: argparse.Namespace) -> int:
    """`cox dev commands render`: rewrite the README's marked Commands block,
    and with --pages-dir the slash-command pages, from `COMMAND_TABLE`."""
    # tools' public command table is the input; imported here so the release
    # commands never import the whole cox CLI.
    from agent_tools.cli import COMMAND_TABLE
    from devtools import commands_render

    if a.target in ("all", "readme"):
        readme = Path(a.readme)
        text = _read_text_or_none(readme)
        if text is None:
            print(f"commands render: cannot read {readme}"); return 2
        updated = commands_render.splice(text, commands_render.render_readme_block(COMMAND_TABLE))
        if updated is None:
            print(f"commands render: {readme} lacks the {commands_render.BEGIN} / {commands_render.END} markers"); return 2
        readme.write_text(updated, encoding="utf-8")
    if a.target == "pages" and not a.pages_dir:
        print("commands render: --target pages needs --pages-dir"); return 2
    if a.target in ("all", "pages") and a.pages_dir:
        out = Path(a.pages_dir)
        out.mkdir(parents=True, exist_ok=True)
        for name, page in commands_render.render_pages(COMMAND_TABLE).items():
            (out / name).write_text(page, encoding="utf-8")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="uv run --frozen python -m devtools",
                                description="maintainer commands for the Coxswain repositories; not needed to use Coxswain")
    sub = p.add_subparsers(dest="cmd", required=True)

    rel = sub.add_parser("release", help="the CalVer release plan for this checkout (bump, tag, publish, GitHub release, tap PR), or (without --dry-run) runs it")
    rel.add_argument("version", help="CalVer YYYY.M.N, such as 2026.10.0")
    rel.add_argument("--manifest", help="default: manifest.toml in the current directory")
    rel.add_argument("--dry-run", action="store_true")
    rel.add_argument("--tap-only", dest="tap_only", action="store_true",
                     help="run only the tap formula PR, for a version already tagged here (and on dash when the release tagged it)")
    rel.add_argument("--root", default=None, help="where the dash and homebrew-coxswain checkouts sit; default: the checkout's parent")
    rel.add_argument("--checkout", action="append", default=None, metavar="NAME=PATH",
                     help="dash=PATH or homebrew-coxswain=PATH when not under --root")
    rel.add_argument("--umbrella", help="the coxswain checkout; default: the manifest's directory")
    rel.add_argument("--profile", metavar="PATH",
                     help="agent-tools profile whose notify.ntfy receives a release_cut push; default: $AGENT_TOOLS_PROFILE")
    rel.add_argument("--allow-doc-drift", dest="allow_doc_drift", metavar="REASON", default=None,
                     help="proceed despite a standing release-check drift, naming why")
    rel.add_argument("--allow-no-rehearsal", dest="allow_no_rehearsal", metavar="REASON", default=None,
                     help="cut without a passing rehearsal run, naming why; the release notes must carry the same reason")
    rel.set_defaults(fn=_release)

    chk = sub.add_parser("release-check", help="gather facts and print drifts between the CLI, the manifest, the docs and the release notes")
    chk.add_argument("--manifest")
    chk.add_argument("--root", default=None)
    chk.add_argument("--json", action="store_true")
    chk.add_argument("--checkout", action="append", default=None, metavar="NAME=PATH")
    chk.set_defaults(fn=_release_check)

    draft = sub.add_parser("notes-draft", help="write docs/releases/<version>.md from the PRs merged since the last tag (and dash's, when it changed), and register it in the index and nav")
    draft.add_argument("version")
    draft.add_argument("--cheap-opener", dest="cheap_opener", action="store_true",
                       help="fill the opener blank with a short model draft; the Known gaps blank is always left")
    draft.add_argument("--manifest")
    draft.add_argument("--root", default=None)
    draft.add_argument("--checkout", action="append", default=None, metavar="NAME=PATH")
    draft.add_argument("--umbrella")
    draft.set_defaults(fn=_release_notes_draft)

    back = sub.add_parser("backfill-github-releases",
                          help="walk the umbrella's past docs/releases/<version>.md files oldest-first, creating or editing the GitHub Release for every tagged repo missing or drifted from one")
    back.add_argument("--umbrella", default=None, help="the coxswain checkout; default: the current directory")
    back.add_argument("--root", default=None, help="where component checkouts sit for releases through 0.47.0, and dash's; default: the checkout's parent")
    back.add_argument("--dry-run", action="store_true")
    back.set_defaults(fn=_backfill_github_releases)

    cmds = sub.add_parser("commands", help="write the plugin's slash-command pages and the README's Commands section from the command table")
    cmds.add_argument("verb", choices=("render",), help="the only action: render")
    cmds.add_argument("--target", choices=("all", "pages", "readme"), default="all")
    cmds.add_argument("--pages-dir", help="where the slash-command pages are written; without it only the README is rendered")
    cmds.add_argument("--readme", default=str(TOOLS_README), help="default: src/tools/README.md in this checkout")
    cmds.set_defaults(fn=_dev_commands)
    return p


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(sys.argv[1:] if argv is None else list(argv))
    return a.fn(a)
