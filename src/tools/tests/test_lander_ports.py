"""The lander's real ports over a temporary workspace: work files, a sqlite store, a bare origin. Never a live one."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent_tools import lander, lander_ports
from core import landing_record as lr
from harness import landing_ops, store_work_state

ID = ("-c", "user.email=t@invalid", "-c", "user.name=t")
NOW = "2026-11-12T10:00:00+00:00"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *ID, *args], capture_output=True, text=True, check=True).stdout.strip()


def write(path: Path, front: dict, body: str = "body\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"{k}: [{', '.join(v)}]" if isinstance(v, list) else f"{k}: {v}" for k, v in front.items()]
    path.write_text("---\n" + "\n".join(lines) + "\n---\n" + body, encoding="utf-8")


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    """A workspace with one initiative of two phases, its repo, and a store that knows one task's newer state."""
    root = tmp_path / "ws"
    (root / "runs").mkdir(parents=True)
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "base.txt").write_text("base\n")
    git(repo, "add", "--all")
    git(repo, "commit", "-qm", "base")
    write(root / "work" / "demo" / "initiative.md", {"id": "demo", "title": "Demo title", "repo": str(repo), "issue": 41})
    write(root / "work" / "demo" / "p1" / "a.md", {"id": "a", "title": "Task A", "state": "approved", "needs": []})
    write(root / "work" / "demo" / "p2" / "b.md", {"id": "b", "title": "Task B", "state": "ready", "needs": ["a"]})
    return root


@pytest.fixture
def ports(ws: Path):
    made = lander_ports.build(ws, {"workspace_dir": str(ws)}, worker="lander-test", forge_module=object())
    try:
        yield made
    finally:
        made.conn.close()


def test_task_rows_take_state_from_the_store_and_the_title_from_the_file() -> None:
    stored = [{"task_id": "a", "phase": "p1", "state": "approved", "needs": [], "merged_commit": "1" * 40}]
    files = {"a": {"title": "Task A", "state": "ready", "phase": "p1"}, "b": {"title": "Task B", "state": "ready", "phase": "p2", "needs": ["a"]}}
    assert lander_ports.task_rows(stored, files) == [
        {"id": "a", "phase": "p1", "state": "approved", "needs": [], "merged_commit": "1" * 40, "title": "Task A"},
        {"id": "b", "phase": "p2", "state": "ready", "needs": ["a"], "merged_commit": None, "title": "Task B"},
    ]


def test_a_branch_pr_counts_as_merged_only_when_the_forge_lists_a_merged_one() -> None:
    assert lander_ports.pr_merged_verdict([{"number": 7, "state": "closed"}, {"number": 9, "state": "merged"}]) == (True, "#9")
    assert lander_ports.pr_merged_verdict([{"number": 7, "state": "open"}]) == (False, "")
    assert lander_ports.pr_merged_verdict("could not list pull requests for init/x: offline") == (
        False, "could not list pull requests for init/x: offline",
    )


def test_the_ports_read_the_workspace(ws: Path, ports) -> None:
    store_work_state.set_state(ports.conn, "demo", "b", "approved", "tester", "p2", NOW)
    rows = {t["id"]: t for t in ports.tasks("demo")}
    assert (rows["a"]["state"], rows["a"]["phase"], rows["a"]["title"]) == ("approved", "p1", "Task A")
    assert (rows["b"]["state"], rows["b"]["needs"]) == ("approved", ["a"]), "the store's state wins over the file's"
    meta = ports.meta("demo")
    assert (meta["initiative"]["id"], meta["initiative"]["title"], meta["initiative"]["issue"]) == ("demo", "Demo title", "41")
    assert meta["gate"] == "ticket", "no gate file means a person merges"
    assert meta["cartridge"] == {} and meta["epic_issue"] is None
    assert ports.repo({"initiative": "demo", "repo": "/somewhere/else"}) == Path(json.loads(json.dumps(str(ws.parent / "repo"))))
    assert ports.repo({"initiative": "unknown", "repo": "/recorded/path"}) == Path("/recorded/path")


