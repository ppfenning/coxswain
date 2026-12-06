"""Before a run builds, its initiative branch takes its parent forward, so no phase builds on an old base (H4.2).

Sixteen initiative branches were 18 to 51 commits behind `main`, six of them in conflict: the parent was resolved once,
when the branch was cut, and only the lander took it forward, at land time. Now each run merges the parent into the
initiative branch first. A reused phase branch then takes the initiative tip (`refresh_level`), and a new one is cut
from it. When the merge conflicts, the run files a rectify task in the `integrate` phase, on a branch holding the
conflicted merge, and every other phase waits until it has merged.

Every run here is a real `run_epic` on a real repository and one throwaway sqlite store; only the model is scripted.
"""

from __future__ import annotations

from collections.abc import Callable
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


def _commit_on_main(repo: Path, name: str, text: str) -> None:  # noqa: F811
    (repo / name).write_text(text, encoding="utf-8")
    git("add", "-A", cwd=repo)
    git("commit", "-qm", f"another initiative lands {name}", cwd=repo)


def _first_then(t2_state: str = "ready") -> tuple[dict, dict]:
    """The work of the first run (t1-probe alone) and of the next (t1-probe approved and merged, t2-bench `t2_state`)."""
    one = initiative(two_phases=False)
    t1, t2 = one["items"]
    return {**one, "items": [t1]}, {**one, "items": [{**t1, "state": "approved", "merged": True}, {**t2, "state": t2_state}]}


class Resolves(Runner):
    """Scripted as `Runner`, and the integrate task's builder resolves the conflict: it reads the conflicted file from
    its own tree, the `repo_dir` the run's view of it reads (`PhaseRunner`), and replaces it, markers and all, with `ok`.
    `rewrite` says what the file's new lines are, given the conflicted ones; `seen` keeps the lines it read."""

    def __init__(self, repo: Path, patches: dict[str, str], rewrite: Callable[[list[str]], list[str]] = lambda _: ["ok"]) -> None:  # noqa: F811
        super().__init__(patches)
        self.repo_dir = repo
        self.rewrite = rewrite
        self.resolution = ""
        self.seen: list[str] = []

    def run(self, *, role, tier=None, hints=None, schema, prompt, context=(), thread=None, budget_usd=None, task=None,
            wait_if_paused=None):
        if role == "build" and task == RECTIFY:
            with self.lock:
                self.calls.append({"role": role, "prompt": prompt, "task": task})
            lines = (Path(self.repo_dir) / "t1-probe.txt").read_text(encoding="utf-8").splitlines()
            self.seen = lines
            new = self.rewrite(lines)
            patch = (
                "diff --git a/t1-probe.txt b/t1-probe.txt\n--- a/t1-probe.txt\n+++ b/t1-probe.txt\n"
                f"@@ -1,{len(lines)} +1,{len(new)} @@\n" + "".join(f"-{line}\n" for line in lines)
                + "".join(f"+{line}\n" for line in new)
            )
            self.resolution = patch
            return {"patch": patch, "summary": "resolved", "files_touched": ["t1-probe.txt"], "commands_run": []}
        return super().run(role=role, tier=tier, schema=schema, prompt=prompt, context=context, thread=thread,
                           budget_usd=budget_usd, task=task)


def _builds(runner: Runner) -> list[dict]:
    return [c for c in runner.calls if c["role"] == "build"]


def test_a_run_on_a_branch_behind_its_parent_starts_from_the_refreshed_branch(repo, cart, tmp_path) -> None:  # noqa: F811
    store = _store()
    first, second = _first_then()
    drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-1", work=first)
    cut_at = git("rev-parse", INIT, cwd=repo)
    _commit_on_main(repo, "moved.md", "moved\n")
    assert not is_ancestor(repo, "main", INIT) and not is_ancestor(repo, "main", P1)

    # t2-bench's patch edits the file main gained since the cut: it applies only on the refreshed branch.
    edit = "diff --git a/moved.md b/moved.md\n--- a/moved.md\n+++ b/moved.md\n@@ -1 +1 @@\n-moved\n+built on it\n"
    result, runner = drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-2", work=second, patches={"t2-bench": edit})

    (phase,) = result["phases"]
    assert phase["status"] == "complete" and result["quarantined"] == []
    assert len(_builds(runner)) == 1
    assert phase["refreshed"].startswith(f"refreshed {P1} onto {INIT}: head "), "the reused phase took the new initiative tip"
    assert is_ancestor(repo, "main", INIT) and is_ancestor(repo, cut_at, INIT), "the parent was merged forward, not rebased"
    assert git("show", f"{INIT}:moved.md", cwd=repo) == "built on it"


