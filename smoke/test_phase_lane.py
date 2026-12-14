"""L1, the phase lane, end to end: a worker claims a phase and its lane builds the tasks in parallel, each rolled up onto
the phase branch on origin as one commit with its `Cox-*` trailers, pushed the moment it lands. Real Postgres, a local
bare origin, the real `cox worker` and `cox chair`; the scripted runner stands in for the model.

The phase has three tasks: t1 and t2 independent, t3 needing both. Each build adds `notes/<task>.txt` and a file under
`waits/` holding the seconds the task's cheap check sleeps, so the test decides how long each task takes: t1 is quick,
t2 slower, so t1's roll-up is seen before t3 can start. The one review role scripted is the phase's (`review_phase`,
approving): the lane reviews the phase once its smoke passed (L6), and a task-level review call would fail the run.
`init/ship` is pushed to origin first, as the lander would have it, and must not move.

The lane writes as the worker's scoped store role (`cox setup store worker-role`), named for this test since roles are
server-wide, and dropped at the end. The review loop's own cases (a revision, a quarantine, the budget, a reopened
phase) are `test_phase_review.py`'s.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from smoke import plan
from smoke.conftest import TEAM

psycopg = pytest.importorskip("psycopg")

INITIATIVE, PHASE, BRANCH, INIT = "ship", "p1", "epic/ship/p1", "init/ship"
LEASE_S = 60  # harness.phase_pick.LEASE_S
ROLE_ENV, PASSWORD_ENV = "COX_WORKER_STORE_ROLE", "COX_WORKER_STORE_PASSWORD"
# The task's cheap check: it marks the task running, then sleeps the seconds its `waits/<task>` file holds, or, when
# that file holds `await:<other>`, waits (at most 120 s, then fails) until the other task's check has marked it
# running. A barrier, not a clock: a task that awaits another rolls up only once both are running at the same time.
WAIT_CMD = (
    'for f in $(git diff --name-only "$COX_LANE_BASE" HEAD -- waits); do t=$(basename "$f"); v=$(cat "$f"); '
    'touch "{marks}/running-$t"; case "$v" in await:*) o=${{v#await:}}; i=0; '
    'while [ ! -e "{marks}/running-$o" ] && [ $i -lt 240 ]; do sleep 0.5; i=$((i+1)); done; '
    '[ -e "{marks}/running-$o" ] || exit 1;; *) sleep "$v";; esac; done'
)
THREADS = 6  # the test worker's hosts.threads: at least two task threads per lane at the default three lanes
APPROVE = {"verdict": "approve", "findings": [], "rationale": "the goal is met and nothing is spare"}


def _patch(task: str, wait_s: int | str) -> str:
    return plan.new_file_patch(f"notes/{task}.txt", task) + plan.new_file_patch(f"waits/{task}", str(wait_s))


def _answers(waits: dict[str, int | str], review: object = APPROVE) -> dict[str, object]:
    """Plan and build, each task its own build (`build@<task>`), and the phase's reviewer (`review`, for every round):
    no task-level reviewer is scripted."""
    out: dict[str, object] = {"plan": {"steps": ["write the file"], "files_expected": [], "out_of_scope": []},
                              **({"review_phase": review} if review is not None else {})}
    for task, wait_s in waits.items():
        files = [f"notes/{task}.txt", f"waits/{task}"]
        out[f"build@{task}"] = {"patch": _patch(task, wait_s), "summary": "built", "files_touched": files,
                                "commands_run": []}
    return out


def _owner(sandbox, *sql: str, args: tuple = ()) -> list:
    with psycopg.connect(sandbox.store_url, autocommit=True, connect_timeout=10) as conn:
        out = []
        for statement in sql:
            cur = conn.execute(statement, args or None)
            out.append([list(r) for r in cur.fetchall()] if cur.description else cur.rowcount)
        return out


def _steps(sandbox, run_id: str | None = None) -> list[dict]:
    where, args = ("WHERE run_id = %s", (run_id,)) if run_id else ("", ())
    rows = _owner(sandbox, "SELECT run_id, step, task_id, kind, ok, subject_sha, claim_epoch, started_at, finished_at "
                           f"FROM step_results {where} ORDER BY finished_at, step", args=args)[0]
    keys = ("run_id", "step", "task_id", "kind", "ok", "subject_sha", "claim_epoch", "started_at", "finished_at")
    return [dict(zip(keys, r, strict=True)) for r in rows]


def _row(sandbox) -> dict:
    keys = ("state", "outcome", "reason", "claimed_by", "claim_epoch", "run_id", "attempts", "lease_until")
    found = _owner(sandbox, f"SELECT {', '.join(keys)} FROM phase_queue WHERE initiative = %s AND phase = %s",
                   args=(INITIATIVE, PHASE))[0]
    return dict(zip(keys, found[0], strict=True)) if found else {}


def _store_now(sandbox) -> str:
    return _owner(sandbox, "SELECT to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"')")[0][0][0]


def _until(check, timeout: float, what: str):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = check()
        if found:
            return found
        time.sleep(0.5)
    raise AssertionError(f"timed out after {timeout}s waiting for {what}")


def _commits(sandbox, origin: Path) -> list[dict[str, str]]:
    """The phase branch's commits on origin since `init/ship`, oldest first, with their trailers."""
    keys_of = ("Cox-Initiative", "Cox-Phase", "Cox-Task", "Cox-Run", "Cox-Kind")
    fmt = "%H" + "".join(f"%x1f%(trailers:key={k},valueonly,separator=)" for k in keys_of) + "%x1f%P%x1e"
    text = sandbox.git(origin, "log", "--reverse", f"--format={fmt}", f"{INIT}..{BRANCH}")
    keys = ("sha", "initiative", "phase", "task", "run", "kind", "parents")
    return [dict(zip(keys, (v.strip() for v in r.strip().split("\x1f")), strict=True)) for r in text.split("\x1e") if r.strip()]