def test_head_issue_reads_the_initiatives_own_row_and_only_a_number() -> None:
    task = {"kind": "task", "extra": {"issue": "5"}}
    assert lander_ports.head_issue([task, {"kind": "initiative", "extra": {"issue": 41}}]) == "41"
    assert lander_ports.head_issue([task, {"kind": "initiative", "extra": {}}]) is None
    assert lander_ports.head_issue([task, {"kind": "initiative", "extra": {"issue": "TBD"}}]) is None
    assert lander_ports.head_issue([task]) is None


def test_file_issue_reads_the_front_matter_issue_and_only_a_number() -> None:
    assert lander_ports.file_issue({"issue": "41"}) == "41"
    assert lander_ports.file_issue({"issue": "TBD"}) is None
    assert lander_ports.file_issue({}) is None


def test_the_sync_port_runs_nothing_when_no_tracker_is_configured(ws: Path, ports) -> None:
    before = sorted(p.name for p in ws.rglob("*") if p.is_file())
    assert ports.sync_issue("demo") is None
    assert sorted(p.name for p in ws.rglob("*") if p.is_file()) == before, "no file was written"


def test_the_sync_port_syncs_from_the_profile_file_the_lander_was_started_with(ws: Path, tmp_path: Path, monkeypatch, capsys) -> None:
    profile = tmp_path / "profile.yaml"
    profile.write_text("tracker: bogus\n", encoding="utf-8")
    monkeypatch.delenv("AGENT_TOOLS_PROFILE", raising=False)
    lines: list[str] = []
    made = lander_ports.build(ws, {"workspace_dir": str(ws), "tracker": "github-projects"}, worker="lander-test",
                              log=lines.append, forge_module=object(), profile_path=str(profile))
    stdout_before = sys.stdout
    try:
        first = made.sync_issue("ghost")
        second = made.sync_issue("ghost")
    finally:
        made.conn.close()
    assert (first, second) == (None, None)
    cause = "route sync: no tracker named bogus (built in: none, github-projects)"
    assert lines == [f"lander: route sync of ghost exited 2: {cause}"] * 2, "a failed sync is retried and names its cause"
    assert capsys.readouterr().out.count("no tracker named bogus") == 2, "the sync printed to the live stdout each time"
    assert sys.stdout is stdout_before


def test_a_malformed_tracker_project_s_error_reaches_the_lander_log(ws: Path, tmp_path: Path, monkeypatch) -> None:
    """The team cartridge's `policy.tracker_project` is not `<org>/<number>`: the sync refuses it, and the lander's log
    line carries that refusal, not "no output"."""
    write(ws / "work" / "fresh" / "initiative.md", {"id": "fresh", "title": "Fresh title", "repo": "org-a/fresh"})
    write(ws / "work" / "fresh" / "p1" / "f.md", {"id": "f", "title": "Task F", "state": "ready", "needs": []})
    (tmp_path / "c" / "acme").mkdir(parents=True)
    (tmp_path / "c" / "acme" / "cartridge.yaml").write_text(
        "team: acme\nversion: 1\npolicy:\n  tracker_project: not-a-board\n", encoding="utf-8")
    profile = tmp_path / "profile.yaml"
    profile.write_text(f"tracker: github-projects\nteam: acme\ncartridges_dir: {tmp_path / 'c'}\n", encoding="utf-8")
    monkeypatch.delenv("AGENT_TOOLS_PROFILE", raising=False)
    lines: list[str] = []
    made = lander_ports.build(ws, {"workspace_dir": str(ws), "tracker": "github-projects"}, worker="lander-test",
                              log=lines.append, forge_module=object(), profile_path=str(profile))
    try:
        assert made.sync_issue("fresh") is None
    finally:
        made.conn.close()
    assert lines == ["lander: route sync of fresh exited 2: route sync: tracker_project 'not-a-board' is not <org>/<number>"]


