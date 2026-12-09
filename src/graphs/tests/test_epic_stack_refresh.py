"""A reused phase branch is brought up to the initiative branch before any of its tasks builds.

The initiative branch is a phase's only parent. It moves when a sibling phase merges into it, and when a run takes
its own parent forward first (tests/test_epic_stale_branch.py).
At `task` there is no initiative branch and a phase is never refreshed."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

from harness import landing_store, store_queue
from harness.store_migrate import open_store
from harness.store_write import Store
from tests.epic_origin_support import builds as builds_of
from tests.epic_origin_support import commit_on_main as another_commits_on_main
from tests.epic_origin_support import first_then, lands_on_origin, with_origin
from tests.test_epic_driver import (  # noqa: F401 -- cart and repo are fixtures
    Runner,
    cart,
    drive,
    git,
    initiative,
    is_ancestor,
    new_file_patch,
    repo,
)
from tests.test_epic_stale_branch import INTEGRATE, ParentMoves, Resolves
from tests.test_epic_waves import Gated

INIT = "init/demo-initiative"
P1 = "epic/demo-initiative/p1-foundations"
PA, PB = "epic/demo-initiative/pa", "epic/demo-initiative/pb"
EDIT_SHARED = "diff --git a/shared.md b/shared.md\n--- a/shared.md\n+++ b/shared.md\n@@ -1 +1 @@\n-one\n+two\n"


def commit_on_main(repo: Path, name: str, text: str) -> None:  # noqa: F811
    (repo / name).write_text(text, encoding="utf-8")
    git("add", "-A", cwd=repo)
    git("commit", "-qm", f"main adds {name}", cwd=repo)


def one_store() -> Store:
    """One store across the runs of a test, as a deployment has: the landing record outlives a run."""
    return Store(open_store("sqlite:///:memory:", "2026-11-12T00:00:00+00:00"))


def task(ident: str, phase: str, state: str = "ready") -> dict:
    return {"id": ident, "phase": phase, "state": state, "needs": [], "surfaces": [], "title": ident, "body": ident,
            **({"merged": True} if state == "approved" else {})}


def siblings(*tasks: dict) -> dict:
    """Two phases with no edge between them: they build side by side and each merges into the initiative branch."""
    return {**initiative(), "phases": ["pa", "pb"], "items": list(tasks)}


def scripted(**patches: str) -> Gated:
    """A runner that knows the sibling tasks' ids; `patches` replace the one-new-file patch each task builds."""
    runner = Gated()
    runner.patches.update({name.replace("_", "-"): patch for name, patch in patches.items()})
    return runner


def builds(runner: Runner) -> list[str]:
    return [c["prompt"] for c in runner.calls if c["role"] == "build"]


def by_phase(result: dict) -> dict[str, dict]:
    return {p["phase"]: p for p in result["phases"]}


def test_a_reused_phase_takes_what_a_sibling_merged_and_builds_on_it_then_merges_again(repo, cart, tmp_path) -> None:  # noqa: F811
    store = one_store()
    first, _ = drive(
        repo, cart, tmp_path, store=store, run_id="epic-1", work=siblings(task("ta-one", "pa"), task("tb-one", "pb")),
        runner=scripted(ta_one=new_file_patch("shared.md", "one")),
    )
    assert {p["initiative_merge"]["status"] for p in first["phases"]} == {"merged"}
    assert not is_ancestor(repo, PA, PB), "pb was cut before pa merged"

    work = siblings(task("ta-one", "pa", "approved"), task("tb-one", "pb", "approved"), task("tb-two", "pb"))
    result, runner = drive(repo, cart, tmp_path, store=store, run_id="epic-2", work=work, runner=scripted(tb_two=EDIT_SHARED))

    pb = by_phase(result)["pb"]
    assert pb["refreshed"].startswith(f"refreshed {PB} onto {INIT}: head ")
    assert len(builds(runner)) == 1
    assert next(t for t in result["tasks"] if t["id"] == "tb-two")["state"] == "approved"
    assert git("show", f"{PB}:shared.md", cwd=repo) == "two"
    # The phase had merged before; the work it gained since is merged too, and the record lists what each merge carried.
    assert pb["status"] == "complete" and pb["initiative_merge"]["status"] == "merged"
    assert git("show", f"{INIT}:shared.md", cwd=repo) == "two"
    assert landing_store.get_record(store.conn, "demo-initiative")["phases"]["pb"]["tasks"] == ["tb-one", "tb-two"]


