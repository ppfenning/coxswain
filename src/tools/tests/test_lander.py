"""The lander end to end: a real repo, a real store, a fake forge. No phase ever gets a pull request."""
from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from agent_tools import lander
from core import landing_record as lr
from harness import landing_git as lg
from harness import landing_ops as ops
from harness import landing_store as ls
from harness.store_dialect import connect
from harness.store_migrate import default_modules, migrate

ID = ("-c", "user.email=t@invalid", "-c", "user.name=t")


def run(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *ID, *args], capture_output=True, text=True, check=True).stdout.strip()


def commit(repo: Path, branch: str, name: str, text: str) -> str:
    if run(repo, "branch", "--show-current") == branch:
        (repo / name).write_text(text)
        run(repo, "add", "--all")
        run(repo, "commit", "-m", f"{branch}: {name}")
        return run(repo, "rev-parse", "HEAD")
    wt = repo.parent / f"wt-{branch.replace('/', '_')}"
    run(repo, "worktree", "add", str(wt), branch)
    try:
        (wt / name).write_text(text)
        run(wt, "add", "--all")
        run(wt, "commit", "-m", f"{branch}: {name}")
        return run(wt, "rev-parse", "HEAD")
    finally:
        run(repo, "worktree", "remove", "--force", str(wt))