def test_the_sync_port_does_not_repeat_a_sync_that_exited_0_with_no_issue(ws: Path, tmp_path: Path, monkeypatch, capsys) -> None:
    profile = tmp_path / "profile.yaml"
    profile.write_text("tracker: none\n", encoding="utf-8")
    monkeypatch.delenv("AGENT_TOOLS_PROFILE", raising=False)
    lines: list[str] = []
    made = lander_ports.build(ws, {"workspace_dir": str(ws), "tracker": "github-projects"}, worker="lander-test",
                              log=lines.append, forge_module=object(), profile_path=str(profile))
    try:
        results = [made.sync_issue("ghost"), made.sync_issue("ghost")]
    finally:
        made.conn.close()
    assert results == [None, None]
    assert lines == [
        "lander: route sync of ghost exited 0 and found no issue; it is not synced again by this process",
        "lander: ghost is not synced again: an earlier route sync exited 0 and found no issue",
    ]
    assert capsys.readouterr().out.count("tracker is none") == 1, "the second call ran no sync"


def test_the_landing_tables_exist_after_connecting(ports) -> None:
    from harness import landing_store

    assert landing_store.list_records(ports.conn).records == () and landing_store.list_items(ports.conn) == []


def test_notify_appends_one_courier_entry_for_the_chair(ws: Path, ports) -> None:
    ports.notify("blocked", {"initiative": "demo", "phase": "p2", "reason": "on_blocked is hold", "choices": ["split", "drop"]})
    (line,) = (ws / "courier.jsonl").read_text().splitlines()
    entry = json.loads(line)
    assert (entry["ref"], entry["to"], entry["from"], entry["event"]) == ("coxswain://initiative/demo", "chair", "lander-test", "needs_attention")
    assert entry["note"] == "lander: blocked: demo phase p2: on_blocked is hold" and entry["topic"] == "demo"
    assert entry["fields"]["choices"] == '["split", "drop"]'


def test_mark_done_closes_an_approved_work_file(ws: Path, ports, capsys, monkeypatch) -> None:


    # The store moves first, approved to done; the file follows it.
    store_work_state.set_state(ports.conn, "demo", "a", "approved", "tester", "p1", NOW)
    assert ports.mark_done("demo", "a", "https://forge.example/pull/1") is None
    assert "state: done" in (ws / "work" / "demo" / "p1" / "a.md").read_text()


def test_fetch_makes_a_branch_local_and_refuses_one_that_diverged(tmp_path: Path) -> None:
    origin, a, b = tmp_path / "origin.git", tmp_path / "a", tmp_path / "b"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(a))
    (a / "f.txt").write_text("one\n")
    git(a, "add", "--all")
    git(a, "commit", "-qm", "base")
    git(a, "push", "-q", "origin", "HEAD:main")
    git(a, "branch", "init/demo")
    git(a, "push", "-q", "origin", "init/demo")
    git(tmp_path, "clone", "-q", str(origin), str(b))
    assert lander_ports.fetch_branch(b, "init/demo") is None
    assert git(b, "rev-parse", "init/demo") == git(a, "rev-parse", "init/demo")
    for clone, text in ((a, "from a\n"), (b, "from b\n")):
        git(clone, "checkout", "-q", "init/demo")
        (clone / "f.txt").write_text(text)
        git(clone, "commit", "-qam", f"change in {clone.name}")
    git(a, "push", "-q", "origin", "init/demo")
    kept = git(b, "rev-parse", "init/demo")
    refusal = lander_ports.fetch_branch(b, "init/demo")
    assert refusal is not None and refusal.startswith("init/demo has diverged from origin and is not moved here")
    assert git(b, "rev-parse", "init/demo") == kept
    assert lander_ports.fetch_branch(b, "no/such-branch") is None, "a branch that is nowhere is the caller's to judge"


def test_a_gate_runs_its_checks_in_the_tree_and_an_unresolved_cartridge_fails_it(tmp_path: Path) -> None:
    landing = {"level_checks": [{"name": "ok", "cmd": "true"}, {"name": "red", "cmd": "echo broken here; exit 3"}],
               "ticket_checks": [{"name": "ok", "cmd": "test -d ."}]}
    assert lander_ports.run_gate(tmp_path, tmp_path, "ticket", landing, None) == (True, "")
    passed, output = lander_ports.run_gate(tmp_path, tmp_path, "level", landing, None)
    assert passed is False and "red: echo broken here; exit 3" in output and "broken here" in output
    assert lander_ports.run_gate(tmp_path, tmp_path, "level", {}, None) == (True, "")
    assert lander_ports.run_gate(tmp_path, tmp_path, "level", landing, "ValueError: no such team") == (
        False, "cartridge checks unavailable (ValueError: no such team)",
    )


