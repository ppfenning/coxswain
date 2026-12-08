"""Before a run builds, its initiative branch takes its parent forward, so no phase builds on an old base (H4.2).

Sixteen initiative branches were 18 to 51 commits behind `main`, six of them in conflict: the parent was resolved once,
when the branch was cut, and only the lander took it forward, at land time. Now each run merges the parent into the
initiative branch first. A reused phase branch then takes the initiative tip (`refresh_level`), and a new one is cut
from it. When the merge conflicts, the run files a rectify task in the `integrate` phase, on a branch holding the
conflicted merge, and every other phase waits until it has merged.

Every run here is a real `run_epic` on a real repository and one throwaway sqlite store; only the model is scripted.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from harness import epic, landing_ops, landing_store, store_lease, store_queue
from harness.store_migrate import open_store
from harness.store_write import Store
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

INITIATIVE = "demo-initiative"
INIT = f"init/{INITIATIVE}"
P1 = f"epic/{INITIATIVE}/p1-foundations"
INTEGRATE = f"epic/{INITIATIVE}/integrate"
RECTIFY = "integrate-rectify"


def _store() -> Store:
    """One store across a test's runs, as a deployment has: the landing record outlives a run."""
    return Store(open_store("sqlite:///:memory:", "2026-11-17T00:00:00+00:00"))


def main_commit(repo: Path, name: str, text: str) -> None:  # noqa: F811
    (repo / name).write_text(text, encoding="utf-8")
    git("add", "-A", cwd=repo)
    git("commit", "-qm", f"another initiative lands {name}", cwd=repo)


def first_then(t2_state: str = "ready") -> tuple[dict, dict]:
    """The work of the first run (t1-probe alone) and of the next (t1-probe approved and merged, t2-bench `t2_state`)."""
    one = initiative(two_phases=False)
    t1, t2 = one["items"]
    return {**one, "items": [t1]}, {**one, "items": [{**t1, "state": "approved", "merged": True}, {**t2, "state": t2_state}]}


class Resolves(Runner):
    """Scripted as `Runner`, and the integrate task's builder resolves the conflict: it reads the conflicted file from
    the integrate branch, as a builder reads its tree, and replaces it, markers and all, with `ok`."""

    def __init__(self, repo: Path, patches: dict[str, str]) -> None:  # noqa: F811
        super().__init__(patches)
        self.repo = repo

    def run(self, *, role, tier=None, hints=None, schema, prompt, context=(), thread=None, budget_usd=None, task=None,
            wait_if_paused=None):
        if role == "build" and task == RECTIFY:
            with self.lock:
                self.calls.append({"role": role, "prompt": prompt, "task": task})
            lines = git("show", f"{INTEGRATE}:t1-probe.txt", cwd=self.repo).splitlines()
            patch = (
                "diff --git a/t1-probe.txt b/t1-probe.txt\n--- a/t1-probe.txt\n+++ b/t1-probe.txt\n"
                f"@@ -1,{len(lines)} +1 @@\n" + "".join(f"-{line}\n" for line in lines) + "+ok\n"
            )
            return {"patch": patch, "summary": "resolved", "files_touched": ["t1-probe.txt"], "commands_run": []}
        return super().run(role=role, tier=tier, schema=schema, prompt=prompt, context=context, thread=thread,
                           budget_usd=budget_usd, task=task)


def rectify_builds(runner: Runner) -> list[dict]:
    return [c for c in runner.calls if c["role"] == "build"]


def test_a_run_on_a_branch_behind_its_parent_starts_from_the_refreshed_branch(repo, cart, tmp_path) -> None:  # noqa: F811
    store = _store()
    first, second = first_then()
    drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-1", work=first)
    cut_at = git("rev-parse", INIT, cwd=repo)
    main_commit(repo, "moved.md", "moved\n")
    assert not is_ancestor(repo, "main", INIT) and not is_ancestor(repo, "main", P1)

    # t2-bench's patch edits the file main gained since the cut: it applies only on the refreshed branch.
    edit = "diff --git a/moved.md b/moved.md\n--- a/moved.md\n+++ b/moved.md\n@@ -1 +1 @@\n-moved\n+built on it\n"
    result, runner = drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-2", work=second, patches={"t2-bench": edit})

    (phase,) = result["phases"]
    assert phase["status"] == "complete" and result["quarantined"] == []
    assert len(rectify_builds(runner)) == 1
    assert phase["refreshed"].startswith(f"refreshed {P1} onto {INIT}: head "), "the reused phase took the new initiative tip"
    assert is_ancestor(repo, "main", INIT) and is_ancestor(repo, cut_at, INIT), "the parent was merged forward, not rebased"
    assert git("show", f"{INIT}:moved.md", cwd=repo) == "built on it"


