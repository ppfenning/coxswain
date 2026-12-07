"""An operator retires a launched initiative that a quarantined task blocks: the real installed `cox route retire`.

The initiative `ship` has two phases, p1 (task a) and p2 (task b). It is adopted (its landing record made, its branch
pushed) and the chair queues its phases. Then task a is quarantined, so the lander reads the initiative as blocked,
and a land item waits for it. `route remove` refuses such an initiative (a task past ready), which is the stuck case
of 2026-12-02. `cox route retire` must finish its open phase rows as retired, drop the queued land, mark the record
retired with the reason and who, keep the init branch, leave the chair nothing to queue again, and have
`cox lander status` list it under retired and not as blocked. A second retire refuses with nothing written.
Real Postgres, the real `cox chair`, `cox lander` and `cox route`; no worker and no model call.
"""

from __future__ import annotations

import json

import pytest

from smoke import plan
from smoke.conftest import TEAM
from smoke.test_initiative_review import INIT, INITIATIVE, _lander, _origin_tip, _tick, _work
from smoke.test_lander_lanes import _gate, _record, _status
from smoke.test_phase_lane import _owner

pytest.importorskip("psycopg")

REASON = "superseded by a rewrite"
LAND = f"initiative_land:{INITIATIVE}"


def _rows(sandbox) -> dict[str, tuple]:
    found = _owner(sandbox, "SELECT phase, state, outcome, reason FROM phase_queue WHERE initiative = %s ORDER BY phase",
                   args=(INITIATIVE,))[0]
    return {r[0]: tuple(r[1:]) for r in found}


def _land(sandbox) -> list:
    return _owner(sandbox, "SELECT state, reason FROM land_queue WHERE id = %s", args=(LAND,))[0]


def _merges(sandbox) -> list:
    return _owner(sandbox, "SELECT state, reason FROM land_queue WHERE kind = 'phase_merge' AND initiative = %s",
                  args=(INITIATIVE,))[0]


def _enqueue(sandbox, kind: str, phase: str = "") -> None:
    """Queue one land-queue item through the lander's own store connection, as the chair or a lane would."""
    sandbox.python_json(
        "import json; from pathlib import Path; from agent_tools import lander_ports; from harness import landing_store as ls; "
        f"conn = lander_ports.connect(Path({str(sandbox.workspace / 'runs')!r})); "
        f"print(json.dumps(ls.enqueue(conn, {kind!r}, {INITIATIVE!r}, repo='', now=lander_ports.now_stamp(), phase={phase!r})))")


def _task_ids(sandbox) -> list:
    return _owner(sandbox, "SELECT task_id FROM work_items WHERE initiative = %s AND kind = 'task' ORDER BY task_id",
                  args=(INITIATIVE,))[0]


def _rejected_by_review(sandbox) -> None:
    """The initiative review row finished `quarantined`, with its round: what the chair would send to triage if the
    record were live."""
    _owner(sandbox, "INSERT INTO phase_queue (initiative, phase, kind, repo, base_ref, branch, requires_json, state, outcome, "
                    "reason, band, seq, budget_usd, queued_at, ready_at, claimed_by, claim_epoch, run_id, claimed_at, "
                    "heartbeat_at, lease_until, attempts, updated_at, updated_by) VALUES (%s, 'initiative', "
                    "'initiative_review', 'repo', %s, '', '[]', 'finished', 'quarantined', '', 1, 2, 0, '', '', '', 1, "
                    "'run-1', '', '', '', 1, '', 'smoke')", args=(INITIATIVE, INIT))
    _owner(sandbox, "INSERT INTO review_rounds (initiative, phase, round, head_sha, verdict, reason, revision_json, "
                    "evidence_step, run_id, worker, claim_epoch, cost_usd, decided_at) VALUES (%s, '', 1, 'abc', "
                    "'quarantine', 'the writer is not in this repository', '{}', 'initiative/smoke/1', 'run-1', "
                    "'smoke-w1', 1, 0.1, '')", args=(INITIATIVE,))


def _launched(launchable, clone) -> None:
    """`ship` on the phase model, adopted with its branch on origin, its phases queued, task a quarantined (which the
    lander's pass stores as p1 blocked) and its land queued."""
    sandbox = launchable.sandbox
    path = launchable.cartridges / TEAM / "cartridge.yaml"
    cartridge = json.loads(path.read_text(encoding="utf-8"))
    cartridge["policy"] = {"dispatch": {"lane_model": "phase", "lane_prereqs": False}}
    cartridge["landing_areas"]["checks"] = [{"name": "lane-probe", "cmd": f"command -v {plan.LANE_PROBE}"}]
    path.write_text(json.dumps(cartridge, indent=2) + "\n", encoding="utf-8")
    _gate(sandbox, "ticket")
    _work(sandbox, clone)
    adopted = sandbox.cox("lander", "adopt", "--apply", INITIATIVE)
    assert adopted.returncode == 0 and f"{INITIATIVE}: record made" in adopted.stdout, adopted.stdout + adopted.stderr
    if not _origin_tip(sandbox, clone, INIT):
        sandbox.git(clone, "push", "--quiet", "origin", f"{INIT}:refs/heads/{INIT}")
    _tick(sandbox)
    assert _rows(sandbox).get("p1", ("",))[0] == "ready", _rows(sandbox)
    quarantined = sandbox.harness("harness.store_cli", "--store-url", sandbox.store_url, "set-state", INITIATIVE, "a",
                                  "quarantined", "--by", "smoke")
    assert quarantined.returncode == 0, quarantined.stdout + quarantined.stderr
    _lander(sandbox)  # the lander's pass reads the quarantine and stores p1 blocked
    _enqueue(sandbox, "initiative_land")
    _enqueue(sandbox, "phase_merge", "p1")  # a built phase whose merge is queued when a later task is quarantined