class Worker:
    """A `cox worker` process with a log file of its own, in the environment that carries its scoped store role."""

    def __init__(self, sandbox, env: dict[str, str], *args: str) -> None:
        self.log = sandbox.home / f"worker-{len(list(sandbox.home.glob('worker-*.log')))}.log"
        with open(self.log, "w", encoding="utf-8") as out:
            self.proc = subprocess.Popen([str(sandbox.install.cox), "worker", *args], env=env, cwd=sandbox.workspace,
                                         text=True, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)

    def said(self) -> str:
        return self.log.read_text(encoding="utf-8")

    def finished(self, timeout: float = 300) -> str:
        assert self.proc.wait(timeout=timeout) == 0, self.said()
        return self.said()

    def kill(self) -> None:
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait(timeout=30)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except OSError:
        return True


def _lane_pid(sandbox, run_id: str) -> int:
    return int((sandbox.workspace / "runs" / f"{run_id}.pid").read_text(encoding="utf-8").strip())


def _run_log(sandbox, run_id: str) -> str:
    path = sandbox.workspace / "runs" / f"{run_id}.log"
    return path.read_text(encoding="utf-8") if path.exists() else ""


@pytest.fixture
def lane_machine(launchable, repo) -> Iterator[tuple]:
    """The launchable sandbox as one phase-model machine: the phase cartridge, the three tasks filed and queued by one
    chair tick, `init/ship` on origin, and a scoped store role for this test's worker, dropped at the end. Yields
    (sandbox, repo, worker name, the worker's environment, the sha `init/ship` started at)."""
    sandbox = launchable.sandbox
    marks = sandbox.home / "marks"
    marks.mkdir()
    path = launchable.cartridges / TEAM / "cartridge.yaml"
    cartridge = json.loads(path.read_text(encoding="utf-8"))
    cartridge["policy"] = {"dispatch": {"lane_model": "phase", "lane_prereqs": False}}
    cartridge["landing_areas"]["checks"] = [{"name": "lane-probe", "cmd": f"command -v {plan.LANE_PROBE}"},
                                            {"name": "wait", "cmd": WAIT_CMD.format(marks=marks)}]
    path.write_text(json.dumps(cartridge, indent=2) + "\n", encoding="utf-8")
    sandbox.write(f"work/{INITIATIVE}/initiative.md",
                  plan.work_item_text({"id": INITIATIVE, "title": "Ship", "repo": "~/src/app"}, "Ship three notes."))
    for task, needs in (("t1", ""), ("t2", ""), ("t3", "[t1, t2]")):
        fields = {"id": task, "title": f"Add note {task}", "state": "ready", "phase": PHASE, "repo": "app",
                  **({"needs": needs} if needs else {})}
        sandbox.write(f"work/{INITIATIVE}/{PHASE}/{task}.md", plan.work_item_text(fields, f"Add notes/{task}.txt."))
    filled = sandbox.cox("route", "store-fill")
    assert filled.returncode == 0, filled.stdout + filled.stderr
    sandbox.git(repo.path, "push", "--quiet", "origin", f"main:refs/heads/{INIT}")
    init_sha = sandbox.git(repo.origin, "rev-parse", INIT)
    launchable.scripted(_answers({"t1": "await:t2", "t2": 8, "t3": 1}))
    tick = sandbox.cox("chair", "run", "--once", timeout=180)
    assert tick.returncode == 0 and "launch_epic" not in tick.stdout, tick.stdout + tick.stderr
    assert _row(sandbox)["state"] == "ready", tick.stdout

    name = f"smoke-{urlsplit(sandbox.store_url).path.rsplit('_', 1)[-1]}"
    login = "cox_w_" + name.replace("-", "_")
    # The operator's thread budget for this worker's machine, so the lane's share of it does not hang on the cores
    # of whatever runs the test (a 4-core runner at three lanes gets one thread, and builds the tasks one by one).
    _owner(sandbox, "INSERT INTO hosts (name, ssh, capacity, state, beat_at, versions_json, updated_at, updated_by, "
                    "threads) VALUES (%s, '', 1, 'up', '', '{}', '', 'smoke', %s)", args=(name, THREADS))
    try:
        made = sandbox.cox("setup", "store", "worker-role", name)
        assert made.returncode == 0, made.stdout + made.stderr
        lines = (sandbox.home / ".config" / "agent-tools" / "garage.env").read_text(encoding="utf-8").splitlines()
        values = dict(line.split("=", 1) for line in lines if "=" in line)
        env = {**sandbox.env, ROLE_ENV: values[ROLE_ENV], PASSWORD_ENV: values[PASSWORD_ENV]}
        yield sandbox, repo, name, env, init_sha, launchable
    finally:
        _owner(sandbox, f"DO $$BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{login}') "
                        f"THEN EXECUTE 'DROP OWNED BY {login}'; EXECUTE 'DROP ROLE {login}'; END IF; END$$")