def test_the_phase_gate_env_is_the_lanes_the_repos_venv_first_its_own_tmpdir_and_the_stated_worker_count() -> None:
    environ = {"PATH": "/usr/bin", "HOME": "/h"}
    env = lander_ports.phase_gate_env(environ, Path("/r"), Path("/t/gate"), 8)
    assert env == {"PATH": "/r/.venv/bin:/usr/bin", "HOME": "/h", "TMPDIR": "/t/gate"}, "no capacity: no worker count"
    assert environ == {"PATH": "/usr/bin", "HOME": "/h"}, "the caller's environment is never changed"
    capped = lander_ports.phase_gate_env({**environ, "COX_LANE_CAPACITY": "2"}, Path("/r"), Path("/t/gate"), 8)
    assert capped["PYTEST_XDIST_AUTO_NUM_WORKERS"] == "4" and capped["PATH"] == "/r/.venv/bin:/usr/bin"


def test_every_lander_gate_runs_under_the_repos_venv(tmp_path: Path) -> None:
    """E1: a bare command of the phase section resolves to the repository's `.venv/bin`, and the tree gets the venv
    linked, as the lane's phase worktree does. The old model's `level` and `ticket` gates run under it too."""
    repo, tree = tmp_path / "repo", tmp_path / "tree"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                    "--allow-empty", "-m", "init"], check=True)
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(tree)], check=True)
    tool = repo / ".venv" / "bin" / "repo-only-tool"
    tool.parent.mkdir(parents=True)
    tool.write_text(f'#!/bin/sh\necho "$TMPDIR" > {tmp_path / "seen"}\n', encoding="utf-8")
    tool.chmod(0o755)
    (tree / ".agent-checks").write_text("# level: phase\nrepo-only-tool && test -L .venv && test -d \"$TMPDIR\"\n")
    assert lander_ports.run_gate(repo, tree, lander.PHASE_GATE, {}, None) == (True, "")
    assert (tree / ".venv").resolve() == (repo / ".venv").resolve()
    seen = Path((tmp_path / "seen").read_text(encoding="utf-8").strip())
    assert seen.name.startswith("lander-tmp-") and not seen.exists(), "the checks' TMPDIR is its own, removed after"
    landing = {"level_checks": [{"name": "tool", "cmd": "repo-only-tool"}],
               "ticket_checks": [{"name": "tool", "cmd": "repo-only-tool"}]}
    for gate in ("level", "ticket"):
        (tree / ".venv").unlink()
        assert lander_ports.run_gate(repo, tree, gate, landing, None) == (True, ""), gate
        assert (tree / ".venv").is_symlink(), gate


def test_a_phase_has_one_open_rectify_task_and_a_new_one_takes_the_first_free_id() -> None:
    def row(ident: str, state: str, phase: str = "p1") -> dict:
        return {"id": ident, "phase": phase, "state": state}

    assert landing_ops.rectify_task("p1", [row("a", "approved")]) == ("p1-rectify", False)
    assert landing_ops.rectify_task("p1", [row("a", "approved"), row("p1-rectify", "ready")]) == ("p1-rectify", True)
    assert landing_ops.rectify_task("p1", [row("p1-rectify", "approved")]) == ("p1-rectify-2", False)
    assert landing_ops.rectify_task("p1", [row("p1-rectify", "approved"), row("p1-rectify-2", "quarantined")]) == ("p1-rectify-2", True)
    assert landing_ops.rectify_task("p2", [row("p1-rectify", "ready")]) == ("p2-rectify", False)