def test_a_parent_that_conflicts_files_an_integrate_task_and_no_other_phase_builds_until_it_merges(repo, cart, tmp_path) -> None:  # noqa: F811
    store = _store()
    first, second = first_then()
    drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-1", work=first)
    before = git("rev-parse", INIT, cwd=repo)
    main_commit(repo, "t1-probe.txt", "main wrote this too\n")

    runner = Resolves(repo, {"t2-bench": new_file_patch("t2-bench.txt")})
    result, _ = drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-2", work=second, runner=runner)

    by = {p["phase"]: p for p in result["phases"]}
    assert by["p1-foundations"] == {**by["p1-foundations"], "status": "blocked", "reason": (
        f"phase p1-foundations waits: {INIT} is behind main, and merging main into it conflicts in t1-probe.txt; "
        f"integrate task {RECTIFY} resolves it first, so no phase builds on the old base"
    )}
    assert [c["task"] for c in rectify_builds(runner)] == [RECTIFY], "t2-bench did not build on the old base"
    row = next(r for r in store_queue.read(store.conn, INITIATIVE) if r["task_id"] == RECTIFY)
    assert row["phase"] == "integrate" and row["title"] == "Integrate with main: resolve the conflicts"
    assert "- `t1-probe.txt`" in row["body"]
    # The integrate task built on the conflicted merge, resolved it, and its phase merged into the initiative branch.
    assert by["integrate"]["status"] == "complete" and by["integrate"]["initiative_merge"]["status"] == "merged"
    assert is_ancestor(repo, before, INIT) and is_ancestor(repo, "main", INIT)
    assert git("show", f"{INIT}:t1-probe.txt", cwd=repo) == "ok"
    assert landing_store.get_record(store.conn, INITIATIVE)["phases"]["integrate"]["state"] == "merged"

    # The next run finds the branch holding its parent, and the waiting phase builds on it.
    result, runner = drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-3", work=second)
    (phase,) = result["phases"]
    assert phase["status"] == "complete" and [c["prompt"] for c in rectify_builds(runner) if "t2-bench" in c["prompt"]]
    assert is_ancestor(repo, "main", P1)


def test_a_conflict_while_its_integrate_task_is_still_open_files_no_second_one(repo, cart, tmp_path) -> None:  # noqa: F811
    store = _store()
    first, second = first_then()
    drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-1", work=first)
    main_commit(repo, "t1-probe.txt", "main wrote this too\n")
    # The integrate builder is not scripted, so the task stays open (quarantined) after this run.
    drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-2", work=second)
    filed = [r for r in store_queue.read(store.conn, INITIATIVE) if r["phase"] == "integrate"]
    assert [r["task_id"] for r in filed] == [RECTIFY]

    rows = {r["task_id"]: r for r in store_queue.read(store.conn, INITIATIVE)}
    again = {**second, "items": [*second["items"], {
        "id": RECTIFY, "phase": "integrate", "state": rows[RECTIFY]["state"], "needs": [], "surfaces": [],
        "title": rows[RECTIFY]["title"], "body": rows[RECTIFY]["body"],
    }]}
    result, _ = drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-3", work=again)
    assert [r["task_id"] for r in store_queue.read(store.conn, INITIATIVE) if r["phase"] == "integrate"] == [RECTIFY]
    assert f"integrate task {RECTIFY} resolves it first" in next(p for p in result["phases"] if p["phase"] == "p1-foundations")["reason"]