def _reviews(sandbox, run_id: str) -> list[str]:
    """Every review step the run wrote (review, adversary, arbitration), by key: a phase's is `phase/review/<round>`,
    a task's would be `task/<task>/review`. The scripted runner records no model calls, so the steps are the record;
    and a task-level review call would fail the run, since no task reviewer is scripted."""
    rows = _owner(sandbox, "SELECT step FROM step_results WHERE run_id = %s AND kind IN ('review', 'adversary', "
                           "'arbitration') ORDER BY round, step", args=(run_id,))[0]
    return [r[0] for r in rows]


def _approve_tasks(sandbox) -> list[list]:
    """One chair tick: it approves each task of the approved phase at its roll-up commit; the tasks' rows after."""
    tick = sandbox.cox("chair", "run", "--once", timeout=180)
    assert tick.returncode == 0, tick.stdout + tick.stderr
    acted = _owner(sandbox, "SELECT status FROM chair_actions WHERE kind = 'approve_phase_tasks'")[0]
    assert acted and {a[0] for a in acted} == {"done"}, acted
    return _owner(sandbox, "SELECT task_id, state, merged_commit FROM work_items WHERE initiative = %s AND kind = 'task' "
                           "ORDER BY task_id", args=(INITIATIVE,))[0]


_CLONE_TRACE = re.compile(r"lane: clone (?P<url>\S+): mirror (?P<mirror>\w+), mirror fetched (?P<fetched>\d+) object\(s\); "
                          r"(?P<how>borrowed from the mirror|plain clone), received (?P<received>\d+) object\(s\)")


def _clone_trace(sandbox, run_id: str) -> dict[str, str]:
    """What the lane's own clone cost, from the trace line it logs (`harness.repo_cache.trace_line`)."""
    found = _CLONE_TRACE.search(_run_log(sandbox, run_id))
    assert found, _run_log(sandbox, run_id)
    return found.groupdict()


def _objects_since(sandbox, origin: Path, tips: list[str]) -> int:
    """How many objects origin holds that none of `tips` reaches: what a mirror holding `tips` still lacks."""
    listed = sandbox.git(origin, "rev-list", "--objects", "--all", "--not", *tips)
    return len([line for line in listed.splitlines() if line.strip()])


def _lane_refs(sandbox, repo) -> list[str]:
    return sandbox.git(repo.path, "for-each-ref", "--format=%(refname)", "refs/coxswain/").split()


def _freeze_lane_and_lose_its_worker(sandbox, worker: Worker) -> tuple[str, int]:
    """Kill the worker (nobody renews the claim) and freeze its lane's process group where it stands."""
    run_id = _row(sandbox)["run_id"]
    lane = _lane_pid(sandbox, run_id)
    os.killpg(lane, signal.SIGSTOP)
    worker.kill()
    return run_id, lane


def _thaw(lane: int) -> None:
    with __import__("contextlib").suppress(ProcessLookupError):
        os.killpg(lane, signal.SIGCONT)