def test_a_rectify_task_is_filed_once_as_a_ready_work_file_and_a_store_row(ws: Path, ports) -> None:
    from core import workstore

    ident = ports.file_rectify("demo", "p1", "Rectify phase p1: resolve its merge with init/demo", "Start from this tree.")
    assert ident == "p1-rectify"
    item = workstore.read_item(ws / "work" / "demo" / "p1" / "p1-rectify.md")
    assert (item["state"], item["title"], item["body"].strip(), item["needs"]) == (
        "ready", "Rectify phase p1: resolve its merge with init/demo", "Start from this tree.", [],
    )
    rows = {t["id"]: t for t in ports.tasks("demo")}
    assert (rows["p1-rectify"]["state"], rows["p1-rectify"]["phase"]) == ("ready", "p1")
    assert ports.file_rectify("demo", "p1", "again", "again") == "p1-rectify", "the open one is named, not doubled"
    assert sorted(p.name for p in (ws / "work" / "demo" / "p1").glob("*.md")) == ["a.md", "p1-rectify.md"]
    assert ports.file_rectify("demo", "integrate", "Integrate with main", "body") == "integrate-rectify"
    assert (ws / "work" / "demo" / "integrate" / "integrate-rectify.md").is_file()


def test_reading_the_records_for_the_chair_leaves_no_trace_and_never_raises(tmp_path: Path, ws: Path, ports) -> None:
    from harness import landing_store

    empty = tmp_path / "elsewhere" / "runs"
    empty.mkdir(parents=True)
    assert lander_ports.read_records(empty) == []
    assert list(empty.iterdir()) == [], "no store file is made by looking"
    landing_store.put_record(ports.conn, {"initiative": "demo", "repo": "r", "branch": "init/demo", "parent": "main",
                                          "state": "building", "phases": {"p1": {"state": "merged"}}, "updated_at": NOW})
    (read,) = lander_ports.read_records(ws / "runs")
    assert (read["initiative"], read["phases"]["p1"]["state"]) == ("demo", "merged")
    notes: list[str] = []
    (empty / "cox.db").write_bytes(b"not a database")
    assert lander_ports.read_records(empty, notes.append) == []
    assert len(notes) == 1 and notes[0].startswith("note: landing records not read (")


def test_a_fault_in_the_reading_code_is_raised_never_read_as_an_empty_store() -> None:
    """Finding 1: a renamed helper raised AttributeError, the broad except read it as "no records", and every stacked
    initiative was held on every tick with nobody told why. A store that cannot be reached still reads as empty."""
    assert AttributeError in lander_ports.PROGRAM_FAULTS and ImportError in lander_ports.PROGRAM_FAULTS
    not_a_path: object = None  # what a caller holding the wrong value hands in: a fault in the code, not the store
    with pytest.raises(TypeError):
        lander_ports.read_records(not_a_path, lambda line: None)  # pyright: ignore[reportArgumentType]


def test_one_malformed_row_leaves_the_chairs_read_of_every_other_record_and_is_named(ws: Path, ports) -> None:
    """The bug: one row that did not read made the chair read no records at all."""
    from harness import landing_store

    landing_store.put_record(ports.conn, {"initiative": "demo", "repo": "r", "branch": "init/demo", "parent": "main",
                                          "state": "building", "phases": {"p1": {"state": "merged"}}, "updated_at": NOW})
    ports.conn.execute("INSERT INTO landing_records (initiative, repo, state, record_json, created_at, updated_at) "
                       "VALUES ('bad', 'r', 'building', '{\"initiative\": \"bad\", \"phases\": [1]}', '', '')")
    notes: list[str] = []
    (read,) = lander_ports.read_records(ws / "runs", notes.append)
    assert read["initiative"] == "demo"
    assert len(notes) == 1 and notes[0].startswith("note: the landing record of bad cannot be read (")
    table = lander_ports.read_listing(ws / "runs")
    assert [u.initiative for u in table.unreadable] == ["bad"] and [r["initiative"] for r in table.records] == ["demo"]
    assert [r["initiative"] for r in lander_ports.read_records(ws / "runs", initiative="demo")] == ["demo"]
    assert lander_ports.read_records(ws / "runs", initiative="none") == [], "one initiative's row, not the table's"