def test_behind_parent_names_the_conflict_and_the_task_that_resolves_it() -> None:
    assert epic.behind_parent("up_to_date", "", (), parent="main", branch="init/x", integrate=None) is None
    assert epic.behind_parent("merged", "", (), parent="main", branch="init/x", integrate=None) is None
    assert epic.behind_parent("conflict", "", ("a.py", "b.py"), parent="main", branch="init/x", integrate="integrate-rectify") == (
        "init/x is behind main, and merging main into it conflicts in a.py, b.py; integrate task integrate-rectify resolves "
        "it first, so no phase builds on the old base"
    )
    assert "no integrate task could be filed (cannot cut)" in epic.behind_parent(
        "conflict", "", ("a.py",), parent="main", branch="init/x", integrate=None, unfiled="cannot cut",
    )
    assert epic.behind_parent("error", "origin has diverged", (), parent="main", branch="init/x", integrate=None) == (
        "main was not merged into init/x: origin has diverged; no phase builds on the old base"
    )
    assert epic.behind_parent("busy", "lander-1 is moving the branch", (), parent="main", branch="init/x", integrate=None) is None


# ── review of #1198: a stacked initiative, a held branch lease, an integrate branch that will not take the tip ──


def _commit_on(repo: Path, branch: str, name: str, text: str) -> None:  # noqa: F811
    git("checkout", "-q", branch, cwd=repo)
    main_commit(repo, name, text)
    git("checkout", "-q", "main", cwd=repo)


def test_a_stacked_initiative_whose_lower_layer_landed_and_lost_its_branch_refreshes_onto_main_and_builds(repo, cart, tmp_path) -> None:  # noqa: F811
    """Regression: the record's parent was the lower initiative's branch. Once that landed and its branch was deleted,
    every run merged a name that was no commit, blocked every phase, and the initiative never assembled, so the lander's
    restack, which moves the parent down, never ran."""
    store = _store()
    lower, why = landing_ops.start_record(store.conn, repo, initiative="lower", branch="init/lower", parent="main",
                                          parent_ref="main", now="2026-11-17T09:00:00Z", epic="x")
    assert lower is not None, why
    _commit_on(repo, "init/lower", "lower.md", "lower\n")
    upper, why = landing_ops.start_record(store.conn, repo, initiative=INITIATIVE, branch=INIT, parent="init/lower",
                                          parent_ref="init/lower", now="2026-11-17T09:01:00Z", epic="x")
    assert upper is not None, why
    # The lower layer lands: its branch merges into main, its record reads landed, and its branch is deleted.
    git("merge", "-q", "--no-ff", "-m", "land lower", "init/lower", cwd=repo)
    landing_store.put_record(store.conn, {**landing_store.get_record(store.conn, "lower"), "state": "landed"})
    git("branch", "-D", "init/lower", cwd=repo)
    main_commit(repo, "moved.md", "moved\n")

    first, _ = first_then()
    result, runner = drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-1", work=first)

    (phase,) = result["phases"]
    assert phase["status"] == "complete", phase.get("reason")
    assert len(rectify_builds(runner)) == 1
    assert is_ancestor(repo, "main", INIT) and git("show", f"{INIT}:moved.md", cwd=repo) == "moved"
    assert landing_store.get_record(store.conn, INITIATIVE)["parent"] == "init/lower", "the lander's restack moves the record"


def test_a_branch_lease_another_worker_holds_is_retried_next_run_and_blocks_no_phase(repo, cart, tmp_path, capsys) -> None:  # noqa: F811
    store = _store()
    first, second = first_then()
    drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-1", work=first)
    main_commit(repo, "moved.md", "moved\n")
    assert store_lease.acquire(store.conn, landing_ops.branch_lease(INITIATIVE), "lander-1", datetime.now(UTC).isoformat(), 3600).ok
    capsys.readouterr()

    result, runner = drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-2", work=second)
    (phase,) = result["phases"]
    assert phase["status"] != "blocked" and len(rectify_builds(runner)) == 1
    assert "main not taken forward this run: lander-1 is moving the branch" in capsys.readouterr().out
    assert not is_ancestor(repo, "main", INIT)


