"""Wait for pull request checks and branch protection / repository ruleset required checks."""

from __future__ import annotations

import json
import time
from pathlib import Path

from devtools import release, release_required_checks, run_status

_NO_CHECKS = "no checks reported"
_PENDING_TIMEOUT_S = 3600.0


def wait_decision(returncode: int, output: str, elapsed_s: float, timeout_s: float) -> str:
    """`green`, `failed`, `retry` or `timeout`: a branch whose checks have not registered yet is retried until `timeout_s`."""
    if returncode == 0:
        return "green"
    if _NO_CHECKS in output.lower():
        return "retry" if elapsed_s < timeout_s else "timeout"
    return "failed"


def runs_verdict(list_runs, head_sha: str | None = None) -> run_status.Verdict | None:
    """The classified `gh run list` output, or None when the listing failed or was not JSON."""
    rc, output = list_runs()
    if rc != 0:
        return None
    try:
        return run_status.classify_runs(json.loads(output), head_sha=head_sha)
    except (json.JSONDecodeError, AttributeError, KeyError, TypeError):
        return None


def await_checks(poll, timeout_s: float = 180.0, sleep=time.sleep, now=time.monotonic,
                 list_runs=None, branch: str = "", head_sha: str | None = None) -> tuple[bool, str]:
    """`poll() -> (returncode, output)` until green or failed. No check yet means not yet: retry every 15s for `timeout_s`.
    `list_runs() -> (returncode, output)` is the branch's `gh run list` JSON: a startup_failure ends the wait at once,
    and the timeout message says why."""
    started, waiting = now(), False
    while True:
        rc, output = poll()
        decision = wait_decision(rc, output, now() - started, timeout_s)
        if decision == "retry":
            verdict = runs_verdict(list_runs, head_sha=head_sha) if list_runs else None
            if verdict is not None and verdict.kind == "startup_failure":
                return False, run_status.render_verdict(verdict, branch)
            if not waiting:
                print(f"no checks reported yet, waiting up to {timeout_s:.0f}s for the first one to appear")
            waiting = True
            sleep(15)
        elif decision == "timeout":
            message = f"no checks reported within {timeout_s:.0f}s"
            verdict = runs_verdict(list_runs, head_sha=head_sha) if list_runs else None
            if verdict is None:
                return False, message
            if verdict.kind == "unknown":
                message += ", though runs exist"
            return False, f"{message}: {run_status.render_verdict(verdict, branch)}"
        else:
            return decision == "green", "green" if decision == "green" else output.strip()


def read_required(base: str, directory: str, run) -> list[str] | None:
    """Required check context names for `base`: classic branch protection first, falling back to
    Repository Rulesets (`rules/branches/{base}`) when classic protection returns 404 or `[]`.
    Returns `[]` when unprotected or no checks are required, or `None` when a lookup is unreadable."""
    rc, out = run(release.required_checks_argv(base), directory)
    if rc != 0:
        if not release_required_checks.is_not_protected(rc, out):
            return None
        required: list[str] | None = []
    else:
        required = release_required_checks.required_names(out)
        if required is None or required:
            return required
    r_rc, r_out = run(release.required_ruleset_checks_argv(base), directory)
    if r_rc != 0:
        return [] if release_required_checks.is_not_protected(r_rc, r_out) else None
    return release_required_checks.ruleset_required_names(r_out)


def await_required(base: str, branch: str | None, directory: str, run, sleep, now,
                   timeout_s: float = 180.0) -> tuple[bool, str]:
    """Waits for every check `base`'s protection or rulesets require on `branch`'s pull request (None: the checkout's own).
    Pending waits without bound; a required check that never reports fails after `timeout_s`.
    An unprotected or unreadable protection answer means no required checks: the caller merges as before."""
    started, waiting = now(), False
    required = read_required(base, directory, run)
    if required == []:
        return True, "green"
    if required is None:
        print(f"required checks of {base} could not be read, merging on the passing checks alone")
        return True, "green"
    while True:
        _, reported = run(release.pr_checks_json_argv(branch or None), directory)
        verdict = release_required_checks.judge(required, reported)
        if verdict.kind == "green":
            return True, "green"
        if verdict.kind == "failed":
            return False, f"required checks failed: {', '.join(verdict.names)}"
        if verdict.kind == "missing":
            if now() - started >= timeout_s:
                return False, release_required_checks.render_missing(verdict.names, timeout_s)
            if not waiting:
                print(f"required check not reported yet, waiting up to {timeout_s:.0f}s: {', '.join(verdict.names)}")
            waiting = True
        sleep(15)


def declares_pr_trigger(directory: str, base: str | None = None) -> bool:
    """True when any `.github/workflows/*.y*ml` file under `directory` triggers on `pull_request` for `base`."""
    workflows_dir = Path(directory) / ".github" / "workflows"
    if not workflows_dir.is_dir():
        return False
    paths = sorted(workflows_dir.glob("*.yml")) + sorted(workflows_dir.glob("*.yaml"))
    return any(release.declares_pr_trigger(p.read_text(encoding="utf-8"), base) for p in paths)


def pr_run_list_argv(branch: str) -> list[str]:
    """`gh run list` scoped to `pull_request` events on `branch`, carrying `headSha` and `status`."""
    return ["gh", "run", "list", "--branch", branch, "--event", "pull_request",
            "--json", "status,conclusion,name,url,headSha"]


def pr_head_sha(directory: str, run, ref: str = "HEAD") -> str | None:
    """The commit SHA `ref` resolves to when `git rev-parse` returns a hex SHA, else None."""
    rc, out = run(["git", "-C", directory, "rev-parse", ref], None)
    sha = out.strip()
    if rc == 0 and len(sha) >= 7 and all(c in "0123456789abcdefABCDEF" for c in sha):
        return sha
    return None


def await_pr_checks(directory: str, pr_branch: str | None, branch: str, base: str | None,
                    head_sha: str | None, run, sleep, now, timeout_s: float = 180.0) -> tuple[bool, str]:
    """Await `gh pr checks --watch` and verify `pull_request` workflow runs on `head_sha` have registered and finished."""
    list_runs = (lambda: run(pr_run_list_argv(branch), directory)) if branch else None
    has_pr_workflow = bool(branch) and declares_pr_trigger(directory, base)
    pending_since: float | None = None

    def poll() -> tuple[int, str]:
        nonlocal pending_since
        while True:
            rc, output = run(release.pr_checks_argv(pr_branch), directory)
            if rc != 0 or not has_pr_workflow or list_runs is None:
                return rc, output
            list_rc, list_out = list_runs()
            if list_rc != 0 or not list_out.strip():
                return rc, output
            try:
                runs = json.loads(list_out)
            except ValueError:
                return rc, output
            if not isinstance(runs, list):
                return rc, output
            state, detail = run_status.pr_runs_state(runs, branch, head_sha)
            if state == "missing":
                return 1, _NO_CHECKS
            if state == "pending":
                if pending_since is None:
                    pending_since = now()
                elif now() - pending_since >= _PENDING_TIMEOUT_S:
                    return 1, f"pull_request workflow did not complete within {int(_PENDING_TIMEOUT_S)}s"
                sleep(15)
                continue
            if state in ("startup_failure", "failed"):
                return 1, detail
            return rc, output

    return await_checks(poll, timeout_s=timeout_s, sleep=sleep, now=now,
                        list_runs=list_runs, branch=branch, head_sha=head_sha)