def test_a_refresh_that_conflicts_blocks_the_phase_names_the_path_and_builds_nothing(repo, cart, tmp_path) -> None:  # noqa: F811
    """Both siblings wrote one file. One merged; the other cannot take the initiative tip, and its work stays where it is."""
    store = one_store()
    first, _ = drive(
        repo, cart, tmp_path, store=store, run_id="epic-1", work=siblings(task("ta-one", "pa"), task("tb-one", "pb")),
        runner=scripted(ta_one=new_file_patch("shared.md", "from pa"), tb_one=new_file_patch("shared.md", "from pb")),
    )
    statuses = {p["phase"]: p["initiative_merge"]["status"] for p in first["phases"]}
    assert sorted(statuses.values()) == ["conflicted", "merged"]
    loser = next(p for p, s in statuses.items() if s == "conflicted")
    branch = f"epic/demo-initiative/{loser}"
    before = git("rev-parse", branch, cwd=repo)

    states = [task("ta-one", "pa", "approved"), task("tb-one", "pb", "approved"), task("ta-two" if loser == "pa" else "tb-two", loser)]
    result, runner = drive(repo, cart, tmp_path, store=store, run_id="epic-2", work=siblings(*states), runner=scripted())

    record = by_phase(result)[loser]
    assert record["status"] == "blocked" and "refreshed" not in record
    assert "shared.md" in record["reason"] and "was not built on the stale tree" in record["reason"]
    assert {"id": loser, "phase": loser, "grain": "phase", "reason": record["reason"]} in result["quarantined"]
    assert builds(runner) == []
    assert git("rev-parse", branch, cwd=repo) == before
    assert git("status", "--porcelain", cwd=repo) == ""


def test_a_phase_that_holds_the_initiative_tip_records_no_refreshed_entry(repo, cart, tmp_path) -> None:  # noqa: F811
    """A phase that has not merged yet (a task of it was refused) is reopened where it stands."""
    store = one_store()
    one = initiative(two_phases=False)
    first, _ = drive(repo, cart, tmp_path, store=store, run_id="epic-1", work=one, patches={"t1-probe": new_file_patch("t1-probe.txt")})
    assert first["phases"][0]["status"] == "partial" and first["phases"][0]["initiative_merge"]["status"] == "not_built"
    before = git("rev-parse", P1, cwd=repo)

    t1, t2 = one["items"]
    work = {**one, "items": [{**t1, "state": "approved", "merged": True}, t2]}
    result, runner = drive(repo, cart, tmp_path, store=store, run_id="epic-2", work=work, patches={"t2-bench": new_file_patch("t2-bench.txt")})

    record = result["phases"][0]
    assert record["reused_branch"] is True and "refreshed" not in record
    assert len(builds(runner)) == 1
    assert is_ancestor(repo, before, P1)


@pytest.mark.usefixtures("at_task")
def test_at_task_a_reused_phase_is_never_refreshed(repo, cart, tmp_path) -> None:  # noqa: F811
    one = initiative(two_phases=False)
    drive(repo, cart, tmp_path, run_id="epic-1", work={**one, "items": one["items"][:1]})
    before = git("rev-parse", P1, cwd=repo)

    t1, t2 = one["items"]
    work = {**one, "items": [{**t1, "state": "approved", "merged": True}, t2]}
    result, runner = drive(repo, cart, tmp_path, run_id="epic-2", work=work, patches={"t2-bench": new_file_patch("t2-bench.txt")})

    record = result["phases"][0]
    assert record["reused_branch"] is True and "refreshed" not in record
    assert len(builds(runner)) == 1 and is_ancestor(repo, before, P1)
    assert git("branch", "--list", "init/*", cwd=repo) == ""