class Forge:
    """A forge that records every call and really squash-merges, so `main` moves as it would."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.prs: dict[str, dict] = {}
        self.checks: tuple[str, str] = ("green", "all checks passed")
        self.ci = True  # whether the branch carries any CI workflow the forge could report
        self.origin: Path | None = None  # a bare repo the pushes really go to, when a test needs to clone it

    def has_ci(self, repo, ref):
        self.calls.append(("has_ci", ref))
        return self.ci

    def push(self, repo, branch):
        self.calls.append(("push", branch))
        if self.origin is None:
            return True, ""
        done = subprocess.run(["git", "-C", str(repo), *ID, "push", "-q", "origin", f"refs/heads/{branch}:refs/heads/{branch}"],
                              capture_output=True, text=True)
        return done.returncode == 0, done.stderr

    def find_open_prs(self, repo, branch):
        pr = self.prs.get(branch)
        return [pr["url"]] if pr and pr["state"] == "open" else []

    def open_pr(self, repo, title, body, *, head, base):
        url = f"https://forge.example/pull/{len(self.prs) + 1}"
        self.prs[head] = {"url": url, "state": "open", "title": title, "body": body, "base": base}
        self.calls.append(("pr_create", head, base, title))
        return True, url

    def pr_merged(self, repo, branch):
        return bool(self.prs.get(branch, {}).get("state") == "merged"), ""

    def mark_draft(self, repo, branch):
        self.calls.append(("draft", branch))
        self.prs[branch]["draft"] = True
        return True, ""

    def mark_ready(self, repo, branch):
        self.calls.append(("ready", branch))
        self.prs[branch]["draft"] = False
        return True, ""

    def update_pr(self, repo, title, body, *, head):
        self.calls.append(("pr_edit", head))
        self.prs[head].update(title=title, body=body)
        return True, ""

    def poll_checks(self, repo, *, ref, memo=None):
        self.calls.append(("poll_checks", ref))
        return (*self.checks, dict(memo or {}))

    def merge(self, repo, step):
        self.calls.append(("merge", step["branch"]))
        self.steps = [*getattr(self, "steps", []), dict(step)]
        self.person_merges(repo, step["branch"], squash=step.get("squash", True))
        return True, ""

    def person_merges(self, repo, branch, squash=True):
        """Merge the pull request into its own base, as the forge does, and leave the checkout on main."""
        base = self.prs[branch].get("base") or "main"
        run(repo, "checkout", "-q", base)
        if squash:
            run(repo, "merge", "--squash", branch)
            run(repo, "commit", "-m", f"squash {branch}")
        else:
            run(repo, "merge", "--no-ff", "-m", f"merge {branch}", branch)
        run(repo, "checkout", "-q", "main")
        self.prs[branch]["state"] = "merged"
        self.merges = [*getattr(self, "merges", []), (branch, base, "squash" if squash else "merge")]

    def retarget(self, repo, branch, base):
        self.calls.append(("retarget", branch, base))
        self.prs[branch]["base"] = base
        return True, ""

    def delete_branch(self, repo, branch):
        self.calls.append(("delete_remote", branch))
        return True, ""

    def kinds(self) -> list[str]:
        return [c[0] for c in self.calls]


class World:
    def __init__(self, tmp_path: Path, cartridge: dict | None = None, gate: str = "full") -> None:
        self.repo = tmp_path / "repo"
        self.repo.mkdir()
        run(self.repo, "init", "-b", "main")
        (self.repo / "base.txt").write_text("base\n")
        (self.repo / "shared.txt").write_text("one\ntwo\nthree\n")
        run(self.repo, "add", "--all")
        run(self.repo, "commit", "-m", "base")
        self.conn = connect(f"sqlite:///{tmp_path / 'store.db'}")
        migrate(self.conn, "2026-11-12T00:00:00Z", default_modules())
        self.forge = Forge()
        self.rows: dict[str, list[dict]] = {}
        self.cartridge = cartridge or {}
        self.gate = gate
        self.meta_of: dict[str, dict] = {}
        self.notes: list[tuple] = []
        self.rectified: list[tuple] = []
        self.conflict_paths: list[list[str]] = []
        self.splits: list[tuple] = []
        self.logged: list[str] = []
        self.clock = 0
        self.fail_mark_done = 0
        self.check_result: dict[str, tuple[bool, str]] = {}
        self.ports = lander.Ports(
            conn=self.conn, worker="lander-1", now=self.now, tasks=lambda i: [dict(r) for r in self.rows.get(i, [])],
            meta=self.meta, forge=self.forge, checks=self.checks, mark_merged=lambda i, t, tip: None,
            mark_done=self.mark_done, file_rectify=self.file_rectify, split_blocked=self.split,
            notify=lambda topic, payload: self.notes.append((topic, dict(payload))), log=self.logged.append,
        )

    def add_origin(self, tmp_path: Path) -> Path:
        """A bare repo as `origin`, so a push really lands and a fresh clone can read what was published."""
        origin = tmp_path / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
        run(self.repo, "remote", "add", "origin", str(origin))
        self.forge.origin = origin
        return origin

    def refuse_pushes_of(self, origin: Path, branch: str, message: str) -> Path:
        """Install a pre-receive hook on `origin` that refuses pushes of `branch` with `message`; returns the hook."""
        hook = origin / "hooks" / "pre-receive"
        hook.write_text(
            f'#!/bin/sh\nwhile read old new ref; do\n  if [ "$ref" = refs/heads/{branch} ]; then echo "{message}" >&2; exit 1; fi\ndone\n'
        )
        hook.chmod(0o755)
        return hook

    def now(self) -> str:
        self.clock += 1
        return f"2026-11-12T{10 + self.clock // 3600:02d}:{self.clock % 3600 // 60:02d}:{self.clock % 60:02d}Z"

    def meta(self, initiative: str) -> dict:
        own = {"id": initiative, "title": f"Title of {initiative}", **self.meta_of.get(initiative, {})}
        return {"initiative": own, "cartridge": self.cartridge, "gate": self.gate, "epic_issue": None}

    def checks(self, repo, tree, gate):
        return self.check_result.get(gate, (True, "ok"))

    def mark_done(self, initiative, task, pr):
        if self.fail_mark_done:
            self.fail_mark_done -= 1
            raise RuntimeError("the store went away")
        for row in self.rows[initiative]:
            if row["id"] == task:
                row["state"], row["pr"] = "done", pr
        return

    def file_rectify(self, initiative, phase, title, body, conflict_paths=()):
        task = f"{phase}-rectify-{len(self.rectified) + 1}"
        self.rectified.append((initiative, phase, title, body))
        self.conflict_paths.append(list(conflict_paths))
        self.rows[initiative].append({"id": task, "phase": phase, "state": "ready", "needs": [], "title": title})
        return task

    def split(self, initiative, phases):
        self.splits.append((initiative, list(phases)))
        self.rows[initiative] = [r for r in self.rows[initiative] if r["phase"] not in phases]
        return f"{initiative}-2"

    def start(self, initiative: str, tasks: list[dict], branch: str | None = None) -> dict:
        self.rows[initiative] = tasks
        record, why = ops.start_record(self.conn, self.repo, initiative=initiative, branch=branch or f"init/{initiative}",
                                       parent="main", parent_ref="main", now=self.now())
        assert why == "" and record is not None
        return record

    def build(self, initiative: str, phase: str, name: str | None = None, text: str | None = None) -> str:
        """What a build run leaves: the phase branch cut from the initiative tip, one commit, its tasks approved."""
        record = ls.get_record(self.conn, initiative)
        branch = ops.phase_branch(initiative, phase)
        if lg.rev(self.repo, f"refs/heads/{branch}") is None:
            run(self.repo, "branch", branch, record["branch"])
        tip = commit(self.repo, branch, name or f"{initiative}-{phase}.txt", text or f"{phase}\n")
        for row in self.rows[initiative]:
            if row["phase"] == phase and row["state"] in ("ready", "todo"):
                row["state"] = "approved"
        return tip

    def record(self, initiative: str) -> dict:
        return ls.get_record(self.conn, initiative)


def task(ident: str, phase: str, state: str = "ready", needs: tuple[str, ...] = ()) -> dict:
    return {"id": ident, "phase": phase, "state": state, "needs": list(needs), "title": f"Task {ident}"}


THREE_WAVES = lambda: [  # noqa: E731
    task("a", "p1"), task("b", "p2"), task("c", "p3", needs=("a", "b")), task("d", "p4", needs=("c",)),
]


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def test_four_phases_in_three_waves_give_exactly_one_pull_request_from_the_initiative_branch(world: World) -> None:
    world.start("i", THREE_WAVES())
    tips = {}
    for wave in (["p1", "p2"], ["p3"], ["p4"]):
        assert lr.placeable_phases(world.record("i"), world.rows["i"]) == wave, "a wave opens only when its parents merged"
        for phase in wave:
            tips[phase] = world.build("i", phase)
        lander.run_once(world.ports)
    creates = [c for c in world.forge.calls if c[0] == "pr_create"]
    assert creates == [("pr_create", "init/i", "main", "Title of i")]
    assert all("p1" not in str(c) and "epic/" not in str(c) for c in world.forge.calls if c[0] in ("pr_create", "push", "merge"))
    assert {c for c in world.forge.calls if c[0] == "push"} == {("push", "init/i")}, "only the initiative branch is pushed: at each phase merge, and at the pull request"
    assert {r["id"]: r["state"] for r in world.rows["i"]} == {"a": "done", "b": "done", "c": "done", "d": "done"}
    assert all(r["pr"] == "https://forge.example/pull/1" for r in world.rows["i"])
    record = world.record("i")
    assert record["state"] == "landed" and record["landed_pr"] == "https://forge.example/pull/1"
    assert [w["state"] for w in lr.wave_states(record, world.rows["i"])] == ["green", "green", "green"]
    assert run(world.repo, "ls-tree", "--name-only", "main").split() == [
        "base.txt", "i-p1.txt", "i-p2.txt", "i-p3.txt", "i-p4.txt", "shared.txt",
    ]
    assert run(world.repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/") == "main", "its branches are cleaned"
    body = world.forge.prs["init/i"]["body"]
    assert "### p1" in body and "Task d (`d`)" in body
    assert [i["state"] for i in ls.list_items(world.conn)] == ["done"] * 5


def test_a_wave_two_phase_is_cut_from_a_tip_that_holds_wave_one(world: World) -> None:
    world.start("i", [task("a", "p1"), task("c", "p3", needs=("a",))])
    p1_tip = world.build("i", "p1")
    lander.run_once(world.ports)
    world.build("i", "p3")
    assert lg.is_ancestor(world.repo, p1_tip, "epic/i/p3")


def test_a_land_that_dies_after_the_merge_finishes_cleanly_when_it_runs_again(world: World) -> None:
    world.start("i", [task("a", "p1"), task("b", "p1")])
    world.build("i", "p1")
    world.fail_mark_done = 1
    with pytest.raises(RuntimeError, match="the store went away"):
        lander.run_once(world.ports)
    assert world.forge.prs["init/i"]["state"] == "merged"
    assert world.record("i")["state"] == "pr_open", "the merge happened; the bookkeeping did not"
    world.clock += 4000  # the dead worker's claim lapses
    lander.run_once(world.ports)
    assert {r["state"] for r in world.rows["i"]} == {"done"}
    assert world.record("i")["state"] == "landed"
    assert world.forge.kinds().count("pr_create") == 1 and world.forge.kinds().count("merge") == 1
    lander.run_once(world.ports)
    assert world.forge.kinds().count("pr_create") == 1, "a third pass finds nothing to do"


def test_behind_a_person_gate_the_pull_request_opens_and_waits_and_nothing_merges(tmp_path: Path) -> None:
    world = World(tmp_path, gate="ticket")
    world.start("i", [task("a", "p1")])
    world.build("i", "p1")
    outcomes = lander.run_once(world.ports)
    assert outcomes[-1].status == "waiting" and lander.PERSON_GATE_NOTE in outcomes[-1].detail
    assert "merge" not in world.forge.kinds() and "poll_checks" not in world.forge.kinds()
    assert world.record("i")["state"] == "pr_open" and world.rows["i"][0]["state"] == "approved"
    lander.run_once(world.ports)
    assert world.forge.kinds().count("pr_create") == 1 and world.forge.kinds().count("push") == 2, "the phase merge, then the pull request"
    world.forge.person_merges(world.repo, "init/i")
    lander.run_once(world.ports)
    assert world.rows["i"][0]["state"] == "done" and world.record("i")["state"] == "landed"
    assert "merge" not in world.forge.kinds(), "the lander never merged: a person did"


def test_checks_still_running_leave_the_land_queued_and_red_checks_send_it_back(world: World) -> None:
    world.start("i", [task("a", "p1")])
    world.build("i", "p1")
    world.forge.checks = ("pending", "checks pending: test")
    assert lander.run_once(world.ports)[-1].status == "waiting"
    assert ls.get_item(world.conn, "initiative_land:i")["state"] == "queued"
    world.forge.checks = ("failed", "failing checks: test")
    out = lander.run_once(world.ports)[-1]
    assert out.status == "failed" and "checks failed" in out.detail
    assert world.rectified[-1][1] == lr.INTEGRATE_PHASE
    assert world.record("i")["state"] == "conflicted"
    assert "merge" not in world.forge.kinds()


def test_a_repo_with_no_ci_merges_on_the_gate_checks_without_waiting_for_the_forge(world: World) -> None:
    world.start("i", [task("a", "p1")])
    world.build("i", "p1")
    world.forge.ci = False
    world.forge.checks = ("pending", "no checks reported")  # what a forge with nothing to run says, for ever
    out = lander.run_once(world.ports)[-1]
    assert out.status == "done" and "poll_checks" not in world.forge.kinds()
    assert any("no CI" in event for event in out.events)
    assert world.forge.prs["init/i"]["state"] == "merged" and world.record("i")["state"] == "landed"


def test_a_repo_with_ci_still_waits_for_its_checks(world: World) -> None:
    world.start("i", [task("a", "p1")])
    world.build("i", "p1")
    world.forge.checks = ("pending", "checks pending: test")
    assert lander.run_once(world.ports)[-1].status == "waiting"
    assert "poll_checks" in world.forge.kinds() and "merge" not in world.forge.kinds()


def test_two_phases_editing_one_line_a_rectify_task_is_filed_built_and_the_phase_merges(world: World) -> None:
    world.start("i", [task("a", "p1"), task("b", "p2")])
    world.build("i", "p1", "shared.txt", "one\nTWO from p1\nthree\n")
    p2_work = world.build("i", "p2", "shared.txt", "one\nTWO from p2\nthree\n")
    outcomes = lander.run_once(world.ports)
    assert [o.status for o in outcomes] == ["done", "failed"]
    [(initiative, phase, title, body)] = world.rectified
    assert (initiative, phase) == ("i", "p2") and "resolve its merge with init/i" in title
    assert "`shared.txt`" in body and "do not rebuild" in body
    assert "<<<<<<<" in run(world.repo, "show", "epic/i/p2:shared.txt"), "the conflict is in the tree the task starts from"
    assert lg.is_ancestor(world.repo, p2_work, "epic/i/p2"), "the phase's approved work is still on its branch"
    assert lr.phase_states(world.record("i"), world.rows["i"])["p2"] == "conflicted"
    assert lr.placeable_phases(world.record("i"), world.rows["i"]) == ["p2"]
    world.build("i", "p2", "shared.txt", "one\nTWO from both\nthree\n")  # the stub builder's approved patch
    lander.run_once(world.ports)
    assert run(world.repo, "show", "main:shared.txt") == "one\nTWO from both\nthree"
    assert {r["state"] for r in world.rows["i"]} == {"done"}
    assert world.forge.kinds().count("pr_create") == 1


def test_red_level_checks_on_the_merged_tree_file_a_rectify_task_with_the_output(world: World) -> None:
    world.start("i", [task("a", "p1"), task("b", "p2")])
    world.build("i", "p1")
    world.build("i", "p2")
    world.check_result["level"] = (False, "tests/test_x.py::test_y FAILED")
    outcomes = lander.run_once(world.ports)
    assert [o.status for o in outcomes] == ["done", "failed"], "p1 holds the tip already; p2 joins p1's work and is checked"
    [(_, phase, title, body)] = world.rectified
    assert phase == "p2" and "checks fail once merged" in title and "test_y FAILED" in body
    assert lg.is_ancestor(world.repo, "init/i", "epic/i/p2"), "the rectify task builds on the merged tree"


def test_a_conflict_with_the_parent_goes_back_to_build_in_an_integrate_phase_and_then_lands(world: World) -> None:
    world.start("i", [task("a", "p1")])
    world.build("i", "p1", "shared.txt", "one\nTWO from the initiative\nthree\n")
    commit(world.repo, "main", "shared.txt", "one\nTWO from main\nthree\n")
    out = lander.run_once(world.ports)[-1]
    assert out.status == "failed" and "conflicted in shared.txt" in out.detail
    assert [c for c in world.forge.calls if c not in (("push", "init/i"), ("push", "epic/i/integrate"))] == [], \
        "nothing but the phase merge's push and the conflicted base's push reached the forge"
    [(_, phase, title, _body)] = world.rectified
    assert phase == "integrate" and title == "Integrate with main: resolve the conflicts"
    assert "<<<<<<<" in run(world.repo, "show", "epic/i/integrate:shared.txt")
    assert lr.initiative_state(world.record("i"), world.rows["i"]) == "conflicted"
    world.build("i", "integrate", "shared.txt", "one\nTWO from both\nthree\n")
    lander.run_once(world.ports)
    assert run(world.repo, "show", "main:shared.txt") == "one\nTWO from both\nthree"
    assert world.record("i")["state"] == "landed" and world.forge.kinds().count("pr_create") == 1


def _conflicting_land(world: World) -> lander.Outcome:
    world.start("i", [task("a", "p1")])
    world.build("i", "p1", "shared.txt", "one\nTWO from the initiative\nthree\n")
    commit(world.repo, "main", "shared.txt", "one\nTWO from main\nthree\n")
    return lander.run_once(world.ports)[-1]


def test_the_conflicted_integrate_branch_is_published_before_the_rectify_task_is_filed(tmp_path: Path) -> None:
    world = World(tmp_path)
    origin = world.add_origin(tmp_path)
    _conflicting_land(world)
    assert ("push", "epic/i/integrate") in world.forge.calls
    assert len(world.rectified) == 1
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", "--branch", "epic/i/integrate", str(origin), str(clone)], check=True)
    text = (clone / "shared.txt").read_text()
    assert "<<<<<<<" in text and ">>>>>>>" in text
    between = text.split("<<<<<<<", 1)[1].split(">>>>>>>", 1)[0]
    assert "TWO from the initiative" in between and "TWO from main" in between and "=======" in between


def test_a_refused_push_of_the_conflicted_branch_files_no_rectify_task_and_tells_the_chair(tmp_path: Path) -> None:
    world = World(tmp_path)
    origin = world.add_origin(tmp_path)
    world.refuse_pushes_of(origin, "epic/i/integrate", "protected branch")
    out = _conflicting_land(world)
    assert world.rectified == []
    [(topic, payload)] = world.notes
    assert topic == "needs_chair" and "origin refused epic/i/integrate" in payload["reason"] and "protected branch" in payload["reason"]
    assert any("origin refused" in line for line in out.events), "the outcome names the push failure"
    assert world.record("i")["state"] != "conflicted"
    heads = run(origin, "for-each-ref", "--format=%(refname)", "refs/heads")
    assert "refs/heads/init/i" in heads and "epic/i/integrate" not in heads, heads


def test_a_push_refused_on_one_tick_is_pushed_and_filed_on_the_next(tmp_path: Path) -> None:
    world = World(tmp_path)
    origin = world.add_origin(tmp_path)
    hook = world.refuse_pushes_of(origin, "epic/i/integrate", "flaky")
    _conflicting_land(world)
    assert world.rectified == []
    hook.unlink()
    lander.run_once(world.ports)
    assert len(world.rectified) == 1 and world.conflict_paths == [["shared.txt"]]
    assert world.forge.calls.count(("push", "epic/i/integrate")) == 2
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", "--branch", "epic/i/integrate", str(origin), str(clone)], check=True)
    assert "<<<<<<<" in (clone / "shared.txt").read_text()


def test_a_send_back_after_a_builder_pushed_its_resolution_leaves_origin_alone_and_files_the_task_for_the_known_paths(tmp_path: Path) -> None:
    world = World(tmp_path)
    origin = world.add_origin(tmp_path)
    _conflicting_land(world)
    builder = tmp_path / "builder"
    subprocess.run(["git", "clone", "-q", "--branch", "epic/i/integrate", str(origin), str(builder)], check=True)
    (builder / "shared.txt").write_text("one\nTWO from both\nthree\n")
    run(builder, "commit", "-q", "-am", "integrate: the resolution")
    run(builder, "push", "-q", "origin", "epic/i/integrate")
    pushed = run(origin, "rev-parse", "refs/heads/epic/i/integrate")
    world.notes.clear()
    filed = len(world.rectified)
    out = lander._send_back_initiative(world.ports, world.record("i"), "conflict", "conflicted in shared.txt", ["shared.txt"])
    assert world.notes == [] and not any("origin refused" in line for line in out), (world.notes, out)
    assert run(origin, "rev-parse", "refs/heads/epic/i/integrate") == pushed, "the builder's resolution on origin is untouched"
    # The send-back goes on to file the task for the known paths; the real `file_rectify` reuses the open one (this fake files anew).
    assert len(out) == 1 and "sent back to build: integrate task" in out[0], out
    assert len(world.rectified) == filed + 1 and world.conflict_paths[-1] == ["shared.txt"], world.conflict_paths


def test_an_integrate_branch_that_already_holds_the_parent_still_files_the_task_for_the_known_conflicted_paths(world: World) -> None:
    world.start("i", [task("a", "p1")])
    world.build("i", "p1", "shared.txt", "one\nTWO from the initiative\nthree\n")
    commit(world.repo, "main", "shared.txt", "one\nTWO from main\nthree\n")
    run(world.repo, "branch", "epic/i/integrate", "epic/i/p1")
    run(world.repo, "checkout", "-q", "epic/i/integrate")
    run(world.repo, "merge", "-q", "-X", "ours", "main")
    run(world.repo, "checkout", "-q", "main")
    lander.run_once(world.ports)
    assert len(world.rectified) == 1 and world.conflict_paths == [["shared.txt"]], "the take-forward's paths survive a base that holds the parent"
    assert world.notes == []


def test_a_gate_failure_files_its_task_and_pushes_no_conflict_base(world: World) -> None:
    world.start("i", [task("a", "p1")])
    world.build("i", "p1")
    world.check_result["ticket"] = (False, "tests/test_x.py::test_y FAILED")
    lander.run_once(world.ports)
    [(_, phase, title, body)] = world.rectified
    assert phase == "integrate" and title == "Integrate with main: the gate checks fail" and "test_y FAILED" in body
    assert ("push", "epic/i/integrate") not in world.forge.calls
    assert world.notes == [], "a clean bring-up tells the chair nothing"


def test_a_gate_failure_files_its_task_even_when_the_integrate_branch_cannot_be_brought_up(world: World) -> None:
    world.start("i", [task("a", "p1")])
    world.build("i", "p1")
    run(world.repo, "branch", "epic/i/integrate", "main")
    commit(world.repo, "epic/i/integrate", "i-p1.txt", "a different file of the same name\n")  # conflicts with the phase's
    world.check_result["ticket"] = (False, "tests/test_x.py::test_y FAILED")
    lander.run_once(world.ports)
    [(_, phase, title, _body)] = world.rectified
    assert phase == "integrate" and title == "Integrate with main: the gate checks fail"
    assert ("push", "epic/i/integrate") not in world.forge.calls
    [(topic, payload)] = world.notes
    assert topic == "needs_chair" and payload["reason"].startswith("epic/i/integrate could not be brought up"), world.notes


MARKED = "<<<<<<< ours\nmine\n=======\ntheirs\n>>>>>>> main\n"


def _integrate_world(world: World, text: str) -> None:
    """An initiative whose one `integrate` task carries `shared.txt` as its conflicted path, built with `text` in it."""
    from harness import store_queue

    world.start("i", [{"id": "integrate-rectify", "phase": "integrate", "state": "ready", "needs": [], "title": "t"}])
    store_queue.upsert(world.conn, {
        "kind": "task", "initiative": "i", "task_id": "integrate-rectify", "phase": "integrate", "state": "ready", "needs": [],
        "surfaces": [], "title": "t", "body": "b", "updated_at": "2026-12-04T00:00:00Z", "updated_by": "t",
        "extra": {"id": "integrate-rectify", "phase": "integrate", "conflict_paths": ["shared.txt"]},
    })
    world.build("i", "integrate", name="shared.txt", text=text)


def test_an_integrate_build_that_leaves_markers_is_not_merged_by_the_lander_and_names_the_lines(world: World) -> None:
    _integrate_world(world, MARKED)
    before = run(world.repo, "rev-parse", "init/i")
    outcomes = lander.run_once(world.ports)
    assert run(world.repo, "rev-parse", "init/i") == before, "the initiative branch did not move"
    assert any("shared.txt lines 1-5" in o.detail for o in outcomes), outcomes


def test_an_integrate_build_that_resolves_its_conflict_is_merged_by_the_lander(world: World) -> None:
    _integrate_world(world, "mine\ntheirs\n")
    lander.run_once(world.ports)
    assert run(world.repo, "show", "main:shared.txt") == "mine\ntheirs", "its one phase merged and the initiative landed"


def test_an_integrate_build_that_resolves_its_conflict_is_still_held_when_the_gate_checks_fail(world: World) -> None:
    _integrate_world(world, "mine\ntheirs\n")
    world.check_result.update(dict.fromkeys(("level", lander.PHASE_GATE), (False, "tests/test_x.py::test_y FAILED")))
    before = run(world.repo, "rev-parse", "init/i")
    outcomes = lander.run_once(world.ports)
    assert run(world.repo, "rev-parse", "init/i") == before, "the initiative branch did not move"
    assert any("test_y FAILED" in o.detail for o in outcomes), outcomes


@pytest.mark.parametrize(("paths", "expected"), [
    ((), "clear"),
    (("shared.txt",), "keep"),
    (None, "keep"),
])
def test_a_conflicted_record_is_cleared_only_when_the_fresh_merge_is_clean(
        paths: tuple[str, ...] | None, expected: str) -> None:
    assert lander.recheck_decision(paths) == expected


@pytest.mark.parametrize(("cause", "expected"), [
    ("conflict", True),
    (None, True),
    ("", True),
    ("checks", False),
])
def test_merge_caused_reads_a_missing_cause_as_the_parents_merge(cause: str | None, expected: bool) -> None:
    assert lander.merge_caused(cause) is expected


def _conflicted_world(world: World) -> None:
    world.start("i", [task("a", "p1")])
    world.build("i", "p1", "shared.txt", "one\nTWO from the initiative\nthree\n")
    commit(world.repo, "main", "shared.txt", "one\nTWO from main\nthree\n")
    assert lander.run_once(world.ports)[-1].status == "failed"
    assert world.record("i")["state"] == "conflicted" and len(world.rectified) == 1
    assert world.record("i")["conflict_cause"] == "conflict"


def test_a_record_that_still_conflicts_stays_conflicted_with_one_integrate_task(world: World) -> None:
    _conflicted_world(world)
    tip = run(world.repo, "rev-parse", "init/i")
    lander.run_once(world.ports)
    lander.run_once(world.ports)
    assert world.record("i")["state"] == "conflicted" and len(world.rectified) == 1
    assert run(world.repo, "rev-parse", "init/i") == tip, "the re-check moved no branch"


def test_a_conflicted_record_whose_parent_now_merges_cleanly_leaves_conflicted_in_one_pass(world: World) -> None:
    _conflicted_world(world)
    tip = run(world.repo, "rev-parse", "init/i")
    commit(world.repo, "main", "shared.txt", "one\ntwo\nthree\n")
    lander.run_once(world.ports)
    assert world.record("i")["state"] == "building"
    assert lr.initiative_state(world.record("i"), world.rows["i"]) != "conflicted"
    assert any("conflict is cleared" in line for line in world.logged)
    assert len(world.rectified) == 1 and run(world.repo, "rev-parse", "init/i") == tip
    assert run(world.repo, "worktree", "list").count("\n") == 0, "the scratch worktree was removed"


def test_a_record_sent_back_for_its_gate_checks_stays_conflicted_though_its_parent_merges_cleanly(world: World) -> None:
    world.start("i", [task("a", "p1")])
    world.build("i", "p1")
    world.forge.checks = ("failed", "failing checks: test")
    assert lander.run_once(world.ports)[-1].status == "failed"
    assert world.record("i")["state"] == "conflicted" and world.record("i")["conflict_cause"] == "checks"
    commit(world.repo, "main", "elsewhere.txt", "main moved, touching nothing of the initiative\n")
    lander.run_once(world.ports)
    assert world.record("i")["state"] == "conflicted"
    assert not any("conflict is cleared" in line for line in world.logged), world.logged
    assert [r["state"] for r in world.rows["i"] if r["phase"] == lr.INTEGRATE_PHASE] == ["ready"]
    assert len(world.rectified) == 1


def _aim_shape() -> list[dict]:
    """Three built phases in a chain, and a fourth whose one task is quarantined behind a human gate."""
    return [task("a", "p1"), task("b", "p2", needs=("a",)), task("c", "p3", needs=("b",)),
            task("gate", "p4", "quarantined", needs=("c",))]


def test_with_split_the_built_phases_land_and_the_blocked_phase_moves_to_a_follow_up(tmp_path: Path) -> None:
    world = World(tmp_path, cartridge={"landing_areas": {"on_blocked": "split"}})
    world.start("aim", _aim_shape())
    for phase in ("p1", "p2", "p3"):
        world.build("aim", phase)
        lander.run_once(world.ports)
    assert world.splits == [("aim", ["p4"])]
    assert {r["id"]: r["state"] for r in world.rows["aim"]} == {"a": "done", "b": "done", "c": "done"}
    assert world.record("aim")["state"] == "landed" and world.forge.kinds().count("pr_create") == 1


def test_with_hold_the_built_phases_merge_and_free_their_files_and_the_operator_is_told_once(world: World) -> None:
    world.start("aim", _aim_shape())
    for phase in ("p1", "p2", "p3"):
        world.build("aim", phase)
        lander.run_once(world.ports)
    lander.run_once(world.ports)
    states = lr.phase_states(world.record("aim"), world.rows["aim"])
    assert states == {"p1": "merged", "p2": "merged", "p3": "merged", "p4": "blocked"}
    assert lr.merged_tasks(world.record("aim"), world.rows["aim"]) == ["a", "b", "c"], "merged work holds no files"
    assert [n[0] for n in world.notes] == ["blocked"], "told once, not every pass"
    assert world.notes[0][1]["choices"][0].startswith("split")
    assert {c[0] for c in world.forge.calls} <= {"push"} and world.splits == [], "only the merged phases were pushed"


def test_with_split_a_quarantined_integrate_task_is_held_and_never_moved_to_a_follow_up(tmp_path: Path) -> None:
    """Regression (review of #1198): a run files `integrate-rectify` when the parent conflicts. Split would move it to a
    follow-up initiative, whose run meets the same conflict and files another, each cycle. It is held instead."""
    world = World(tmp_path, cartridge={"landing_areas": {"on_blocked": "split"}})
    world.start("i", [task("a", "p1"), task("integrate-rectify", lr.INTEGRATE_PHASE, "quarantined")])
    world.build("i", "p1")
    lander.run_once(world.ports)
    lander.sweep(world.ports)
    assert world.splits == []
    assert lr.phase_states(world.record("i"), world.rows["i"])["integrate"] == "blocked"
    assert "the integrate phase resolves this initiative's branch with its parent" in world.notes[-1][1]["reason"]


def test_split_is_refused_and_held_when_a_merged_phase_depends_on_the_blocked_one(tmp_path: Path) -> None:
    world = World(tmp_path, cartridge={"landing_areas": {"on_blocked": "split"}})
    world.start("i", [task("a", "p1"), task("b", "p2", needs=("a",))])
    world.build("i", "p1")
    lander.run_once(world.ports)
    world.build("i", "p2")
    lander.run_once(world.ports)
    world.rows["i"] = [task("a", "p1", "quarantined"), task("b", "p2", "approved", needs=("a",))]
    ls.put_record(world.conn, {**world.record("i"), "state": "building",
                               "phases": {"p2": world.record("i")["phases"]["p2"]}})
    lander.sweep(world.ports)
    assert world.splits == []
    assert "merged phase(s) p2 depend on blocked phase p1" in world.notes[-1][1]["reason"]


def test_a_second_initiative_waits_while_another_is_landing_on_the_same_parent(world: World) -> None:
    world.start("i", [task("a", "p1")])
    world.start("j", [task("x", "p1")])
    world.build("i", "p1")
    world.build("j", "p1")
    for name in ("i", "j"):
        lander.merge_phase(world.ports, name, "p1")
    assert ls.claim(world.conn, "initiative_land:i", "lander-other", now=world.now(), lease_until="2026-11-12T23:00:00Z")
    out = lander.land_initiative(world.ports, "j")
    assert (out.status, out.detail) == ("waiting", "i is landing on main first")
    assert ls.get_item(world.conn, "initiative_land:j")["state"] == "queued"


def test_the_sweep_queues_what_an_event_missed_and_does_no_work_itself(world: World) -> None:
    world.start("i", [task("a", "p1")])
    tip = world.build("i", "p1")
    events = lander.sweep(world.ports)
    assert events == ["sweep: queued phase p1 of i"]
    assert ls.get_item(world.conn, "phase_merge:i:p1")["state"] == "queued"
    assert not lg.is_ancestor(world.repo, tip, "init/i"), "the sweep merged nothing"
    assert lander.sweep(world.ports) == [], "queued once"


def test_the_caps_are_separate_a_full_land_cap_does_not_delay_a_phase_merge(world: World) -> None:
    world.start("i", [task("a", "p1"), task("b", "p2")])
    world.build("i", "p1")
    world.build("i", "p2")
    outcomes = lander.run_once(world.ports, phase_cap=1, land_cap=0)
    assert [(o.item, o.status) for o in outcomes] == [("phase_merge:i:p1", "done")]
    outcomes = lander.run_once(world.ports, phase_cap=2, land_cap=0)
    assert [(o.item, o.status) for o in outcomes] == [("phase_merge:i:p2", "done")]
    assert {c[0] for c in world.forge.calls} <= {"push"} and ls.get_item(world.conn, "initiative_land:i")["state"] == "queued"


def test_phase_merges_left_waiting_do_not_use_the_cap_so_later_ones_still_get_their_turn(world: World, monkeypatch) -> None:
    for name in ("stuck-1", "stuck-2", "free"):
        world.start(name, [task(f"{name}-a", "p1")])
        world.build(name, "p1")
    real = lander.perform
    monkeypatch.setattr(
        lander, "perform",
        lambda ports, item: lander.Outcome("waiting", str(item["id"]), "diverged from origin") if str(item["initiative"]).startswith("stuck")
        else real(ports, item),
    )
    outcomes = lander.run_once(world.ports, phase_cap=2, land_cap=0)
    done = [o.item for o in outcomes if o.status == "done"]
    assert done == ["phase_merge:free:p1"], "the two waiting items ahead of it did not use the cap"
    assert [o.status for o in outcomes].count("waiting") == 2
    assert ls.get_item(world.conn, "phase_merge:stuck-1:p1")["state"] == "queued", "a waiting item stays queued"


def test_the_phase_cap_still_bounds_the_merges_done_in_one_pass(world: World) -> None:
    for name in ("i", "j", "k"):
        world.start(name, [task(f"{name}-a", "p1")])
        world.build(name, "p1")
    outcomes = lander.run_once(world.ports, phase_cap=2, land_cap=0)
    assert [o.status for o in outcomes] == ["done", "done"]
    assert lander.run_once(world.ports, phase_cap=0, land_cap=0) == []


# -- the work setup's contract, part two: what reaches the forge ----------------------------------------------------

WORK = {"landing_areas": {"land_at": "ticket", "target_branch": "main",
                          "initiative_pr": {"branch": "{kind}/{issue}-{name}", "kinds": {"main": "fix", "develop": "feature"},
                                            "reference": "Closes #{issue}"}}}


@pytest.mark.parametrize("phases", [["p1"], ["p1", "p2", "p3"]])
def test_work_contract_one_pull_request_per_initiative_nothing_per_phase_and_no_merge_without_the_gate(tmp_path: Path, phases) -> None:
    world = World(tmp_path, cartridge=WORK, gate="ticket")
    for number, name in ((412, "export-csv"), (413, "import-csv")):  # two initiatives of one epic
        world.meta_of[name] = {"issue": str(number), "epic": "csv"}
        rows = [task(f"{name}-{p}", p, needs=((f"{name}-{phases[i - 1]}",) if i else ())) for i, p in enumerate(phases)]
        world.start(name, rows, branch=f"fix/{number}-{name}")
        for phase in phases:
            world.build(name, phase)
            lander.run_once(world.ports)
    creates = [c for c in world.forge.calls if c[0] == "pr_create"]
    assert [c[1] for c in creates] == ["fix/412-export-csv", "fix/413-import-csv"], "exactly one pull request per initiative"
    assert all(c[2] == "main" for c in creates)
    for call in world.forge.calls:
        assert call[0] in ("pr_create", "push"), f"unexpected forge call {call}"
        assert not any(p in str(call[1:]) for p in ("epic/", *phases)), f"a phase reached the forge: {call}"
    assert sorted({c[1] for c in world.forge.calls if c[0] == "push"}) == ["fix/412-export-csv", "fix/413-import-csv"]
    assert "Closes #412" in world.forge.prs["fix/412-export-csv"]["body"]
    assert "merge" not in world.forge.kinds(), "the merge waits for a person"
    assert all(r["state"] == "approved" for name in ("export-csv", "import-csv") for r in world.rows[name])
    assert {world.record(n)["state"] for n in ("export-csv", "import-csv")} == {"pr_open"}


def test_cleanup_after_a_land_keeps_a_phase_branch_that_holds_work_the_landed_branch_does_not(world: World) -> None:
    """A blocked phase's approved work, or a build that finished after the land: never deleted with the rest."""
    world.start("i", [task("a", "p1")])
    world.build("i", "p1")
    run(world.repo, "branch", "epic/i/p9", "init/i")
    unlanded = commit(world.repo, "epic/i/p9", "later.txt", "built after the land was queued\n")
    lander.run_once(world.ports)
    assert world.record("i")["state"] == "landed"
    assert run(world.repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/").split() == ["epic/i/p9", "main"]
    assert run(world.repo, "rev-parse", "epic/i/p9") == unlanded
    assert "i: kept epic/i/p9: not in what landed" in world.logged
    assert ("delete_remote", "epic/i/p9") not in world.forge.calls


def test_an_item_that_has_waited_past_the_limit_raises_the_alarm_once_and_a_person_gate_never_does(world: World) -> None:
    """Approved work that is waiting and not moving is told to the chair with its age and its last error."""
    world.start("i", [task("a", "p1"), task("b", "p2", needs=("a",))])
    world.build("i", "p1")
    ls.enqueue(world.conn, ls.PHASE_MERGE, "i", phase="p1", repo=str(world.repo), now="2026-11-12T08:00:00Z", reason="phase built")
    ls.enqueue(world.conn, ls.INITIATIVE_LAND, "j", repo=str(world.repo), parent="main", now="2026-11-12T08:00:00Z")
    waiting_on_a_person = {**ls.get_item(world.conn, "initiative_land:j"), "last_error": f"{lander.PERSON_GATE_NOTE}: https://forge.example/pull/9"}
    old = lander.stale_items([ls.get_item(world.conn, "phase_merge:i:p1"), waiting_on_a_person], "2026-11-12T10:00:00Z")
    assert [i["id"] for i in old] == ["phase_merge:i:p1"]
    assert lander.stale_items(ls.list_items(world.conn), "2026-11-12T08:30:00Z") == [], "half an hour is not a stall"

    world.clock = 4 * 3600  # the lander was down for hours
    first = lander.queue_alarm(world.ports)
    assert first == ["alarm: phase_merge:i:p1 has waited since 2026-11-12T08:00:00Z (queued, 0 attempt(s))"]
    assert world.notes == [("stalled", {"initiative": "i", "phase": "p1", "reason": first[0].removeprefix("alarm: ")})]
    assert lander.queue_alarm(world.ports) == [] and len(world.notes) == 1, "told once for one queueing"


def test_an_epic_stack_gives_one_pull_request_per_initiative_with_the_stack_bases_and_retargets_without_a_rebase(tmp_path: Path) -> None:
    """A, B (needs A) and C in one stacked epic: A and C base on the epic branch, B on A's branch. Landing A moves B
    down onto the epic branch by retargeting its pull request and merging forward; when all three have landed the
    epic branch gets its one pull request to main."""
    world = World(tmp_path)
    run(world.repo, "branch", "epic-x", "main")
    stack = {"epic_stack": True, "epic_branch": "epic-x", "epic_parent": "main", "epic_title": "Epic X"}
    real_meta = world.ports.meta
    world.ports.meta = lambda initiative: {**real_meta(initiative), **stack}

    def start(initiative: str, parent: str) -> None:
        world.rows[initiative] = [task(f"{initiative}-t", "p1")]
        record, why = ops.start_record(world.conn, world.repo, initiative=initiative, branch=f"init/{initiative}",
                                       parent=parent, parent_ref=parent, now=world.now(), epic="x")
        assert record is not None, why
        world.build(initiative, "p1")
        assert lander.merge_phase(world.ports, initiative, "p1").status == "done"

    start("a", "epic-x")
    start("c", "epic-x")
    start("b", "init/a")  # the launcher chose A's branch: `core.landing.stack_parent`
    b_tip_before = run(world.repo, "rev-parse", "init/b")

    assert lander.land_initiative(world.ports, "b").detail.endswith("is stacked on a, which has not landed")
    assert world.forge.prs["init/b"]["base"] == "init/a" and world.forge.prs["init/b"]["state"] == "open"
    assert lander.land_initiative(world.ports, "a").status == "done"
    assert lander.land_initiative(world.ports, "c").status == "done"
    landed_b = lander.land_initiative(world.ports, "b")

    assert landed_b.status == "done"
    creates = [c[1:3] for c in world.forge.calls if c[0] == "pr_create"]
    assert creates == [("init/b", "init/a"), ("init/a", "epic-x"), ("init/c", "epic-x")], "one pull request per initiative, never per phase"
    assert ("retarget", "init/b", "epic-x") in world.forge.calls
    assert world.forge.merges == [("init/a", "epic-x", "merge"), ("init/c", "epic-x", "merge"), ("init/b", "epic-x", "merge")], (
        "merge commits into the epic branch"
    )
    assert world.record("b")["parent"] == "epic-x"
    assert "b: a landed; its parent is now epic-x" in landed_b.events
    assert lg.is_ancestor(world.repo, b_tip_before, "epic-x"), "B was merged forward, never rebased: its commits are the same"
    assert run(world.repo, "ls-tree", "--name-only", "epic-x").split() == ["a-p1.txt", "b-p1.txt", "base.txt", "c-p1.txt", "shared.txt"]
    assert "a-p1.txt" not in run(world.repo, "ls-tree", "--name-only", "main"), "nothing reaches main until the epic lands"

    events = lander.land_epics(world.ports)
    assert any(e.startswith("epic x: every initiative has landed; opened ") for e in events)
    assert [c[1:3] for c in world.forge.calls if c[0] == "pr_create"][-1] == ("epic-x", "main")
    assert ls.get_record(world.conn, "epic:x")["state"] == "pr_open"
    assert not any(e.startswith("epic x") for e in lander.land_epics(world.ports)), "opened once"


def test_without_epic_stack_an_initiative_squashes_onto_its_parent_and_no_epic_pull_request_is_opened(world: World) -> None:
    world.rows["a"] = [task("a-t", "p1")]
    ops.start_record(world.conn, world.repo, initiative="a", branch="init/a", parent="main", parent_ref="main", now=world.now(), epic="x")
    world.build("a", "p1")
    lander.run_once(world.ports)
    assert world.forge.merges == [("init/a", "main", "squash")]
    assert lander.land_epics(world.ports) == [] and ls.get_record(world.conn, "epic:x") is None


def _assembled(world: World, initiative: str, file: str, text: str = "x\n") -> None:
    """One built and merged phase: the initiative is assembled and queued to land on main."""
    world.start(initiative, [task(f"{initiative}-t", "p1")])
    world.build(initiative, "p1", file, text)
    assert lander.merge_phase(world.ports, initiative, "p1").status == "done"


def test_lands_on_one_parent_are_grouped_only_when_they_change_no_file_in_common() -> None:
    def item(ident: str, repo: str = "r", parent: str = "main") -> dict:
        return {"id": ident, "repo": repo, "parent": parent}

    paths = {"a": frozenset({"x.py"}), "b": frozenset({"y.py"}), "c": frozenset({"x.py", "z.py"}), "d": frozenset({"w.py"}), "e": None}
    items = [item("a"), item("b"), item("c"), item("d", parent="develop"), item("e")]
    groups = [[i["id"] for i in g] for g in lander.disjoint_batches(items, paths, 4)]
    assert groups == [["a", "b"], ["c"], ["d"], ["e"]], "c overlaps a; d has another parent; e's files are not known"
    assert [[i["id"] for i in g] for g in lander.disjoint_batches(items, paths, 1)] == [["a"], ["b"], ["c"], ["d"], ["e"]]
    assert [len(g) for g in lander.disjoint_batches([item("a"), item("b"), item("d")], paths, 2)] == [2, 1], "a batch has a size"


def test_disjoint_initiatives_land_together_each_through_its_own_pull_request_with_one_check_of_the_batch(world: World) -> None:
    _assembled(world, "a", "a.txt")
    _assembled(world, "b", "b.txt")
    _assembled(world, "c", "a.txt", "c also writes a.txt\n")
    gate_runs: list[str] = []
    real = world.ports.checks
    world.ports.checks = lambda repo, tree, gate: (gate_runs.append(gate), real(repo, tree, gate))[1]
    world.forge.calls.clear()  # the phase merges' own pushes: what follows is the land's

    outcomes = lander.run_once(world.ports, land_cap=1, land_batch_size=4)

    creates = [c[1:3] for c in world.forge.calls if c[0] == "pr_create"]
    assert creates == [("init/a", "main"), ("init/b", "main")], "one pull request each; c overlaps a and waits its turn"
    assert world.forge.merges == [("init/a", "main", "squash"), ("init/b", "main", "squash")]
    assert [c for c in world.forge.calls if c[0] == "push"] == [("push", "init/a"), ("push", "init/b")], "b was not refreshed again after a merged"
    assert gate_runs.count("ticket") == 3, "each member on its own, then the two together, once"
    assert world.record("a")["state"] == world.record("b")["state"] == "landed"
    assert world.record("c")["state"] == "assembled", "the land cap counts the batch as one"
    assert "batch on main: a, b change no file in common and pass together" in world.logged
    assert sorted(run(world.repo, "ls-tree", "--name-only", "main").split()) == ["a.txt", "b.txt", "base.txt", "shared.txt"]
    assert {o.item: o.status for o in outcomes if o.item.startswith("initiative_land")} == {
        "initiative_land:a": "done", "initiative_land:b": "done",
    }


def test_a_batch_that_does_not_pass_together_lands_only_its_first_member(world: World) -> None:
    _assembled(world, "a", "a.txt")
    _assembled(world, "b", "b.txt")
    calls = {"n": 0}

    def checks(repo, tree, gate):
        calls["n"] += gate == "ticket"
        together = (Path(tree) / "a.txt").exists() and (Path(tree) / "b.txt").exists()
        return (False, "tests/test_both.py::test_a_and_b failed") if together else (True, "ok")

    world.ports.checks = checks
    lander.run_once(world.ports, land_cap=1, land_batch_size=4)

    assert world.forge.merges == [("init/a", "main", "squash")]
    assert world.record("a")["state"] == "landed" and world.record("b")["state"] == "pr_open"
    assert any(line.startswith("batch of 2 on main does not pass together (tests/test_both.py::test_a_and_b failed)") for line in world.logged)


def test_with_the_default_batch_size_lands_stay_one_at_a_time(world: World) -> None:
    _assembled(world, "a", "a.txt")
    _assembled(world, "b", "b.txt")
    lander.run_once(world.ports)
    assert world.forge.merges == [("init/a", "main", "squash")] and world.record("b")["state"] == "assembled"


NOW = "2026-12-04T08:00:00Z"


def _claimed(initiative: str, claimed_at: str, by: str = "lander:host-a:11") -> dict[str, str]:
    return {"id": f"initiative_land:{initiative}", "kind": ls.INITIATIVE_LAND, "initiative": initiative, "repo": "app",
            "parent": "main", "claimed_at": claimed_at, "claimed_by": by, "lease_until": "2026-12-04T09:00:00Z"}


def LIVE(by: str) -> bool:
    return by == "lander:host-a:11"


def test_a_held_claim_never_goes_first_so_the_live_unheld_one_does() -> None:
    held, live, mine = _claimed("held", "2026-12-04T05:00:00Z"), _claimed("live", "2026-12-04T06:00:00Z"), _claimed("mine", "2026-12-04T07:00:00Z")
    assert lander.first_land_on_parent([held, live, mine], {"held"}, LIVE, mine, NOW) == "live"


def test_a_claim_whose_claimant_is_not_live_never_goes_first_and_is_listed_for_release() -> None:
    dead, live, mine = _claimed("dead", "2026-12-04T05:00:00Z", "lander:host-a:12"), _claimed("live", "2026-12-04T06:00:00Z"), _claimed("mine", "2026-12-04T07:00:00Z")
    assert lander.first_land_on_parent([dead, live, mine], set(), LIVE, mine, NOW) == "live"
    assert lander.first_land_on_parent([dead, mine], set(), LIVE, mine, NOW) is None
    assert lander.dead_claims([dead, live, mine], LIVE, "lander:host-a:99") == [dead]
    assert lander.dead_claims([dead, live, mine], LIVE, "lander:host-a:12") == []  # the caller's own claim is left alone


def test_the_lane_pass_returns_a_dead_claimed_land_to_queued_and_a_live_one_stays_claimed(world: World) -> None:
    lease = "2026-11-12T23:00:00Z"
    for name in ("dead", "alive"):
        ls.enqueue(world.conn, ls.INITIATIVE_LAND, name, repo=str(world.repo), parent="main", now="2026-11-12T08:00:00Z")
    assert ls.claim(world.conn, "initiative_land:dead", "lander:host-a:12", now=world.now(), lease_until=lease)
    assert ls.claim(world.conn, "initiative_land:alive", "lander:host-a:11", now=world.now(), lease_until=lease)
    ports = replace(world.ports, worker_alive=lambda by: by != "lander:host-a:12")

    lines = lander.release_dead_claims(ports, {"dead", "alive"})

    assert lines == ["initiative_land:dead: released its claim: lander:host-a:12 is no longer running"]
    dead, alive = ls.get_item(world.conn, "initiative_land:dead"), ls.get_item(world.conn, "initiative_land:alive")
    assert (dead["state"], dead["claimed_by"]) == ("queued", "")
    assert (alive["state"], alive["claimed_by"]) == ("claimed", "lander:host-a:11")


def test_an_operator_hold_reads_its_reason_from_the_initiative_frontmatter() -> None:
    assert lander._operator_hold({"initiative": {"held": "true", "hold_reason": "by pat"}}) == "by pat"
    assert lander._operator_hold({"initiative": {"held": True}}) == "held by the operator"
    assert lander._operator_hold({"initiative": {}}) is None


def test_an_operator_held_land_stops_at_waiting_and_opens_no_pull_request(world: World) -> None:
    _assembled(world, "a", "a.txt")
    world.meta_of["a"] = {"held": "true", "hold_reason": "look at the failure"}
    world.forge.calls.clear()  # the phase merge's own push: what follows is the land's

    lander.run_once(world.ports)

    assert world.forge.calls == []
    assert world.record("a")["state"] == "assembled"
    item = ls.get_item(world.conn, "initiative_land:a")
    assert (item["state"], item["claimed_by"]) == ("queued", "")
    assert item["last_error"] == "a is held: look at the failure"


def test_an_operator_held_claim_does_not_send_a_live_earlier_one_to_wait_behind_it(world: World) -> None:
    for name in ("held", "live", "mine"):
        ls.enqueue(world.conn, ls.INITIATIVE_LAND, name, repo=str(world.repo), parent="main", now="2026-11-12T08:00:00Z")
    lease = "2026-11-12T23:00:00Z"
    for name, when in (("held", "2026-11-12T09:00:00Z"), ("live", "2026-11-12T09:30:00Z"), ("mine", "2026-11-12T09:45:00Z")):
        assert ls.claim(world.conn, f"initiative_land:{name}", "lander-2", now=when, lease_until=lease)
    world.meta_of["held"] = {"held": True}
    mine = ls.get_item(world.conn, "initiative_land:mine")

    assert lander._other_land_on_parent(world.ports, mine) == "live"
    assert lander._other_land_on_parent(world.ports, ls.get_item(world.conn, "initiative_land:live")) is None


MERGE_P2 = {"id": "phase_merge:ship:p2", "kind": "phase_merge", "initiative": "ship", "phase": "p2"}


def test_a_phase_merge_whose_every_task_is_dropped_is_dead() -> None:
    tasks = [{"id": "t1", "phase": "p1", "state": "approved"}, {"id": "t2", "phase": "p2", "state": "dropped"},
             {"id": "t3", "phase": "p2", "state": "dropped"}]
    assert lander.dead_phase(MERGE_P2, tasks) is True


def test_a_phase_merge_with_one_live_task_is_not_dead() -> None:
    tasks = [{"id": "t2", "phase": "p2", "state": "dropped"}, {"id": "t3", "phase": "p2", "state": "approved"}]
    assert lander.dead_phase(MERGE_P2, tasks) is False


def test_a_phase_merge_whose_phase_has_no_tasks_is_not_dead() -> None:
    assert lander.dead_phase(MERGE_P2, [{"id": "t1", "phase": "p1", "state": "dropped"}]) is False


def test_an_initiative_land_is_never_a_dead_phase() -> None:
    land = {"id": "initiative_land:ship", "kind": "initiative_land", "initiative": "ship", "phase": ""}
    assert lander.dead_phase(land, [{"id": "t1", "phase": "", "state": "dropped"}]) is False