def test_a_parent_that_conflicts_files_an_integrate_task_and_no_other_phase_builds_until_it_merges(repo, cart, tmp_path) -> None:  # noqa: F811
    store = _store()
    first, second = _first_then()
    drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-1", work=first)
    before = git("rev-parse", INIT, cwd=repo)
    _commit_on_main(repo, "t1-probe.txt", "main wrote this too\n")

    runner = Resolves(repo, {"t2-bench": new_file_patch("t2-bench.txt")})
    result, _ = drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-2", work=second, runner=runner)

    by = {p["phase"]: p for p in result["phases"]}
    assert by["p1-foundations"] == {**by["p1-foundations"], "status": "blocked", "reason": (
        f"phase p1-foundations waits: {INIT} is behind main, and merging main into it conflicts in t1-probe.txt; "
        f"integrate task {RECTIFY} resolves it first, so no phase builds on the old base"
    )}
    assert [c["task"] for c in _builds(runner)] == [RECTIFY], "t2-bench did not build on the old base"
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
    assert phase["status"] == "complete" and [c["prompt"] for c in _builds(runner) if "t2-bench" in c["prompt"]]
    assert is_ancestor(repo, "main", P1)


def _keeps_both_sides(lines: list[str]) -> list[str]:
    return [line for line in lines if not line.startswith(("<<<<<<<", "=======", ">>>>>>>"))]


def _accept_any_text(repo: Path) -> None:  # noqa: F811
    """The fixture's check wants every `.txt` to read `ok`, which a resolution keeping both sides cannot. Replace it with
    one that always passes, so the only thing between the integrate phase and the initiative branch is the marker scan."""
    (repo / "check.py").write_text('print("1 passed")\n', encoding="utf-8")
    git("add", "-A", cwd=repo)
    git("commit", "-qm", "the check accepts any text", cwd=repo)


def test_an_integrate_phase_that_keeps_both_sides_of_a_two_sided_conflict_merges(repo, cart, tmp_path) -> None:  # noqa: F811
    store = _store()
    first, second = _first_then()
    _accept_any_text(repo)
    drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-1", work=first)
    _commit_on_main(repo, "t1-probe.txt", "main wrote this too\n")

    runner = Resolves(repo, {"t2-bench": new_file_patch("t2-bench.txt")}, rewrite=_keeps_both_sides)
    result, _ = drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-2", work=second, runner=runner)

    by = {p["phase"]: p for p in result["phases"]}
    assert "+main wrote this too\n" in runner.resolution and "+ok\n" in runner.resolution, "the resolution patch keeps both sides"
    assert runner.seen[0].startswith("<<<<<<< ") and {"ok", "main wrote this too"} <= set(runner.seen), "read from its own tree"
    assert by["integrate"]["status"] == "complete" and by["integrate"]["initiative_merge"]["status"] == "merged", repr(by["integrate"])
    assert is_ancestor(repo, "main", INIT)
    assert sorted(git("show", f"{INIT}:t1-probe.txt", cwd=repo).splitlines()) == ["main wrote this too", "ok"]