def test_an_integrate_branch_that_will_not_take_the_initiative_tip_files_no_task(repo, cart, tmp_path) -> None:  # noqa: F811
    store = _store()
    first, second = first_then()
    drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-1", work=first)
    # A leftover integrate branch, from before p1 merged, wrote the same file p1 did.
    git("branch", INTEGRATE, git("rev-list", "--max-parents=0", "main", cwd=repo), cwd=repo)
    _commit_on(repo, INTEGRATE, "t1-probe.txt", "stale\n")
    stale = git("rev-parse", INTEGRATE, cwd=repo)
    main_commit(repo, "t1-probe.txt", "main wrote this too\n")

    result, runner = drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-2", work=second)
    reason = next(p for p in result["phases"] if p["phase"] == "p1-foundations")["reason"]
    assert f"no integrate task could be filed ({INTEGRATE} could not be brought up to {INIT}: conflict in t1-probe.txt)" in reason
    assert not [r for r in store_queue.read(store.conn, INITIATIVE) if r["phase"] == "integrate"]
    assert git("rev-parse", INTEGRATE, cwd=repo) == stale and rectify_builds(runner) == []


# ── the parent moves after the run began: a claimed phase takes it forward before its worktree opens ──

P2 = f"epic/{INITIATIVE}/p2-rollout"
PATCHES = {t: new_file_patch(f"{t}.txt") for t in ("t1-probe", "t2-bench", "t3-cutover")}