# ── a check-failure retry builds on a phase branch that holds the parent's fixes ──

RECTIFY = "integrate-rectify"
LINT = [{"name": "lint", "cmd": f"{sys.executable} check.py"}]


class Retried(ParentMoves):
    """Builds t1-probe broken, then good once the ticket carries its failed check; `during` runs while it first builds.

    Each t1-probe build records the phase branch head and, for the retry, what its tree held for `moved.md`: a
    phase's view of the runner reads its own tree through `repo_dir`."""

    repo_dir = None

    def __init__(self, repo: Path, patches: dict[str, str], during=lambda: None) -> None:  # noqa: F811
        super().__init__(repo, patches, during)
        self.seen = []

    def run(self, *, role, tier=None, hints=None, schema, prompt, context=(), thread=None, budget_usd=None, task=None,
            wait_if_paused=None):
        if role == "build" and "failed its configured checks" in prompt:
            note = Path(self.repo_dir) / "moved.md"
            with self.lock:
                self.calls.append({"role": role, "prompt": prompt})
                self.seen.append({"head": git("rev-parse", P1, cwd=self.repo), "saw": note.read_text() if note.exists() else None})
            patch = new_file_patch("t1-probe.txt")
            return {"patch": patch, "summary": "fixed", "files_touched": ["t1-probe.txt"], "commands_run": []}
        if role == "build" and task == "t1-probe" and not self.moved:
            with self.lock:
                self.seen.append({"head": git("rev-parse", P1, cwd=self.repo), "saw": None})
        return super().run(role=role, tier=tier, schema=schema, prompt=prompt, context=context, thread=thread,
                           budget_usd=budget_usd, task=task, wait_if_paused=wait_if_paused)


BROKEN = {"t1-probe": new_file_patch("t1-probe.txt", "broken"), "t2-bench": new_file_patch("t2-bench.txt")}


class ResolvesBench(Retried):
    """The integrate task's builder resolves the conflict in t2-bench.txt, replacing it, markers and all, with `ok`."""

    def run(self, *, role, tier=None, hints=None, schema, prompt, context=(), thread=None, budget_usd=None, task=None,
            wait_if_paused=None):
        if role == "build" and task == RECTIFY:
            with self.lock:
                self.calls.append({"role": role, "prompt": prompt, "task": task})
            lines = git("show", f"{INTEGRATE}:t2-bench.txt", cwd=self.repo).splitlines()
            patch = (
                "diff --git a/t2-bench.txt b/t2-bench.txt\n--- a/t2-bench.txt\n+++ b/t2-bench.txt\n"
                f"@@ -1,{len(lines)} +1 @@\n" + "".join(f"-{line}\n" for line in lines) + "+ok\n"
            )
            return {"patch": patch, "summary": "resolved", "files_touched": ["t2-bench.txt"], "commands_run": []}
        return super().run(role=role, tier=tier, schema=schema, prompt=prompt, context=context, thread=thread,
                           budget_usd=budget_usd, task=task, wait_if_paused=wait_if_paused)


def t1_builds(runner: Runner) -> int:
    return sum(1 for p in builds(runner) if "t1-probe" in p)


def test_a_retry_after_the_parent_gained_a_fix_runs_on_a_phase_branch_that_holds_it(repo, cart, tmp_path) -> None:  # noqa: F811
    cart["landing_areas"]["checks"] = LINT
    bare = with_origin(repo, tmp_path)
    runner = Retried(repo, BROKEN, during=lands_on_origin(bare, tmp_path, "moved.md", "moved\n"))

    result, _ = drive(repo, cart, tmp_path, store=one_store(), runner=runner, work=initiative(two_phases=False))

    first, retry = runner.seen
    assert retry["saw"] == "moved\n", "the retry's tree holds the fix main gained after the claim"
    assert retry["head"] != first["head"] and is_ancestor(repo, "origin/main", P1)
    assert git("show", f"{P1}:moved.md", cwd=repo) == "moved"
    assert result["quarantined"] == [] and t1_builds(runner) == 2
    task_row = next(t for t in result["tasks"] if t["id"] == "t1-probe")
    assert task_row["refix"] == ["revise"]
    assert {"check": "fix loop re-entry", "output": "revise after lint: attempts spent 2 of 3"} in task_row["evidence"]


