"""review-diff: a standalone review entry for an arbitrary diff, repo and ref."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from graphs.delivery import review_entry
from harness import check_reuse
from harness.cli import _build_parser
from harness.registry import discover
from runner import ScriptedRunner

CHARTER_APPROVE = {"verdict": "approve", "findings": [], "rationale": "matches the charter"}


def _seed_repo(path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=path, check=True)
    (path / "seed.txt").write_text("seed\n")
    subprocess.run(["git", "add", "seed.txt"], cwd=path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "seed"], cwd=path, check=True)


def _diff_adding(path: Path, name: str, text: str) -> str:
    """A real unified diff for adding `name`, produced by git itself, same recipe as test_worktree.py."""
    (path / name).write_text(text)
    diff = subprocess.run(
        ["git", "diff", "--no-index", "--", "/dev/null", name], cwd=path, capture_output=True, text=True
    ).stdout
    (path / name).unlink()
    return diff


def test_run_returns_a_verdict_and_postable_findings_from_a_stub_runner(cartridge) -> None:
    charter = {
        "verdict": "revise",
        "findings": [{"charter_principle": "A3", "detail": "mutates the argument", "file": "src/a.py:42"}],
        "rationale": "revise: src/a.py mutates its argument",
    }
    adversary = {"verdict": "revise", "objections": [{"claim": "x", "why_wrong": "y"}], "strongest_objection": "y"}
    scripted = ScriptedRunner({"review_charter": charter, "review_adversary": adversary})
    args = {"run_id": "r1", "date": "2026-09-06", "cartridge": cartridge, "diff": "diff-text", "repo": "/tmp/repo", "ref": "main"}

    result = review_entry.run(args, scripted)

    assert result["verdict"] == "revise"
    assert result["findings"] == [{"file": "src/a.py", "line": 42, "detail": "mutates the argument", "charter_principle": "A3"}]
    assert result["checks"] == []
    assert {c["role"] for c in scripted.calls} == {"review_charter", "review_adversary"}


def test_disagreement_calls_arbitration(cartridge) -> None:
    scripted = ScriptedRunner(
        {
            "review_charter": CHARTER_APPROVE,
            "review_adversary": {"verdict": "revise", "objections": [{"claim": "x", "why_wrong": "y"}], "strongest_objection": "y"},
            "arbitrate": {"verdict": "revise", "sided_with": "adversary", "reasoning": "the objection holds"},
        }
    )
    args = {"run_id": "r1", "date": "2026-09-06", "cartridge": cartridge, "diff": "diff-text", "repo": "/tmp/repo", "ref": "main"}

    result = review_entry.run(args, scripted)

    assert result["verdict"] == "revise"
    assert result["rationale"] == "the objection holds"
    assert "arbitrate" in {c["role"] for c in scripted.calls}


def test_an_abstained_charter_never_forwards_its_placeholder_as_a_verdict(cartridge) -> None:
    placeholder = {"verdict": "revise", "findings": [], "rationale": ""}
    scripted = ScriptedRunner({"review_charter": [placeholder, placeholder], "review_adversary": CHARTER_APPROVE})
    args = {"run_id": "r1", "date": "2026-09-06", "cartridge": cartridge, "diff": "diff-text", "repo": "/tmp/repo", "ref": "main"}

    result = review_entry.run(args, scripted)

    assert result["verdict"] == "revise"
    assert result["rationale"] == "review_charter did not produce a judgment after a second attempt"
    assert result["findings"] == []
    assert "arbitrate" not in {c["role"] for c in scripted.calls}


def test_an_abstained_adversary_never_forwards_its_placeholder_as_a_verdict(cartridge) -> None:
    placeholder = {"verdict": "revise", "objections": [], "strongest_objection": ""}
    scripted = ScriptedRunner({"review_charter": CHARTER_APPROVE, "review_adversary": [placeholder, placeholder]})
    args = {"run_id": "r1", "date": "2026-09-06", "cartridge": cartridge, "diff": "diff-text", "repo": "/tmp/repo", "ref": "main"}

    result = review_entry.run(args, scripted)

    assert result["verdict"] == "revise"
    assert result["rationale"] == "matches the charter"
    assert "arbitrate" not in {c["role"] for c in scripted.calls}


def test_verify_evidence_applies_the_diff_and_runs_the_repos_own_checks_in_a_fresh_worktree(tmp_path: Path) -> None:
    _seed_repo(tmp_path)
    diff = _diff_adding(tmp_path, "new.txt", "hello\n")

    passed, evidence = review_entry._verify_evidence(
        str(tmp_path), "HEAD", diff, [{"name": "exists", "cmd": "test -f new.txt"}]
    )

    assert passed, evidence
    assert evidence == [{"check": "checks:exists", "output": "pass — (exit 0)"}]


def _ledger_row(cmd: str, *, outcome: str) -> dict:
    return {
        "tree": "T",
        "name": "exists",
        "cmd": cmd,
        "passed": outcome == "passed",
        "outcome": outcome,
        "exit_code": 0 if outcome == "passed" else 1,
        "counts": {},
        "cpu_seconds": 1.0,
    }


def _review_with_ledger(tmp_path: Path, monkeypatch, cmd: str, rows: list[dict]) -> tuple[bool, list[dict[str, str]]]:
    _seed_repo(tmp_path)
    diff = _diff_adding(tmp_path, "new.txt", "hello\n")
    monkeypatch.setattr(check_reuse, "tree_of", lambda worktree: "T")
    (tmp_path / ".git" / check_reuse.LEDGER_NAME).write_text("".join(json.dumps(r) + "\n" for r in rows))
    return review_entry._verify_evidence(str(tmp_path), "HEAD", diff, [{"name": "exists", "cmd": cmd}])


def test_verify_evidence_serves_a_passed_ledger_row_without_running_the_check(tmp_path: Path, monkeypatch) -> None:
    cmd = "test -f missing.txt"
    passed, evidence = _review_with_ledger(tmp_path, monkeypatch, cmd, [_ledger_row(cmd, outcome="passed")])

    assert passed, evidence
    assert evidence == [{"check": "checks:exists", "output": f"pass — (exit 0)\n{check_reuse.REUSED_EXCERPT}"}]


def test_verify_evidence_runs_the_check_when_the_ledger_has_no_row(tmp_path: Path, monkeypatch) -> None:
    passed, evidence = _review_with_ledger(tmp_path, monkeypatch, "test -f new.txt", [])

    assert passed, evidence
    assert evidence == [{"check": "checks:exists", "output": "pass — (exit 0)"}]


def test_verify_evidence_runs_the_check_when_the_ledger_row_failed(tmp_path: Path, monkeypatch) -> None:
    cmd = "test -f new.txt"
    passed, evidence = _review_with_ledger(tmp_path, monkeypatch, cmd, [_ledger_row(cmd, outcome="failed")])

    assert passed, evidence
    assert "reused" not in evidence[0]["output"]


def test_verify_evidence_still_fails_a_failing_check_with_no_ledger_row(tmp_path: Path, monkeypatch) -> None:
    passed, evidence = _review_with_ledger(tmp_path, monkeypatch, "test -f missing.txt", [])

    assert not passed
    assert evidence[0]["output"].startswith("FAIL")


def test_shell_registers_review_diff_with_no_flag_collision() -> None:
    specs = discover()
    assert "review-diff" in specs
    parser = _build_parser(specs)
    assert parser.prog == "shell.py"


def test_verify_evidence_cleans_up_worktree_and_branch_on_success_and_apply_failure(tmp_path: Path) -> None:
    """BUG-085: `_verify_evidence` leaves no orphaned `review-diff-*` branch or worktree registration."""
    _seed_repo(tmp_path)
    good_diff = _diff_adding(tmp_path, "new.txt", "hello\n")

    passed, _ = review_entry._verify_evidence(
        str(tmp_path), "HEAD", good_diff, [{"name": "exists", "cmd": "test -f new.txt"}]
    )
    assert passed

    bad_diff = "--- a/seed.txt\n+++ b/seed.txt\n@@ -1 +1 @@\n-nonexistent\n+replacement\n"
    bad_passed, bad_evidence = review_entry._verify_evidence(
        str(tmp_path), "HEAD", bad_diff, [{"name": "exists", "cmd": "test -f new.txt"}]
    )
    assert not bad_passed
    assert bad_evidence[0]["check"] == "checks:apply"

    branches = subprocess.run(
        ["git", "-C", str(tmp_path), "branch", "--list", "review-diff-*"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert branches == ""

    worktrees = subprocess.run(
        ["git", "-C", str(tmp_path), "worktree", "list", "--porcelain"],
        capture_output=True, text=True, check=True,
    ).stdout
    assert "review-diff-" not in worktrees
    assert "prunable" not in worktrees


def test_verify_evidence_links_repo_venv_so_checks_can_use_repo_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """BUG-085: `_verify_evidence` calls `link_venv` before running checks in the fresh worktree."""
    # A lane runs this suite with PYTEST_XDIST_AUTO_NUM_WORKERS set, and the check's evidence then gains a workers line.
    monkeypatch.delenv("PYTEST_XDIST_AUTO_NUM_WORKERS", raising=False)
    _seed_repo(tmp_path)
    venv_bin = tmp_path / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    tool = venv_bin / "repo-check-tool"
    tool.write_text("#!/bin/sh\necho venv-ok\n", encoding="utf-8")
    tool.chmod(0o755)
    diff = _diff_adding(tmp_path, "new.txt", "hello\n")

    passed, evidence = review_entry._verify_evidence(
        str(tmp_path), "HEAD", diff, [{"name": "venv-tool", "cmd": "test -L .venv && repo-check-tool"}]
    )
    assert passed, evidence
    [row] = evidence
    assert row["check"] == "checks:venv-tool"
    # The lane sets a worker count, which `checks_evidence` echoes as a trailing `workers: N` line.
    assert row["output"].split("\nworkers: ")[0] == "pass — (exit 0)"