def test_an_operator_retires_a_blocked_initiative_and_the_lander_lists_it_apart(launchable, repo):
    sandbox = launchable.sandbox
    _launched(launchable, repo.path)
    blocked = _status(sandbox)
    assert [(i["initiative"], i["state"]) for i in blocked["initiatives"]] == [(INITIATIVE, "blocked")], blocked
    assert _land(sandbox) == [["queued", ""]] and _merges(sandbox) == [["queued", ""]]
    removed = sandbox.cox("route", "remove", INITIATIVE, "--reason", REASON)
    assert removed.returncode == 2 and "past ready" in removed.stdout, removed.stdout + removed.stderr

    dry = sandbox.cox("route", "retire", INITIATIVE, "--reason", REASON, "--by", "operator", "--dry-run")
    assert dry.returncode == 0 and "retire: would drop land item" in dry.stdout, dry.stdout + dry.stderr
    assert "retire: would drop phase merge item" in dry.stdout, dry.stdout
    assert _land(sandbox) == [["queued", ""]] and _merges(sandbox) == [["queued", ""]]
    assert _record(sandbox, INITIATIVE)["state"] != "retired"

    done = sandbox.cox("route", "retire", INITIATIVE, "--reason", REASON, "--by", "operator")

    assert done.returncode == 0, done.stdout + done.stderr
    assert f"retire: {INITIATIVE} retired" in done.stdout, done.stdout
    rows = _rows(sandbox)
    assert rows and not any(state in ("waiting", "ready", "claimed") for state, *_ in rows.values()), rows
    assert all(outcome == "retired" for state, outcome, _ in rows.values() if state == "finished"), rows
    assert _land(sandbox) == [["done", f"retired by operator: {REASON}"]]
    assert _merges(sandbox) == [["done", f"retired by operator: {REASON}"]]
    record = _record(sandbox, INITIATIVE)
    assert record["state"] == "retired", record
    assert (record["retired"]["reason"], record["retired"]["by"]) == (REASON, "operator"), record
    assert _origin_tip(sandbox, repo.path, INIT), "the init branch is kept"
    assert sandbox.git(repo.path, "rev-parse", "--verify", INIT), "the local init branch is kept"

    _tick(sandbox)  # the chair queues nothing of a retired initiative again
    assert not any(state in ("waiting", "ready", "claimed") for state, *_ in _rows(sandbox).values()), _rows(sandbox)

    _rejected_by_review(sandbox)  # a finished, quarantined initiative review row, as the initiative the goal names has
    before = (_rows(sandbox), _task_ids(sandbox))
    _tick(sandbox)
    assert (_rows(sandbox), _task_ids(sandbox)) == before, "a retired initiative's review row triggers no fix task"

    # A phase merge queued after the retire is never worked: the init branch and the record stay as they are.
    tip, rows = _origin_tip(sandbox, repo.path, INIT), _rows(sandbox)
    _enqueue(sandbox, "phase_merge", "p1")
    assert _merges(sandbox) == [["queued", ""]]
    _lander(sandbox)
    assert _merges(sandbox) == [["queued", ""]], "the lander did not claim a retired initiative's phase merge"
    assert _origin_tip(sandbox, repo.path, INIT) == tip, "the init branch did not move"
    assert (_record(sandbox, INITIATIVE), _rows(sandbox)) == (record, rows), "the lander wrote nothing of the retired initiative"

    status = _status(sandbox)
    assert status["initiatives"] == [], status
    assert [(r["initiative"], r["reason"], r["by"]) for r in status["retired"]] == [(INITIATIVE, REASON, "operator")]
    shown = sandbox.cox("lander", "status")
    assert shown.returncode == 0, shown.stdout + shown.stderr
    assert "retired:" in shown.stdout and f"{INITIATIVE} on {INIT} -> main: {REASON}" in shown.stdout, shown.stdout
    assert "no initiative is in flight" in shown.stdout and "blocked" not in shown.stdout, shown.stdout

    again = sandbox.cox("route", "retire", INITIATIVE, "--reason", REASON)
    assert again.returncode == 2 and f"{INITIATIVE} is retired, which cannot be retired" in again.stdout, again.stdout
    assert _record(sandbox, INITIATIVE) == record, "a refused retire writes nothing"