def with_origin(repo: Path, tmp_path: Path) -> Path:  # noqa: F811
    """A bare origin that already holds main, as a deployment's clone has."""
    bare = tmp_path / "origin.git"
    git("init", "-q", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    git("remote", "add", "origin", str(bare), cwd=repo)
    git("push", "-q", "origin", "main", cwd=repo)
    return bare


def lands_on_origin(bare: Path, scratch: Path, name: str, text: str):
    """What another initiative does: land a commit on origin's main, from a clone of its own."""

    def land() -> None:
        other = scratch / "other-clone"
        git("clone", "-q", str(bare), str(other), cwd=scratch)
        (other / name).write_text(text, encoding="utf-8")
        git("add", "-A", cwd=other)
        git("commit", "-qm", f"another initiative lands {name}", cwd=other)
        git("push", "-q", "origin", "main", cwd=other)

    return land


class ParentMoves(Resolves):
    """Scripted as `Resolves`, and while p1's t1-probe builds, `during` runs: the run is already under way."""

    def __init__(self, repo: Path, patches: dict[str, str], during) -> None:  # noqa: F811
        super().__init__(repo, patches)
        self.during = during
        self.moved = False

    def run(self, *, role, tier=None, hints=None, schema, prompt, context=(), thread=None, budget_usd=None, task=None,
            wait_if_paused=None):
        if role == "build" and task == "t1-probe" and not self.moved:
            self.moved = True
            self.during()
        return super().run(role=role, tier=tier, schema=schema, prompt=prompt, context=context, thread=thread,
                           budget_usd=budget_usd, task=task, wait_if_paused=wait_if_paused)


def test_a_phase_claimed_after_the_parent_moved_builds_on_a_base_that_holds_it(repo, cart, tmp_path) -> None:  # noqa: F811
    bare = with_origin(repo, tmp_path)
    runner = ParentMoves(repo, PATCHES, lands_on_origin(bare, tmp_path, "moved.md", "moved\n"))

    result, _ = drive(repo, cart, tmp_path, store=_store(), run_id=f"{INITIATIVE}-1", runner=runner)

    assert runner.moved and result["quarantined"] == []
    assert [p["status"] for p in result["phases"]] == ["complete", "complete"], [p.get("reason") for p in result["phases"]]
    assert not is_ancestor(repo, "origin/main", P1), "p1 was claimed before the parent moved"
    assert is_ancestor(repo, "origin/main", INIT) and is_ancestor(repo, "origin/main", P2)
    assert git("show", f"{P2}:moved.md", cwd=repo) == "moved"
    assert git("rev-list", "--merges", "-n", "1", INIT, cwd=repo), "the parent was merged forward, not rebased"


def test_a_phase_claimed_in_a_run_that_retries_a_failed_check_builds_on_a_base_that_holds_the_parent_fix(repo, cart, tmp_path) -> None:  # noqa: F811
    """A check failure quarantines the task; its retry is a later run's claim, the one path that reaches the take-forward."""
    bare = with_origin(repo, tmp_path)
    store = _store()
    broken = {**PATCHES, "t1-probe": new_file_patch("t1-probe.txt", "broken")}
    first, _ = drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-1", runner=Resolves(repo, broken))
    assert [q["id"] for q in first["quarantined"]] == ["t1-probe"]

    one = initiative()
    t1, t2, t3 = one["items"]
    retry = {**one, "items": [{**t1, "state": "ready"}, {**t2, "state": "approved", "merged": True}, t3]}
    runner = ParentMoves(repo, PATCHES, lands_on_origin(bare, tmp_path, "moved.md", "moved\n"))

    result, _ = drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-2", runner=runner, work=retry)

    assert runner.moved and result["quarantined"] == []
    assert [p["status"] for p in result["phases"]] == ["complete", "complete"], [p.get("reason") for p in result["phases"]]
    assert is_ancestor(repo, "origin/main", P2) and git("show", f"{P2}:moved.md", cwd=repo) == "moved"


def test_a_phase_claimed_after_the_parent_moved_into_a_conflict_is_held_and_files_the_integrate_task(repo, cart, tmp_path) -> None:  # noqa: F811
    bare = with_origin(repo, tmp_path)
    runner = ParentMoves(repo, PATCHES, lands_on_origin(bare, tmp_path, "t1-probe.txt", "main wrote this too\n"))
    store = _store()

    result, _ = drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-1", runner=runner)

    by = {p["phase"]: p for p in result["phases"]}
    assert by["p2-rollout"]["status"] == "blocked" and by["p2-rollout"]["reason"] == (
        f"phase p2-rollout waits: {INIT} is behind main, and merging main into it conflicts in t1-probe.txt; "
        f"integrate task {RECTIFY} resolves it first, so no phase builds on the old base"
    )
    assert result["quarantined"] == [] and git("rev-parse", "--verify", INTEGRATE, cwd=repo)
    assert not is_ancestor(repo, "origin/main", INIT) and git("show", f"{INIT}:t1-probe.txt", cwd=repo) == "ok", (
        "the conflicted merge left the initiative branch where it was"
    )
    assert not [c for c in rectify_builds(runner) if "t3-cutover" in c["prompt"]], "t3-cutover did not build on the old base"
    assert [r["task_id"] for r in store_queue.read(store.conn, INITIATIVE) if r["phase"] == "integrate"] == [RECTIFY]


def test_a_phase_claimed_when_origin_cannot_be_fetched_is_held_and_quarantines_nothing(repo, cart, tmp_path) -> None:  # noqa: F811
    bare = with_origin(repo, tmp_path)

    def origin_goes_away() -> None:
        git("config", "remote.origin.pushurl", str(bare), cwd=repo)  # pushes still land; only the fetch finds nothing
        git("remote", "set-url", "origin", str(tmp_path / "no-such-origin.git"), cwd=repo)

    runner = ParentMoves(repo, PATCHES, origin_goes_away)

    result, _ = drive(repo, cart, tmp_path, store=_store(), run_id=f"{INITIATIVE}-1", runner=runner)

    p2 = next(p for p in result["phases"] if p["phase"] == "p2-rollout")
    assert p2["status"] == "blocked" and result["quarantined"] == []
    assert p2["reason"].startswith("phase p2-rollout waits: git fetch origin failed, so main cannot be taken forward: ")
    assert p2["reason"].endswith("; no phase builds on the old base")


def test_fetch_failure_reason_names_the_parent_and_what_git_said_on_one_line() -> None:
    assert epic.fetch_failure_reason("main", "fatal: no repo\nfatal: could not read") == (
        "git fetch origin failed, so main cannot be taken forward: fatal: no repo fatal: could not read; "
        "no phase builds on the old base"
    )