def test_a_second_clone_builds_its_integrate_task_in_a_tree_holding_the_conflicted_merge_it_fetched(request, tmp_path) -> None:
    lander, cartridge = request.getfixturevalue("repo"), request.getfixturevalue("cart")  # the driver's fixtures
    store = _store()
    first, second = _first_then()
    _accept_any_text(lander)
    drive(lander, cartridge, tmp_path, store=store, run_id=f"{INITIATIVE}-1", work=first)
    _commit_on_main(lander, "t1-probe.txt", "main wrote this too\n")
    ours = git("show", f"{INIT}:t1-probe.txt", cwd=lander)
    # The lander's host commits the conflicted merge on the integrate branch, files the task, and origin holds it all.
    known, why = landing_ops.integrate_base(
        lander, initiative=INITIATIVE, integrate=INTEGRATE, branch=INIT, parent="main", parent_ref="main", paths=[],
    )
    assert (known, why) == (["t1-probe.txt"], "")
    task = {"id": RECTIFY, "phase": "integrate", "state": "ready", "needs": [], "surfaces": [],
            "title": "Integrate with main: resolve the conflicts", "body": landing_ops.rectify_body("main", "integrate", known, "")}
    store_queue.upsert(store.conn, {
        "kind": "task", "initiative": INITIATIVE, "task_id": RECTIFY, "phase": "integrate", "state": "ready", "needs": [],
        "surfaces": [], "title": task["title"], "body": task["body"],
        "extra": {"id": RECTIFY, "phase": "integrate", "conflict_paths": known}, "updated_by": "lander",
    })
    origin, builder = tmp_path / "origin.git", tmp_path / "builder"
    git("clone", "-q", "--bare", str(lander), str(origin), cwd=tmp_path)
    git("clone", "-q", str(origin), str(builder), cwd=tmp_path)
    assert INTEGRATE not in git("branch", "--list", INTEGRATE, cwd=builder), "the builder's clone has never seen the branch"

    runner = Resolves(builder, {"t2-bench": new_file_patch("t2-bench.txt")}, rewrite=_keeps_both_sides)
    result, _ = drive(builder, cartridge, tmp_path, store=store, run_id=f"{INITIATIVE}-2", work={**second, "items": [*second["items"], task]},
                      runner=runner)

    seen = "\n".join(runner.seen)
    assert seen.count("<<<<<<< ") == 1 and seen.count(">>>>>>> ") == 1, f"the builder's own tree holds the markers: {seen!r}"
    assert ours in seen and "main wrote this too" in seen, f"and both sides: {seen!r}"
    by = {p["phase"]: p for p in result["phases"]}
    assert by["integrate"]["status"] == "complete" and by["integrate"]["initiative_merge"]["status"] == "merged", repr(by["integrate"])
    assert sorted(git("show", f"{INIT}:t1-probe.txt", cwd=builder).splitlines()) == sorted([ours, "main wrote this too"])


def test_an_integrate_phase_that_leaves_the_markers_in_place_is_not_merged_and_names_the_lines(repo, cart, tmp_path) -> None:  # noqa: F811
    store = _store()
    first, second = _first_then()
    _accept_any_text(repo)
    drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-1", work=first)
    before = git("rev-parse", INIT, cwd=repo)
    _commit_on_main(repo, "t1-probe.txt", "main wrote this too\n")

    runner = Resolves(repo, {"t2-bench": new_file_patch("t2-bench.txt")}, rewrite=lambda lines: [*lines, "a line after the markers"])
    result, _ = drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-2", work=second, runner=runner)

    by = {p["phase"]: p for p in result["phases"]}
    integrate = by["integrate"]
    assert integrate["status"] == "partial" and integrate["totals"]["quarantined"] == 1, repr(integrate)
    assert "nothing was merged" in integrate["reason"] and not integrate.get("initiative_merge"), repr(integrate)
    assert git("rev-parse", INIT, cwd=repo) == before, "the initiative branch did not move"
    assert not is_ancestor(repo, INTEGRATE, INIT), "the phase stays unmerged on its branch"


def test_a_conflict_while_its_integrate_task_is_still_open_files_no_second_one(repo, cart, tmp_path) -> None:  # noqa: F811
    store = _store()
    first, second = _first_then()
    drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-1", work=first)
    _commit_on_main(repo, "t1-probe.txt", "main wrote this too\n")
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