def test_a_retry_on_a_branch_that_is_already_current_changes_nothing_and_builds_once_more(repo, cart, tmp_path) -> None:  # noqa: F811
    cart["landing_areas"]["checks"] = LINT
    runner = Retried(repo, BROKEN)

    result, _ = drive(repo, cart, tmp_path, store=one_store(), runner=runner, work=initiative(two_phases=False))

    first, retry = runner.seen
    assert retry["head"] == first["head"] and retry["saw"] is None
    assert result["quarantined"] == [] and t1_builds(runner) == 2
    assert next(t for t in result["tasks"] if t["id"] == "t1-probe")["refix"] == ["revise"]


def test_a_retry_whose_fetch_fails_is_held_not_quarantined_and_spends_no_attempt(repo, cart, tmp_path, capsys) -> None:  # noqa: F811
    cart["landing_areas"]["checks"] = LINT
    bare = with_origin(repo, tmp_path)
    store = one_store()
    runner = Retried(repo, BROKEN, during=lambda: shutil.rmtree(bare))

    result, _ = drive(repo, cart, tmp_path, store=store, runner=runner, work=initiative(two_phases=False))

    assert "git fetch origin failed" in capsys.readouterr().out
    row = next(t for t in result["tasks"] if t["id"] == "t1-probe")
    assert row["status"] == "held" and row["reason"].startswith("git fetch origin failed") and not row.get("quarantine")
    assert {"check": "fix loop re-entry", "output": f"held, not re-entered: {row['reason']}"} in row["evidence"]
    assert result["quarantined"] == [] and "refix" not in row
    assert next(r for r in store_queue.read(store.conn, "demo-initiative") if r["task_id"] == "t1-probe")["state"] == "ready"
    assert t1_builds(runner) == 1 and len(runner.seen) == 1, "no re-entry built"


def test_a_retry_whose_parent_cannot_be_taken_forward_is_held_names_the_conflict_and_spends_no_attempt(repo, cart, tmp_path, capsys) -> None:  # noqa: F811
    cart["landing_areas"]["checks"] = LINT
    bare = with_origin(repo, tmp_path)
    store = one_store()
    one = initiative(two_phases=False)
    t1, t2 = one["items"]
    drive(repo, cart, tmp_path, store=store, run_id="epic-1", work={**one, "items": [t2]}, patches={"t2-bench": BROKEN["t2-bench"]})
    assert git("show", f"{INIT}:t2-bench.txt", cwd=repo) == "ok"

    work = {**one, "items": [t1, {**t2, "state": "approved", "merged": True}]}
    runner = Retried(repo, BROKEN, during=lands_on_origin(bare, tmp_path, "t2-bench.txt", "main wrote this too\n"))
    result, _ = drive(repo, cart, tmp_path, store=store, run_id="epic-2", runner=runner, work=work)

    held = (
        f"t1-probe held before its retry: {INIT} is behind main, and merging main into it conflicts in t2-bench.txt; "
        f"integrate task {RECTIFY} resolves it first, so no phase builds on the old base"
    )
    assert held in capsys.readouterr().out
    reason = held.removeprefix("t1-probe held before its retry: ")
    row = next(t for t in result["tasks"] if t["id"] == "t1-probe")
    assert row["status"] == "held" and row["reason"] == reason and not row.get("quarantine")
    assert {"check": "fix loop re-entry", "output": f"held, not re-entered: {reason}"} in row["evidence"]
    assert result["quarantined"] == [] and "refix" not in row
    assert next(r for r in store_queue.read(store.conn, "demo-initiative") if r["task_id"] == "t1-probe")["state"] == "ready"
    assert next(p for p in result["phases"] if p["phase"] != "integrate")["status"] != "complete"
    assert t1_builds(runner) == 1 and len(runner.seen) == 1, "no re-entry built"
    assert [r["task_id"] for r in store_queue.read(store.conn, "demo-initiative") if r["phase"] == "integrate"] == [RECTIFY]

    # The held task is still ready: once the integrate task has merged, the next run builds it, on a base that holds main.
    good = {"t1-probe": new_file_patch("t1-probe.txt"), "t2-bench": BROKEN["t2-bench"]}
    drive(repo, cart, tmp_path, store=store, run_id="epic-3", runner=ResolvesBench(repo, good), work=work)
    assert is_ancestor(repo, "origin/main", INIT)
    result, runner = drive(repo, cart, tmp_path, store=store, run_id="epic-4", runner=Retried(repo, good), work=work)
    assert t1_builds(runner) == 1 and result["quarantined"] == []
    assert is_ancestor(repo, "origin/main", P1)
    assert next(t for t in result["tasks"] if t["id"] == "t1-probe")["state"] == "approved"