def test_three_tasks_build_in_parallel_each_pushed_as_it_lands_and_the_approved_round_approves_them(lane_machine):
    sandbox, repo, name, env, init_sha, launchable = lane_machine
    held_before = _objects_since(sandbox, repo.origin, [])
    worker = Worker(sandbox, env, "once", "--name", name)
    try:
        first = _until(lambda: [s for s in _steps(sandbox) if s["kind"] == "rollup"], 240, "the first roll-up")[0]
        # Pushed as it lands: origin holds the commit the row names, and t3 has not started.
        on_origin = sandbox.git(repo.origin, "rev-parse", BRANCH)
        assert first["task_id"] == "t1" and first["subject_sha"] == on_origin, first
        assert not [s for s in _steps(sandbox) if s["task_id"] == "t3"], _steps(sandbox)
        # The lane builds in a clone of its own, whose origin is the real one (the mirror is never a remote), and
        # which keeps none of the mirror's objects borrowed.
        own = launchable.worktrees / _row(sandbox)["run_id"] / "_repo"
        assert sandbox.git(own, "remote") == "origin"
        assert sandbox.git(own, "remote", "get-url", "origin") == str(repo.origin)
        assert not (own / ".git" / "objects" / "info" / "alternates").exists()
        # Only the roll-ups happen in the clone (its one extra worktree is the phase's); the tasks build in the shared
        # checkout as before, where t2, still checking, holds its worktree.
        listed = sandbox.git(own, "worktree", "list", "--porcelain").splitlines()
        in_clone = [line for line in listed if line.startswith("worktree ")]
        assert len(in_clone) == 2 and in_clone[1].endswith("/_phase"), in_clone
        in_shared = sandbox.git(repo.path, "worktree", "list", "--porcelain")
        assert in_shared.count("\nworktree ") >= 1, in_shared
        out = worker.finished(timeout=300)
    finally:
        worker.kill()
    row = _row(sandbox)
    run_id = row["run_id"]
    # L6: the lane reviewed its own phase once the smoke passed, and the worker finished the claim on that round.
    assert "parked as built" not in out and "finished approved: the phase review approved it in round 1" in out, out
    assert (row["state"], row["outcome"], row["claim_epoch"], row["attempts"]) == ("finished", "approved", 1, 1), row

    commits = _commits(sandbox, repo.origin)
    assert [(c["initiative"], c["phase"], c["task"], c["run"], c["kind"]) for c in commits][2:] == [
        (INITIATIVE, PHASE, "t3", run_id, "task")]
    assert sorted(c["task"] for c in commits) == ["t1", "t2", "t3"] and len(commits) == 3, commits
    assert all(len(c["parents"].split()) == 1 for c in commits)  # linear: no merge commits
    assert sandbox.git(repo.origin, "rev-parse", INIT) == init_sha  # one merge owner: the lane never moves init/ship
    assert _lane_refs(sandbox, repo) == []  # the run's private refs are gone with it
    assert not (launchable.worktrees / run_id).exists()  # and its own clone, which held the refs it fetched
    assert not (sandbox.workspace / "runs" / f"{run_id}.lane-beat").exists()
    cold = _clone_trace(sandbox, run_id)
    assert (cold["mirror"], cold["how"], cold["received"]) == ("created", "borrowed from the mirror", "0"), cold
    assert int(cold["fetched"]) == held_before, cold  # the whole of origin as the lane found it, once

    steps = {(s["task_id"], s["kind"]): s for s in _steps(sandbox, run_id)}
    assert {k for k in steps if k[1] == "rollup"} == {("t1", "rollup"), ("t2", "rollup"), ("t3", "rollup")}
    # L2: the repository names no phase level, so the smoke row says so, passed, at the tip it parked.
    assert (steps[("", "smoke")]["ok"], steps[("", "smoke")]["subject_sha"]) == (1, commits[-1]["sha"]), steps
    assert {steps[(c["task"], "rollup")]["subject_sha"] for c in commits} == {c["sha"] for c in commits}
    # t1 and t2 ran at once: t1's check passes only once t2's check is running (the `await:t2` barrier), so its roll-up
    # proves the overlap; and the lane started t2 before t1 rolled up, in the lane's own order of events.
    log = _run_log(sandbox, run_id)
    assert log.index("lane: building t2") < log.index("lane: t1 rolled up"), log
    # t3 started only after both rolled up.
    assert log.index("lane: t2 rolled up") < log.index("lane: building t3"), log
    assert log.index("lane: t1 rolled up") < log.index("lane: building t3"), log
    # Reviewed once, as a phase: one `review` row for round 1 at the tip, one phase reviewer call, no task's review.
    assert (steps[("", "review")]["step"], steps[("", "review")]["subject_sha"]) == ("phase/review/1", commits[-1]["sha"])
    assert _reviews(sandbox, run_id) == ["phase/review/1"]
    assert f"the lane writes as cox_w_{name.replace('-', '_')}, scoped" in _run_log(sandbox, run_id)

    # The chair approves each task at its roll-up commit, both writes at once.
    by_task = {c["task"]: c["sha"] for c in commits}
    assert _approve_tasks(sandbox) == [[t, "approved", by_task[t]] for t in ("t1", "t2", "t3")]
    assert sandbox.git(repo.origin, "rev-parse", INIT) == init_sha


def test_a_frozen_lane_is_stopped_by_the_next_claim_which_builds_only_what_is_missing(lane_machine):
    """The worker dies after two roll-ups and its lane freezes mid-check. Once the lease lapses, the next claim on this
    machine stops the frozen lane (it does not refuse its own launch for as long as that lives), sweeps what it left,
    and builds t3 alone; the frozen lane wrote nothing after it froze."""
    sandbox, repo, name, env, init_sha, launchable = lane_machine
    launchable.scripted(_answers({"t1": 1, "t2": 1, "t3": 600}))  # t3's check outlasts everything below
    first = Worker(sandbox, env, "once", "--name", name)
    try:
        _until(lambda: {s["task_id"] for s in _steps(sandbox) if s["kind"] == "rollup"} == {"t1", "t2"}
               and [s for s in _steps(sandbox) if (s["task_id"], s["kind"]) == ("t3", "build")], 240,
               "two roll-ups and t3's build")
        stale_run, lane = _freeze_lane_and_lose_its_worker(sandbox, first)
    finally:
        first.kill()
    try:
        held = _row(sandbox)
        frozen_at = _store_now(sandbox)
        _until(lambda: _store_now(sandbox) > held["lease_until"], LEASE_S + 30, "the lease to lapse by the store's clock")
        launchable.scripted(_answers({"t1": 1, "t2": 1, "t3": 1}))
        resumed = Worker(sandbox, env, "once", "--name", name).finished()
        assert f"stopping {stale_run} (pid {lane}), a lane of an older claim" in resumed, resumed
        assert not _alive(lane)
    finally:
        _thaw(lane)
    row = _row(sandbox)
    assert (row["claim_epoch"], row["state"], row["outcome"]) == (2, "finished", "approved"), (row, resumed)
    assert f"swept what {stale_run} left behind" in _run_log(sandbox, row["run_id"])
    built = [s["task_id"] for s in _steps(sandbox, row["run_id"]) if s["kind"] == "build"]
    assert built == ["t3"], _steps(sandbox, row["run_id"])
    commits = _commits(sandbox, repo.origin)
    assert [(c["task"], c["run"]) for c in commits][2:] == [("t3", row["run_id"])] and len(commits) == 3, commits
    assert {c["run"] for c in commits[:2]} == {stale_run}
    assert not [s for s in _steps(sandbox, stale_run) if s["finished_at"] > frozen_at], _steps(sandbox, stale_run)
    assert _lane_refs(sandbox, repo) == [] and not (launchable.worktrees / stale_run).exists()
    assert sandbox.git(repo.origin, "rev-parse", INIT) == init_sha