def test_send_back_moves_an_approved_work_file_to_ready_and_lists_the_workspaces_initiatives(ws: Path, ports) -> None:
    move = lander_ports.send_back(ws, ports.conn, "lander-test", "files")
    assert move("demo", "a", "commit 000000000000 is not in this clone") is None
    assert "state: ready" in (ws / "work" / "demo" / "p1" / "a.md").read_text()
    assert move("demo", "b", "already ready") is None, "a task that is not approved is left as it is"
    assert "state: ready" in (ws / "work" / "demo" / "p2" / "b.md").read_text()
    assert lander_ports.initiatives_in(ws) == ["demo"]


def test_a_split_moves_the_blocked_phase_with_everything_it_built_and_can_be_run_again(ws: Path, ports, tmp_path: Path) -> None:
    from core import workstore
    from harness import landing_store, store_write

    repo = tmp_path / "repo"
    git(repo, "branch", "epic/demo/p2", "main")
    git(repo, "checkout", "-q", "epic/demo/p2")
    (repo / "half.txt").write_text("approved work of the blocked phase\n")
    git(repo, "add", "--all")
    git(repo, "commit", "-qm", "b: half")
    tip = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    write(ws / "work" / "demo" / "p2" / "gate.md", {"id": "gate", "title": "Human gate", "state": "quarantined", "needs": ["b"]})
    for ident, phase, state, needs in (("a", "p1", "approved", []), ("b", "p2", "approved", ["a"]), ("gate", "p2", "quarantined", ["b"])):
        store_write.upsert_work_item(ports.conn, "demo", ident, phase, state, needs, NOW, "tester")
    store_write.record_merge(ports.conn, "demo", "b", tip, NOW, "tester")
    landing_store.put_record(ports.conn, {"initiative": "demo", "repo": str(repo), "branch": "init/demo", "parent": "main",
                                          "state": "building", "phases": {"p1": {"state": "merged"}, "p2": {"state": "blocked"}},
                                          "updated_at": NOW})
    landing_store.enqueue(ports.conn, landing_store.PHASE_MERGE, "demo", phase="p2", repo=str(repo), now="2026-11-12T10:00:00Z")

    assert ports.split_blocked("demo", ["p2"]) == "demo-2"

    assert git(repo, "rev-parse", "epic/demo-2/p2") == tip == git(repo, "rev-parse", "epic/demo/p2"), "copied, and the original left"
    assert not (ws / "work" / "demo" / "p2").exists()
    assert sorted(p.name for p in (ws / "work" / "demo-2" / "p2").glob("*.md")) == ["b.md", "gate.md"]
    overview = workstore.split_frontmatter((ws / "work" / "demo-2" / "initiative.md").read_text(), ws)[0]
    assert (overview["id"], overview["split_from"], overview["title"]) == ("demo-2", "demo", "Demo title (follow-up)")
    assert {t["id"]: t["state"] for t in ports.tasks("demo")} == {"a": "approved"}
    moved = {t["id"]: t for t in ports.tasks("demo-2")}
    assert (moved["b"]["state"], moved["b"]["merged_commit"], moved["b"]["needs"]) == ("approved", tip, ["a"]), (
        "its approval and its commit moved with it; its need now names a task of the first initiative"
    )
    assert moved["gate"]["state"] == "quarantined"
    assert landing_store.get_record(ports.conn, "demo")["phases"] == {"p1": {"state": "merged"}}
    item = landing_store.get_item(ports.conn, "phase_merge:demo:p2")
    assert (item["state"], item["last_error"]) == ("done", "moved to demo-2")
    assert ports.split_blocked("demo", ["p2"]) == "demo-2", "a second run finds the same follow-up and changes nothing"
    assert lander_ports.initiatives_in(ws) == ["demo", "demo-2"]