class FailsOnce(Resolves):
    """The rectify task's first build leaves the conflict in place, so its check fails; the retry resolves it."""

    def run(self, *, role, tier=None, hints=None, schema, prompt, context=(), thread=None, budget_usd=None, task=None,
            wait_if_paused=None):
        if role == "build" and "failed its configured checks" in prompt:
            return super().run(role=role, tier=tier, schema=schema, prompt=prompt, context=context, thread=thread,
                               budget_usd=budget_usd, task=RECTIFY)
        if role == "build" and task == RECTIFY:
            with self.lock:
                self.calls.append({"role": role, "prompt": prompt, "task": task})
            patch = new_file_patch("note.md", "left for the retry")
            return {"patch": patch, "summary": "started", "files_touched": ["note.md"], "commands_run": []}
        return super().run(role=role, tier=tier, schema=schema, prompt=prompt, context=context, thread=thread,
                           budget_usd=budget_usd, task=task)


def test_a_retry_in_the_integrate_phase_builds_again_and_is_not_held_on_its_own_task(repo, cart, tmp_path) -> None:  # noqa: F811
    store = one_store()
    first, second = first_then()
    drive(repo, cart, tmp_path, store=store, run_id="epic-1", work=first)
    another_commits_on_main(repo, "t1-probe.txt", "main wrote this too\n")

    runner = FailsOnce(repo, {"t2-bench": new_file_patch("t2-bench.txt")})
    result, _ = drive(repo, cart, tmp_path, store=store, run_id="epic-2", work=second, runner=runner)

    row = next(t for t in result["tasks"] if t["id"] == RECTIFY)
    assert not any(str(e["output"]).startswith("held, not re-entered") for e in row["evidence"])
    assert row["refix"] == ["revise"] and not row.get("quarantine") and result["quarantined"] == []
    assert [c["task"] for c in builds_of(runner)] == [RECTIFY, RECTIFY], "the rectify task built, failed its check, and built again"
    assert next(p for p in result["phases"] if p["phase"] == "integrate")["status"] == "complete"
    assert git("show", f"{INIT}:t1-probe.txt", cwd=repo) == "ok"


@pytest.mark.usefixtures("at_task")
def test_at_task_a_retry_takes_nothing_forward_and_builds_as_before(repo, cart, tmp_path) -> None:  # noqa: F811
    cart["landing_areas"]["checks"] = LINT
    runner = Retried(repo, BROKEN)

    result, _ = drive(repo, cart, tmp_path, runner=runner, work=initiative(two_phases=False))

    assert result["quarantined"] == [] and t1_builds(runner) == 2
    assert git("branch", "--list", "init/*", cwd=repo) == ""