PRE_PUSH = """#!/bin/sh
# Smoke: hold t3's roll-up push for a few seconds, after the lane checked its claim and before git sends the refs.
while read -r _ sha _ _; do
  if git log -1 --format=%B "$sha" | grep -qx 'Cox-Task: t3' && [ ! -e {marker} ]; then touch {marker}; sleep 5; fi
done
exit 0
"""


def test_a_lane_frozen_between_its_claim_check_and_its_push_writes_no_row_and_the_next_claim_adopts_the_push(lane_machine):
    """The window no claim check can close: the lane checked its claim, then froze before git sent the refs. Its
    claim lapses and it wakes with the push done behind its back: it writes no row for it and stops. The next claim
    finds t3's commit on origin, records its roll-up, and builds nothing twice."""
    sandbox, repo, name, env, init_sha, _ = lane_machine
    marker = sandbox.home / "pushing-t3"
    hook = repo.path / ".git" / "hooks" / "pre-push"
    hook.write_text(PRE_PUSH.format(marker=marker), encoding="utf-8")
    hook.chmod(0o755)
    first = Worker(sandbox, env, "once", "--name", name)
    try:
        _until(marker.exists, 240, "t3's push to start")
        stale_run, lane = _freeze_lane_and_lose_its_worker(sandbox, first)
    finally:
        first.kill()
    try:
        held = _row(sandbox)
        _until(lambda: _store_now(sandbox) > held["lease_until"], LEASE_S + 30, "the lease to lapse by the store's clock")
        woke_at = _store_now(sandbox)
        _thaw(lane)
        _until(lambda: not _alive(lane), 60, "the woken lane to stop")
    finally:
        _thaw(lane)
    log = _run_log(sandbox, stale_run)
    assert "lane: stopping:" in log, log
    commits = _commits(sandbox, repo.origin)
    assert [c["task"] for c in commits][2:] == ["t3"] and {c["run"] for c in commits} == {stale_run}, commits
    stale = _steps(sandbox, stale_run)
    assert not [s for s in stale if s["finished_at"] >= woke_at] and ("t3", "rollup") not in {
        (s["task_id"], s["kind"]) for s in stale}, stale

    hook.unlink()
    resumed = Worker(sandbox, env, "once", "--name", name).finished()
    row = _row(sandbox)
    assert (row["claim_epoch"], row["state"], row["outcome"]) == (2, "finished", "approved"), (row, resumed)
    mine = {(s["task_id"], s["kind"]): s for s in _steps(sandbox, row["run_id"])}
    assert ("t3", "build") not in mine and mine[("t3", "rollup")]["subject_sha"] == commits[-1]["sha"], mine
    assert len(_commits(sandbox, repo.origin)) == 3
    assert sandbox.git(repo.origin, "rev-parse", INIT) == init_sha


def test_a_refused_push_is_reconciled_and_the_healthy_holder_keeps_its_claim(lane_machine):
    """While t2 is in its check, another lane's commit of t2 lands on origin (a stale lane, played by the test). The
    holder's push of t2 is refused: it checks its claim (still its own), fetches, adopts the commit already there as
    t2's roll-up, and goes on to t3 on top of it. Nothing loses the claim, and no attempt is spent."""
    sandbox, repo, name, env, init_sha, launchable = lane_machine
    launchable.scripted(_answers({"t1": 1, "t2": 25, "t3": 1}))
    worker = Worker(sandbox, env, "once", "--name", name)
    try:
        _until(lambda: [s for s in _steps(sandbox) if (s["task_id"], s["kind"]) == ("t1", "rollup")], 240, "t1's roll-up")
        other = sandbox.home / "other"
        sandbox.git(repo.path.parent, "clone", "--quiet", "--branch", BRANCH, str(repo.origin), str(other))
        for path, text in ((other / "notes" / "t2.txt", "t2\n"), (other / "waits" / "t2", "25\n")):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        sandbox.git(other, "add", "-A")
        sandbox.git(other, "commit", "--quiet", "-m",
                    f"epic {INITIATIVE}.p1-9: t2\n\nAdd note t2\n\nCox-Initiative: {INITIATIVE}\nCox-Phase: {PHASE}\n"
                    f"Cox-Task: t2\nCox-Run: {INITIATIVE}.p1-9\nCox-Kind: task\n")
        sandbox.git(other, "push", "--quiet", "origin", f"HEAD:refs/heads/{BRANCH}")
        theirs = sandbox.git(other, "rev-parse", "HEAD")
        out = worker.finished(timeout=300)
    finally:
        worker.kill()
    row = _row(sandbox)
    assert (row["state"], row["outcome"], row["claim_epoch"], row["attempts"]) == ("finished", "approved", 1, 1), (row, out)
    log = _run_log(sandbox, row["run_id"])
    assert "t2's push of" in log and "came back rejected" in log and "next: adopt" in log, log
    assert "lane: stopping:" not in log, log
    commits = _commits(sandbox, repo.origin)
    assert [(c["task"], c["run"]) for c in commits] == [
        ("t1", row["run_id"]), ("t2", f"{INITIATIVE}.p1-9"), ("t3", row["run_id"])], commits
    steps = {(s["task_id"], s["kind"]): s for s in _steps(sandbox, row["run_id"])}
    assert steps[("t2", "rollup")]["subject_sha"] == theirs, steps
    assert sandbox.git(repo.origin, "rev-parse", INIT) == init_sha