def test_a_conflict_while_its_integrate_task_is_open_adds_the_paths_that_conflict_now_to_its_row(repo, cart, tmp_path) -> None:  # noqa: F811
    store = _store()
    first, second = _first_then()
    drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-1", work=first)
    _commit_on_main(repo, "t1-probe.txt", "main wrote this too\n")
    drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-2", work=second)  # files the task; its builder is not scripted
    row = next(r for r in store_queue.read(store.conn, INITIATIVE) if r["task_id"] == RECTIFY)
    assert landing_ops.conflict_paths([row]) == ["t1-probe.txt"]
    # The row as a lander filed it before it named any path.
    store_queue.upsert(store.conn, {
        "initiative": INITIATIVE, "task_id": RECTIFY, "extra": {"id": RECTIFY, "phase": "integrate"}, "updated_by": "lander",
    })
    assert landing_ops.conflict_paths([r for r in store_queue.read(store.conn, INITIATIVE) if r["task_id"] == RECTIFY]) == []

    again = {**second, "items": [*second["items"], {
        "id": RECTIFY, "phase": "integrate", "state": row["state"], "needs": [], "surfaces": [], "title": row["title"], "body": row["body"],
    }]}
    drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-3", work=again)

    rows = store_queue.read(store.conn, INITIATIVE)
    assert [r["task_id"] for r in rows if r["phase"] == "integrate"] == [RECTIFY], "no second task was filed"
    assert landing_ops.conflict_paths([r for r in rows if r["task_id"] == RECTIFY]) == ["t1-probe.txt"]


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
    _commit_on_main(repo, name, text)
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
    _commit_on_main(repo, "moved.md", "moved\n")

    first, _ = _first_then()
    result, runner = drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-1", work=first)

    (phase,) = result["phases"]
    assert phase["status"] == "complete", phase.get("reason")
    assert len(_builds(runner)) == 1
    assert is_ancestor(repo, "main", INIT) and git("show", f"{INIT}:moved.md", cwd=repo) == "moved"
    assert landing_store.get_record(store.conn, INITIATIVE)["parent"] == "init/lower", "the lander's restack moves the record"


def test_a_branch_lease_another_worker_holds_is_retried_next_run_and_blocks_no_phase(repo, cart, tmp_path, capsys) -> None:  # noqa: F811
    store = _store()
    first, second = _first_then()
    drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-1", work=first)
    _commit_on_main(repo, "moved.md", "moved\n")
    assert store_lease.acquire(store.conn, landing_ops.branch_lease(INITIATIVE), "lander-1", datetime.now(UTC).isoformat(), 3600).ok
    capsys.readouterr()

    result, runner = drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-2", work=second)
    (phase,) = result["phases"]
    assert phase["status"] != "blocked" and len(_builds(runner)) == 1
    assert "main not taken forward this run: lander-1 is moving the branch" in capsys.readouterr().out
    assert not is_ancestor(repo, "main", INIT)


def test_an_integrate_branch_that_will_not_take_the_initiative_tip_files_no_task(repo, cart, tmp_path) -> None:  # noqa: F811
    store = _store()
    first, second = _first_then()
    drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-1", work=first)
    # A leftover integrate branch, from before p1 merged, wrote the same file p1 did.
    git("branch", INTEGRATE, git("rev-list", "--max-parents=0", "main", cwd=repo), cwd=repo)
    _commit_on(repo, INTEGRATE, "t1-probe.txt", "stale\n")
    stale = git("rev-parse", INTEGRATE, cwd=repo)
    _commit_on_main(repo, "t1-probe.txt", "main wrote this too\n")

    result, runner = drive(repo, cart, tmp_path, store=store, run_id=f"{INITIATIVE}-2", work=second)
    reason = next(p for p in result["phases"] if p["phase"] == "p1-foundations")["reason"]
    assert f"no integrate task could be filed ({INTEGRATE} could not be brought up to {INIT}: conflict in t1-probe.txt)" in reason
    assert not [r for r in store_queue.read(store.conn, INITIATIVE) if r["phase"] == "integrate"]
    assert git("rev-parse", INTEGRATE, cwd=repo) == stale and _builds(runner) == []
