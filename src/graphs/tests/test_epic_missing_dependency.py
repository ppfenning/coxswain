"""A task naming a dependency an earlier phase supposedly left, absent from the phase base, never reaches a build."""

# ruff: noqa: F811  (cart and repo are imported fixtures that each test takes by name)

from __future__ import annotations

from datetime import UTC, datetime

import harness.store_read as read
from harness.store_migrate import open_store
from harness.store_write import Store, task_cause
from tests.test_epic_driver import (  # noqa: F401 -- cart and repo are fixtures
    Runner,
    cart,
    drive,
    git,
    initiative,
    repo,
)

TASK = "t1-probe"
# The fixture's only phase is p1, whose own tag is not earlier wording, so the earlier phase here is p0.
BODY = 'p0 added a "removed" state and a finish-as-removed function to `lib.py`. Call it from the probe.'


class CountingRunner(Runner):
    """A Runner that counts its build calls."""

    def __init__(self) -> None:
        super().__init__({})

    def builds(self) -> int:
        return len([c for c in self.calls if c["role"] == "build"])


def _commit_lib(repo, text: str) -> None:
    (repo / "src").mkdir()
    (repo / "src" / "lib.py").write_text(text, encoding="utf-8")
    git("add", "-A", cwd=repo)
    git("commit", "-qm", "lib", cwd=repo)


def _one_task() -> dict:
    work = initiative(two_phases=False)
    return {**work, "items": [{**work["items"][0], "body": BODY}]}


def test_a_missing_dependency_is_quarantined_before_any_build(repo, cart, tmp_path) -> None:
    _commit_lib(repo, "def other():\n    return 1\n")
    store = Store(open_store("sqlite:///:memory:", datetime.now(UTC).isoformat()))
    runner = CountingRunner()
    result, _ = drive(repo, cart, tmp_path, runner=runner, work=_one_task(), store=store)

    entry = next(q for q in result["quarantined"] if q["id"] == TASK)
    assert entry["kind"] == "no_work"
    assert entry["reason"].startswith("missing dependency:")
    assert "`removed`" in entry["reason"]
    assert "`finish_as_removed` or `finish_removed`" in entry["reason"]
    assert "`lib.py`" in entry["reason"]
    assert task_cause(read.task_record(store.conn, "epic-1", "p1-foundations", TASK))[0] == "ticket"
    assert store.conn.query_all(f"SELECT 1 FROM attempts WHERE task_id = '{TASK}'", ()) == []
    assert runner.builds() == 0


def test_a_present_dependency_builds_normally(repo, cart, tmp_path) -> None:
    _commit_lib(repo, 'STATES = ("removed",)\n\n\ndef finish_removed():\n    return []\n')
    result, runner = drive(repo, cart, tmp_path, work=_one_task())

    assert not any(q["id"] == TASK for q in result["quarantined"])
    assert any(c["role"] == "build" and TASK in c["prompt"] for c in runner.calls)