# L2: the phase level of the repository's `.agent-checks`, a wiring check none of the tasks' own checks covers. It
# notes where it ran (`smoke-ran`) and which environment it found there (`smoke-env`: the repository's own probe on
# PATH, and where the tree's `.venv` points), leaves a marker in that tree, and fails: no note says it is wired in.
SMOKE_CMD = ('echo "$PWD" >> {marks}/smoke-ran && touch .smoke-ran && '
             f'{{{{ command -v {plan.LANE_PROBE}; readlink .venv; }}}} > {{marks}}/smoke-env; '
             "{{ grep -q wired notes/t1.txt notes/t2.txt notes/t3.txt || {{ echo 'wiring broken: no note is wired' >&2; exit 1; }}; }}")


def test_a_phase_whose_wiring_is_broken_has_its_failed_smoke_reviewed_and_an_approve_of_it_is_quarantined(lane_machine):
    """Each task passes its own checks, one of which proves the smoke has run nowhere yet and left no marker in the
    task's tree. Once all three have rolled up, the lane runs the phase level once, in the phase worktree at the tip;
    it fails for real, so the `smoke` row comes after every roll-up and before the review, which is called once
    (the phase reviewer is scripted to approve). An approve over a failed smoke is written as a quarantine, so the
    worker finishes the phase `quarantined` with that reason, and never `failed` with the smoke's own."""
    sandbox, repo, name, env, init_sha, launchable = lane_machine
    marks = sandbox.home / "marks"
    (repo.path / ".agent-checks").write_text(f"# level: phase\n{SMOKE_CMD.format(marks=marks)}\n", encoding="utf-8")
    sandbox.git(repo.path, "add", ".agent-checks")
    sandbox.git(repo.path, "commit", "--quiet", "-m", "the phase level")
    path = launchable.cartridges / TEAM / "cartridge.yaml"
    cartridge = json.loads(path.read_text(encoding="utf-8"))
    cartridge["landing_areas"]["checks"].append(
        {"name": "no-smoke-yet", "cmd": f"test ! -e .smoke-ran && test ! -e {marks}/smoke-ran"})
    path.write_text(json.dumps(cartridge, indent=2) + "\n", encoding="utf-8")
    launchable.scripted(_answers({"t1": 1, "t2": 1, "t3": 1}))
    out = Worker(sandbox, env, "once", "--name", name).finished()

    row = _row(sandbox)
    run_id = row["run_id"]
    approved_failing = "the phase review quarantined it in round 1: the review approved a phase whose smoke had failed"
    assert f"finished quarantined: {approved_failing}" in out, out
    assert "finished failed" not in out, out
    assert (row["state"], row["outcome"], row["claim_epoch"], row["attempts"]) == ("finished", "quarantined", 1, 1), row
    assert row["reason"].startswith(approved_failing) and "the phase smoke failed" not in row["reason"], row

    commits = _commits(sandbox, repo.origin)
    assert sorted(c["task"] for c in commits) == ["t1", "t2", "t3"], commits  # every task passed and rolled up
    steps = _steps(sandbox, run_id)
    (smoke,) = [s for s in steps if s["kind"] == "smoke"]
    assert (smoke["ok"], smoke["step"], smoke["subject_sha"]) == (0, "phase/smoke/1", commits[-1]["sha"]), smoke
    # It started once the last roll-up was written (the store's clock, to the second), at the tip that roll-up made.
    assert smoke["started_at"] >= max(s["finished_at"] for s in steps if s["kind"] == "rollup"), steps
    log = _run_log(sandbox, run_id)
    assert max(log.index(f"lane: {t} rolled up") for t in ("t1", "t2", "t3")) < log.index("lane: the phase smoke runs"), log
    # The smoke ran once, in the phase worktree, and in no task's: each task's `no-smoke-yet` check passed.
    ran = (marks / "smoke-ran").read_text(encoding="utf-8").splitlines()
    assert len(ran) == 1 and ran[0].endswith(f"/{run_id}/{PHASE}/_phase"), ran
    # The phase worktree is in the lane's own clone, which has no venv: the smoke ran under the shared checkout's, the
    # one every task's checks run under (its bin first on PATH, and the tree's `.venv` linked to it).
    shared_venv = (repo.path / ".venv").resolve()
    assert (marks / "smoke-env").read_text(encoding="utf-8").splitlines() == [
        str(repo.path / ".venv" / "bin" / plan.LANE_PROBE), str(shared_venv)]
    assert {s["task_id"] for s in steps if s["kind"] == "checks" and s["ok"]} == {"t1", "t2", "t3"}, steps
    # The phase reviewer is asked once, after the smoke row, at the same tip, and its approve is the round's quarantine.
    assert _reviews(sandbox, run_id) == ["phase/review/1"]
    review = next(s for s in steps if s["kind"] == "review")
    assert (review["subject_sha"], review["finished_at"] >= smoke["finished_at"]) == (commits[-1]["sha"], True), steps
    rounds = _owner(sandbox, "SELECT round, verdict, reason FROM review_rounds WHERE initiative = %s ORDER BY round",
                    args=(INITIATIVE,))[0]
    assert [r[:2] for r in rounds] == [[1, "quarantine"]], rounds
    assert rounds[0][2].startswith("the review approved a phase whose smoke had failed"), rounds
    assert f"lane: the phase smoke at {commits[-1]['sha'][:12]} failed" in _run_log(sandbox, run_id)
    assert sandbox.git(repo.origin, "rev-parse", INIT) == init_sha