def test_a_stacked_initiative_is_based_on_the_unlanded_initiative_its_tasks_need(ws: Path) -> None:
    write(ws / "work" / "second" / "initiative.md", {"id": "second", "title": "Second", "epic": "x"})
    write(ws / "work" / "second" / "p1" / "s1.md", {"id": "s1", "title": "S1", "state": "ready", "needs": ["a"]})
    assert lander_ports.needed_initiatives(ws / "work", "second") == ["demo"]
    assert lander_ports.needed_initiatives(ws / "work", "demo") == []
    records: tuple[lr.LandingRecord, ...] = ({"initiative": "demo", "epic": "x", "branch": "init/demo", "state": "building"},)
    assert lander_ports.stack_base(ws, "second", "x", "epic-x", lr.Listing(records)) == ("init/demo", None)
    assert lander_ports.stack_base(ws, "second", "x", "epic-x", lr.Listing(({**records[0], "state": "landed"},))) == ("epic-x", None)
    assert lander_ports.stack_base(ws, "second", "other-epic", "epic-x", lr.Listing(records)) == ("epic-x", None)


def test_a_stacked_initiative_whose_needed_initiatives_record_does_not_read_is_held_not_cut_from_the_epic_branch(ws: Path) -> None:
    """The bug: the chair read no records at all and cut the new layer from the epic branch. Now it is held."""
    write(ws / "work" / "second" / "initiative.md", {"id": "second", "title": "Second", "epic": "x"})
    write(ws / "work" / "second" / "p1" / "s1.md", {"id": "s1", "title": "S1", "state": "ready", "needs": ["a"]})
    table = lr.Listing((), (lr.Unreadable("demo", "record_json is not JSON"),))
    base, held = lander_ports.stack_base(ws, "second", "x", "epic-x", table)
    assert base is None and held is not None and "demo" in held and "record_json is not JSON" in held


def test_the_forge_wrapper_retargets_through_the_modules_pr_edit_and_says_when_it_cannot() -> None:
    class Module:
        def __init__(self) -> None:
            self.calls: list = []

        def _gh_on_open_pr(self, repo, head, verb):
            self.calls.append((head, verb))
            return True, ""

    module = Module()
    assert lander_ports.Forge(module).retarget(Path("/srv/r"), "init/b", "epic-x") == (True, "")
    assert module.calls == [("init/b", ["edit", "--base", "epic-x"])]
    assert lander_ports.Forge(object()).retarget(Path("/srv/r"), "init/b", "epic-x")[0] is False


def _row(kind: str, task: str, **more) -> dict:
    return {"kind": kind, "initiative": "rowed", "task_id": task, "phase": "", "state": "ready", "needs": [], "surfaces": [],
            "title": task, "body": "", "extra": {"id": task}, **more}


def test_the_ports_read_an_initiative_from_its_store_rows_when_it_has_no_files(ws: Path, ports) -> None:
    from harness import store_queue

    repo = ports.meta("demo")["initiative"]["repo"]
    store_queue.upsert(ports.conn, _row("initiative", "rowed", title="Rowed title", extra={"id": "rowed", "repo": repo, "issue": 7}))
    store_queue.upsert(ports.conn, _row("task", "x", phase="p1", title="Task X", state="approved"))
    store_queue.upsert(ports.conn, _row("task", "y", phase="p2", title="Task Y", needs=["x"]))
    assert not (ws / "work" / "rowed").exists()
    rows = {t["id"]: t for t in ports.tasks("rowed")}
    assert (rows["x"]["title"], rows["x"]["phase"], rows["x"]["state"]) == ("Task X", "p1", "approved")
    assert (rows["y"]["title"], rows["y"]["needs"]) == ("Task Y", ["x"])
    assert sorted(rows) == ["x", "y"], "the initiative's own row is not one of its tasks"
    own = ports.meta("rowed")["initiative"]
    assert (own["id"], own["title"], own["issue"], own["repo"]) == ("rowed", "Rowed title", 7, repo)


def test_a_rectify_task_s_store_row_carries_its_text(ws: Path, ports) -> None:
    from harness import store_queue

    ports.file_rectify("demo", "p1", "Rectify phase p1", "Start from this tree.")
    row = next(r for r in store_queue.read(ports.conn, "demo") if r["task_id"] == "p1-rectify")
    assert (row["kind"], row["title"], row["body"], row["state"], row["phase"]) == ("task", "Rectify phase p1", "Start from this tree.", "ready", "p1")


