"""2026-12-02: builders kept adding a patched seam to a unit test, and every review round was spent refusing it.

The harness's `lifecycle` entry point, started as `cox` starts it, with the offline scripted runner: a build whose patch
adds a patched seam to a test file is refused by the H10 gate before any reviewer runs, and the refusal is recorded.
"""

from __future__ import annotations

import json

from smoke import plan

TEST_FILE = "tests/test_seam.py"
SEAM = '    monkeypatch.setattr(mod, "x", 1)'
REFUSAL = "The H10 check (docs/hardening.md) refused a patched seam added to a test"


def test_a_build_that_adds_a_patched_seam_to_a_test_is_refused_before_review(launchable, repo):
    sandbox = launchable.sandbox
    result = sandbox.home / "h10-1.result.json"
    patch = plan.new_file_patch(TEST_FILE, SEAM)
    responses = plan.scripted_epic_responses(patch, [TEST_FILE])
    argv = [str(sandbox.install.python), str(sandbox.install.root / "shell.py"), "lifecycle",
            *launchable.harness_flags(), "--run-id", "h10-1", "--ticket", "Add a test",
            "--repo", str(repo.path), "--scripted", str(launchable.scripted(responses)), "--result-out", str(result)]
    done = launchable.run(argv, cwd=sandbox.workspace, repo=repo.path, run_id="h10-1")
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]

    record = json.loads(result.read_text(encoding="utf-8"))
    rounds = record["fix_loop"]["rounds"]
    assert rounds[0]["source"] == "clean check" and rounds[0]["verdict"] == "revise", rounds
    assert REFUSAL in json.dumps(record)
