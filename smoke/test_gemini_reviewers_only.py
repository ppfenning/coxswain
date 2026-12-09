"""The shipped mixed profile, `providers/claude-code-gemini-review.yaml`: every review role on agy (the manifest's
`gemini`), the builder on the default runner, and a host override that moves one role on that host only.

`cox route launch epic` runs for real. The default runner is the harness's scripted stand-in for Claude Code, whose
answers hold every role; a review that reaches it instead of agy would be answered there, so the fake `agy` log is
the proof of where each call went. `agy` on PATH is the same stand-in for the external CLI as in
`test_antigravity_review_role.py`. The profile's `role_providers` is read from the shipped file, not retyped.
"""

from __future__ import annotations

import json
import shutil
import socket

import pytest
import yaml

from smoke import plan
from smoke.conftest import ROOT
from smoke.test_antigravity_review_role import FAKE_AGY, INITIATIVE, NOTE, REVIEW, TASK, _calls

pytest.importorskip("psycopg")

PROVIDERS = ROOT / "src" / "cartridges" / "providers"
REVIEW_ROLES = {"review_phase", "review_charter", "review_adversary", "validate_phase", "validate_chunk"}


def _argvs(fake) -> list[list[str]]:
    log = fake / "agy.calls.jsonl"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def _mixed(launchable, tmp_path, extra: str = ""):
    """Put the fake agy on PATH and the shipped mixed profile's routes in the sandbox profile. Returns the fake's folder."""
    sandbox = launchable.sandbox
    fake = tmp_path / "agy-bin"
    fake.mkdir()
    (fake / "agy").write_text(FAKE_AGY.format(python=sandbox.install.python), encoding="utf-8")
    (fake / "agy").chmod(0o755)
    # One answer for every call: a review verdict that is also a satisfied validate_chunk, as the mixed profile sends both here.
    answer = {**REVIEW, "satisfied": True, "gaps": [], "reasoning": "the description is satisfied"}
    (fake / "agy.answer.json").write_text(json.dumps(answer), encoding="utf-8")
    sandbox.env["PATH"] = f"{fake}:{sandbox.env['PATH']}"
    config = sandbox.home / ".config" / "agent-tools"
    shutil.copy2(PROVIDERS / "antigravity.yaml", config / "antigravity.yaml")
    routes = yaml.safe_load((PROVIDERS / "claude-code-gemini-review.yaml").read_text(encoding="utf-8"))["role_providers"]
    assert set(routes) == REVIEW_ROLES, routes
    provider = config / "provider.yaml"
    provider.write_text(provider.read_text(encoding="utf-8") + yaml.safe_dump({"role_providers": routes}) + extra,
                        encoding="utf-8")
    return fake, config


def _launch(launchable, run: str) -> str:
    answers = plan.scripted_epic_responses(plan.new_file_patch(NOTE, "ok"), [NOTE])
    del answers["review_charter"]  # the default runner cannot answer a review, so one that stays on it fails the run
    launchable.scripted(answers)
    launchable.sandbox.file_initiative(INITIATIVE, TASK, "Ship the note.", "Add the note", f"Add {NOTE} holding ok.")
    _, log = launchable.sandbox.launch_epic(INITIATIVE, run)
    assert "quarantined task" not in log and f"graph started: {run}" in log, log[-3000:]
    return log


def test_the_shipped_mixed_profile_puts_review_on_agy_and_the_build_on_the_default_runner(launchable, repo, tmp_path):
    fake, _ = _mixed(launchable, tmp_path)
    _launch(launchable, "ship-1")

    sandbox = launchable.sandbox
    assert sandbox.git(repo.path, "show", f"epic/{INITIATIVE}/p1:{NOTE}") == "ok"  # the default runner built it
    argvs = _argvs(fake)
    assert argvs and all(a[a.index("--mode") + 1] == "plan" for a in argvs), argvs  # agy ran read-only
    calls = _calls(sandbox, "ship-1")  # the ledger: every row is a review role, on antigravity
    assert "review_charter" in {role for role, _, _ in calls}, calls
    assert {role for role, _, _ in calls} <= REVIEW_ROLES and {p for _, p, _ in calls} == {"antigravity"}, calls
    assert len(calls) == len(argvs), (calls, argvs)  # the build and decompose calls never reached agy


def test_a_host_override_moves_one_role_on_that_host_only(launchable, repo, tmp_path):
    """This machine's entry sends review_charter to a scripted profile; host-b's entry names a file that does not
    exist, so reading another host's entry here would stop the run at build time."""
    standin = tmp_path / "standin.json"
    standin.write_text(json.dumps({"review_charter": REVIEW}), encoding="utf-8")
    config = launchable.sandbox.home / ".config" / "agent-tools"
    (config / "standin.yaml").write_text(f"runner: scripted\nscripted: {standin}\ntiers: {{}}\n", encoding="utf-8")
    hosts = {"host_providers": {socket.gethostname(): {"review_charter": "standin.yaml"},
                                "host-b": {"review_charter": "absent.yaml"}}}
    fake, _ = _mixed(launchable, tmp_path, yaml.safe_dump(hosts))
    _launch(launchable, "ship-1")

    assert _argvs(fake), "validate_chunk and validate_phase still run on agy"
    assert {role for role, _, _ in _calls(launchable.sandbox, "ship-1")} <= REVIEW_ROLES - {"review_charter"}