def test_a_split_moves_each_row_whole_and_gives_the_follow_up_its_own_row(ws: Path, ports) -> None:
    from harness import store_queue

    repo = Path(ports.meta("demo")["initiative"]["repo"])
    store_queue.upsert(ports.conn, {**_row("initiative", "demo", title="Demo title", extra={"id": "demo", "repo": str(repo)}), "initiative": "demo"})
    store_queue.upsert(ports.conn, {**_row("task", "b", phase="p2", title="Task B", body="the text of b", needs=["a"]), "initiative": "demo"})
    follow = lander_ports.split_initiative(ws, ports.conn, repo, "demo", ["p2"], worker="lander-test")
    moved = {r["task_id"]: r for r in store_queue.read(ports.conn, follow)}
    assert (moved["b"]["title"], moved["b"]["body"], moved["b"]["needs"], moved["b"]["phase"]) == ("Task B", "the text of b", ["a"], "p2")
    assert (moved[follow]["kind"], moved[follow]["extra"]["split_from"], moved[follow]["title"]) == ("initiative", "demo", "Demo title (follow-up)")
    assert "b" not in {r["task_id"] for r in store_queue.read(ports.conn, "demo")}


def test_a_needs_is_read_as_its_ids_and_one_that_is_not_iterable_raises_rather_than_reading_as_none():
    rows = lander_ports.task_rows([{"task_id": "b", "phase": "p1", "state": "ready", "needs": "a"}], {})
    assert rows[0]["needs"] == ["a"]  # as the base iterated it
    with pytest.raises(TypeError):
        lander_ports.task_rows([{"task_id": "b", "phase": "p1", "state": "ready", "needs": 5}], {})


def test_a_worker_name_reads_as_its_host_and_pid_and_any_other_shape_as_none() -> None:
    assert lander_ports.parse_worker("lander:host-a:42") == ("host-a", 42)
    for name in ("", "lander:host-a", "lander:host-a:x", "lander::42", "other:host-a:42", "lander:host-a:42:1"):
        assert lander_ports.parse_worker(name) is None, name


def test_a_worker_on_another_host_or_with_an_unparsed_name_is_alive_and_one_on_this_host_lives_with_its_pid() -> None:
    assert lander_ports.worker_alive("lander:host-b:42", "host-a", lambda pid: False) is True
    assert lander_ports.worker_alive("gone-worker", "host-a", lambda pid: False) is True
    assert lander_ports.worker_alive("lander:host-a:42", "host-a", lambda pid: False) is False
    assert lander_ports.worker_alive("lander:host-a:42", "host-a", lambda pid: pid == 42) is True


def test_the_pid_of_a_finished_process_on_this_host_is_not_alive_and_a_running_one_is() -> None:
    finished = subprocess.Popen([sys.executable, "-c", "pass"])
    finished.wait()
    assert lander_ports.worker_alive(f"lander:host-a:{finished.pid}", "host-a", lander_ports.pid_exists) is False
    assert lander_ports.worker_alive(f"lander:host-b:{finished.pid}", "host-a", lander_ports.pid_exists) is True
    assert lander_ports.worker_alive(f"lander:host-a:{os.getpid()}", "host-a", lander_ports.pid_exists) is True


def test_forge_wrapper_pr_state_falls_back_to_unknown_without_crashing() -> None:
    from agent_tools import forge_local

    assert lander_ports.Forge(forge_local).pr_state("https://github.com/o/r/pull/1") == {"state": "unknown", "merged_at": None}
    assert lander_ports.Forge(object()).pr_state("https://github.com/o/r/pull/1") == {"state": "unknown", "merged_at": None}
    assert lander_ports.Forge(None).pr_state("https://github.com/o/r/pull/1") == {"state": "unknown", "merged_at": None}


def test_forge_wrapper_retargets_through_public_retarget_before_private_helper() -> None:
    class PublicModule:
        def __init__(self) -> None:
            self.calls: list = []

        def retarget(self, repo, branch, base):
            self.calls.append((repo, branch, base))
            return True, "ok"

    mod = PublicModule()
    assert lander_ports.Forge(mod).retarget(Path("/srv/r"), "init/b", "epic-x") == (True, "ok")
    assert mod.calls == [(Path("/srv/r"), "init/b", "epic-x")]