def test_a_phase_smoke_over_three_times_the_hosts_usual_time_is_marked_slow_and_logged_on_the_host(lane_machine):
    """Three earlier passed smokes of another phase on this host, with the same command, took 0.01 s, so this phase's
    first smoke (a one-second check) is slow: its row says so beside the usual time, the run log names the host, and
    the verdict is left as it is."""
    sandbox, repo, name, env, init_sha, launchable = lane_machine
    (repo.path / ".agent-checks").write_text("# level: phase\nsleep 1\n", encoding="utf-8")
    sandbox.git(repo.path, "add", ".agent-checks")
    sandbox.git(repo.path, "commit", "--quiet", "-m", "the phase level")
    earlier = json.dumps({"tip": "earlier", "cmds": ["sleep 1"], "host": name, "duration_s": 0.01, "reusable": True})
    for n in (1, 2, 3):  # `lane_smoke.usual_s` needs three before a host has a usual
        _owner(sandbox, "INSERT INTO step_results (run_id, step, initiative, phase, task_id, kind, round, ok, verdict, "
                        "result_json, finished_at, started_at, subject_sha, worker, claim_epoch, cost_usd, "
                        "artifacts_json) VALUES (%s, 'phase/smoke/1', %s, %s, '', 'smoke', 1, 1, 'passed', %s::jsonb, "
                        "'2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', 'earlier', %s, 0, 0, '[]')",
               args=(f"earlier-run-{n}", "other-initiative", "other-phase", earlier, name))
    launchable.scripted(_answers({"t1": 1, "t2": 1, "t3": 1}))
    out = Worker(sandbox, env, "once", "--name", name).finished()

    row = _row(sandbox)
    assert "finished failed" not in out, out
    (found,) = _owner(sandbox, "SELECT ok, result_json FROM step_results WHERE run_id = %s AND kind = 'smoke'",
                      args=(row["run_id"],))[0]
    result = found[1] if isinstance(found[1], dict) else json.loads(found[1])
    assert found[0] == 1 and result["slow"] is True and result["usual_s"] > 0, result
    assert result["duration_s"] > 3 * result["usual_s"], result
    assert f"on {name}: look at the host's load or docker, not the phase" in _run_log(sandbox, row["run_id"])


# L3: the worker count each check is spawned with, on a machine pinned to CORES cores (PYTHON_CPU_COUNT, which the
# product's `os.cpu_count()` reads), so the counts are literals and a swap of the task and gate shares fails. Three lanes
# share the machine: at THREADS 6 a lane builds 2 tasks at once, so a task check gets 18 // (2 * 3) = 3 workers and
# the phase smoke, which runs alone, 18 // 3 = 6.
XDIST_VAR, LANES, CORES = "PYTEST_XDIST_AUTO_NUM_WORKERS", 3, 18
RECORD = f'echo "${XDIST_VAR}" >> {{marks}}/{{name}}'


def _prepare_l3(sandbox, repo, launchable, name: str, task_check: str, *, phase_smoke: str | None = None,
                threads: int | None = None) -> None:
    """Append the `workers` check, run on each built task, to the team cartridge; optionally commit a phase-level
    `.agent-checks` line and set the worker's `hosts.threads`."""
    path = launchable.cartridges / TEAM / "cartridge.yaml"
    cartridge = json.loads(path.read_text(encoding="utf-8"))
    cartridge["landing_areas"]["checks"].append({"name": "workers", "cmd": task_check})
    path.write_text(json.dumps(cartridge, indent=2) + "\n", encoding="utf-8")
    if phase_smoke is not None:
        (repo.path / ".agent-checks").write_text(f"# level: phase\n{phase_smoke}\n", encoding="utf-8")
        sandbox.git(repo.path, "add", ".agent-checks")
        sandbox.git(repo.path, "commit", "--quiet", "-m", "the phase level")
    if threads is not None:
        _owner(sandbox, "UPDATE hosts SET threads = %s WHERE name = %s", args=(threads, name))


