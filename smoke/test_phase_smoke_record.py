"""The phase smoke's `smoke` step row names what the level check found: the failing ids and the tail of the output, and
the tests that failed once and passed on the serial re-run (`flakes`). The phase lane is `test_phase_lane.py`'s: its
fixture and helpers are imported, and the level check is a pytest file kept in a temp dir, run from there, so its test
ids are the same on the first run and on the re-run.
"""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

from smoke.test_phase_lane import (  # noqa: F401  (lane_machine is a fixture)
    INITIATIVE,
    PHASE,
    Worker,
    _answers,
    _owner,
    _reviews,
    _row,
    lane_machine,
)

FLAKY_TEST = (
    "from pathlib import Path\n\n\n"
    "def test_flaky():\n"
    "    marker = Path(__file__).with_name('ran-once')\n"
    "    first = not marker.exists()\n"
    "    marker.touch()\n"
    "    assert not first, 'fails on the first run only'\n"
)
ALWAYS_FAILS = "def test_always_fails():\n    assert False, 'never passes'\n"


def _phase_level(sandbox, repo, suite: Path, source: str) -> None:
    """Commit a `.agent-checks` whose phase level runs pytest over `source`, written to `suite`, from `suite`."""
    suite.mkdir()
    (suite / "test_record.py").write_text(source, encoding="utf-8")
    cmd = f"cd {shlex.quote(str(suite))} && {shlex.quote(sys.executable)} -m pytest -q -rfEs test_record.py"
    (repo.path / ".agent-checks").write_text(f"# level: phase\n{cmd}\n", encoding="utf-8")
    sandbox.git(repo.path, "add", ".agent-checks")
    sandbox.git(repo.path, "commit", "--quiet", "-m", "the phase level")


def _smoke_result(sandbox, run_id: str) -> dict:
    rows = _owner(sandbox, "SELECT result_json FROM step_results WHERE run_id = %s AND kind = 'smoke'",
                  args=(run_id,))[0]
    assert len(rows) == 1, rows
    value = rows[0][0]
    return value if isinstance(value, dict) else json.loads(value)


def test_a_test_that_fails_once_and_passes_on_the_serial_rerun_is_named_under_flakes(lane_machine, tmp_path):  # noqa: F811
    sandbox, repo, name, env, _init_sha, launchable = lane_machine
    _phase_level(sandbox, repo, tmp_path / "suite", FLAKY_TEST)
    launchable.scripted(_answers({"t1": 1, "t2": 1, "t3": 1}))
    Worker(sandbox, env, "once", "--name", name).finished()

    row = _row(sandbox)
    result = _smoke_result(sandbox, row["run_id"])
    assert result["flakes"] == ["test_record.py::test_flaky"], result
    assert result["failed"] == [] and result["reason"] == "", result
    assert isinstance(result["duration_s"], int | float) and result["slow"] is False, result  # timed, no usual yet
    (check,) = result["checks"]
    assert check["passed"] is True and check["flaky"] == ["test_record.py::test_flaky"], check
    assert "test_record.py::test_flaky passed on serial rerun" in check["note"], check
    # The phase got through the smoke: it was reviewed and approved.
    assert (row["state"], row["outcome"]) == ("finished", "approved"), row
    assert _reviews(sandbox, row["run_id"]), "the phase was never reviewed"
    log = (sandbox.workspace / "runs" / f"{row['run_id']}.log").read_text(encoding="utf-8")
    assert "passed, flaky: test_record.py::test_flaky" in log, log


def test_a_test_that_always_fails_is_named_under_failed_with_its_failed_line_in_the_tail(lane_machine, tmp_path):  # noqa: F811
    sandbox, repo, name, env, _init_sha, launchable = lane_machine
    _phase_level(sandbox, repo, tmp_path / "suite", ALWAYS_FAILS)
    launchable.scripted(_answers({"t1": 1, "t2": 1, "t3": 1}))
    worker = Worker(sandbox, env, "once", "--name", name)
    worker.proc.wait(timeout=300)  # how the phase ends is not this test's: only the row

    result = _smoke_result(sandbox, _row(sandbox)["run_id"])
    assert result["failed"] == ["test_record.py::test_always_fails"], result
    assert result["flakes"] == [], result
    (check,) = result["checks"]
    assert check["passed"] is False and check["failed"] == ["test_record.py::test_always_fails"], check
    assert "FAILED test_record.py::test_always_fails" in check["output_tail"], check
