"""2026-12-02: builders kept adding a patched seam to a unit test, and every review round was spent refusing it.

The harness's `lifecycle` entry point, started as `cox` starts it, with the offline scripted runner: a build whose patch
adds a patched seam to a test file is refused by the H10 gate before any reviewer runs, and the refusal is recorded.
"""

from __future__ import annotations

import json

import pytest

from smoke import plan

TEST_FILE = "tests/test_seam.py"
REFUSAL = "The H10 check (docs/hardening.md) refused a patched seam added to a test"


@pytest.mark.parametrize(
    "number, seam",
    [(1, '    monkeypatch.setattr(mod, "x", 1)'), (2, '    with mock.patch("mod.x", 1):')],
    ids=["monkeypatch", "mock-patch"],
)
def test_a_build_that_adds_a_patched_seam_to_a_test_is_refused_before_review(launchable, repo, number, seam):
    sandbox = launchable.sandbox
    run_id = f"h10-{number}"
    result = sandbox.home / f"{run_id}.result.json"
    patch = plan.new_file_patch(TEST_FILE, seam)
    responses = plan.scripted_epic_responses(patch, [TEST_FILE])
    argv = [str(sandbox.install.python), str(sandbox.install.root / "shell.py"), "lifecycle",
            *launchable.harness_flags(), "--run-id", run_id, "--ticket", "Add a test",
            "--repo", str(repo.path), "--scripted", str(launchable.scripted(responses)), "--result-out", str(result)]
    done = launchable.run(argv, cwd=sandbox.workspace, repo=repo.path, run_id=run_id)
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]

    record = json.loads(result.read_text(encoding="utf-8"))
    rounds = record["fix_loop"]["rounds"]
    assert rounds[0]["source"] == "clean check" and rounds[0]["verdict"] == "revise", rounds
    assert REFUSAL in json.dumps(record)