def _run_lane(sandbox, launchable, env: dict[str, str], name: str) -> None:
    """One worker run of the three tasks at `LANES` lanes on `CORES` cores, with no operator-set worker count."""
    launchable.scripted(_answers({"t1": 1, "t2": 1, "t3": 1}))
    clean = {k: v for k, v in env.items() if k != XDIST_VAR}
    Worker(sandbox, {**clean, "COX_LANE_CAPACITY": str(LANES), "PYTHON_CPU_COUNT": str(CORES)}, "once",
           "--name", name).finished()


def test_a_lane_on_a_shared_machine_spawns_each_task_check_with_its_share_and_the_phase_smoke_with_the_lane_s_slice(lane_machine):
    sandbox, repo, name, env, init_sha, launchable = lane_machine
    marks = sandbox.home / "marks"
    _prepare_l3(sandbox, repo, launchable, name, RECORD.format(marks=marks, name="task-workers"),
                phase_smoke=RECORD.format(marks=marks, name="smoke-workers"))
    _run_lane(sandbox, launchable, env, name)

    recorded = {n: set((marks / n).read_text(encoding="utf-8").split()) for n in ("task-workers", "smoke-workers")}
    assert recorded == {"task-workers": {"3"}, "smoke-workers": {"6"}}, recorded


# L3b: a thread budget of three task threads per lane (THREADS 9 at three lanes), so each of three tasks at once gets
# 18 // 9 = 2 workers. Each task check names the task it ran for (the one note its lane added) beside its count.
TASK_RECORD = (f'for f in $(git diff --name-only "$COX_LANE_BASE" HEAD -- notes); do echo "$(basename $f .txt) ${XDIST_VAR}" '
               ">> {marks}/task-workers; done")


def test_a_lane_with_three_task_threads_spawns_each_task_check_with_a_ninth_of_the_cores(lane_machine):
    sandbox, repo, name, env, init_sha, launchable = lane_machine
    marks = sandbox.home / "marks"
    _prepare_l3(sandbox, repo, launchable, name, TASK_RECORD.format(marks=marks), threads=9)
    _run_lane(sandbox, launchable, env, name)

    seen = {tuple(line.split()) for line in (marks / "task-workers").read_text(encoding="utf-8").splitlines()}
    assert seen == {("t1", "2"), ("t2", "2"), ("t3", "2")}, seen


# L3c: the incident machine, `hosts.threads` 0 (the budget is the cores): 18 // 3 lanes = 6 task threads, so all three
# tasks may build at once and each task check gets 18 // (3 lanes * 6 threads) = 1 worker, never more than the cores.
def test_a_lane_whose_host_states_no_thread_budget_spawns_each_task_check_with_one_worker(lane_machine):
    sandbox, repo, name, env, init_sha, launchable = lane_machine
    marks = sandbox.home / "marks"
    _prepare_l3(sandbox, repo, launchable, name, TASK_RECORD.format(marks=marks), threads=0)
    _run_lane(sandbox, launchable, env, name)

    seen = {tuple(line.split()) for line in (marks / "task-workers").read_text(encoding="utf-8").splitlines()}
    assert seen == {("t1", "1"), ("t2", "1"), ("t3", "1")}, seen


EMPTY_LINE = "t1: patch_empty: the build passed with no files touched"


def test_a_task_whose_build_passes_with_no_files_touched_leaves_a_failing_build_row_and_its_line_in_the_log(lane_machine):
    """t1's scripted build returns a patch that names no file and no files touched, a row the store marks ok before
    the fix. The lane writes a failing `build` row for t1 whose error is
    the task's own line, rolls nothing of t1 up, and logs that line in the `not rolled up` entry for t1."""
    sandbox, repo, name, env, init_sha, launchable = lane_machine
    answers = _answers({"t1": 1, "t2": 1, "t3": 1})
    answers["build@t1"] = {"patch": "diff --git a/notes/t1.txt b/notes/t1.txt\n", "summary": "nothing to change", "files_touched": [], "commands_run": []}
    launchable.scripted(answers)
    Worker(sandbox, env, "once", "--name", name).finished()

    run_id = _row(sandbox)["run_id"]
    (built,) = [s for s in _steps(sandbox, run_id) if s["kind"] == "build" and s["task_id"] == "t1"]
    assert built["ok"] == 0, built
    ((stored,),) = _owner(sandbox, "SELECT result_json::text FROM step_results WHERE run_id = %s AND step = %s",
                          args=(run_id, built["step"]))[0]
    assert json.loads(stored)["error"] == EMPTY_LINE, stored
    assert "t1" not in {c["task"] for c in _commits(sandbox, repo.origin)}
    assert f"lane: t1 not rolled up: {EMPTY_LINE}" in _run_log(sandbox, run_id)
    # The phase's own verdict reason, read from its queue row, quotes the same line: that is what the operator reads.
    assert "t1 (patch_empty: the build passed with no files touched)" in _row(sandbox)["reason"], _row(sandbox)
