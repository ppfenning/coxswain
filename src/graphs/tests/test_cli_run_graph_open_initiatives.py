"""The decompose launch fills `open_initiatives` from the work store, leaving out the initiative being decomposed.

Entry point: `cli._run_graph` with the decompose graph. The spec stands in for the model run and records the
graph args it is handed; the work store is a real directory tree under `tmp_path`.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import harness.cli as cli
from agent_tools.harness_ports import decompose_ports
from graphs._spec import Need
from graphs.delivery.initiative_decompose import GRAPH_NAME
from harness.cli_run_graph import _open_initiative_rows
from runner.scripted import ScriptedRunner

INSTALLER = "deploy/installer.sh"


def item(task: str, state: str = "ready", surfaces: tuple[str, ...] = (), phase: str = "p1") -> dict[str, Any]:
    return {"id": task, "phase": phase, "state": state, "surfaces": list(surfaces)}


def test_a_row_carries_the_id_title_phases_and_each_tasks_surfaces_with_the_new_marker() -> None:
    rows = _open_initiative_rows(
        [("alpha", "Alpha work", [item("alpha-t1", surfaces=(f"{INSTALLER} (new)", "src/a.py")), item("alpha-t2", phase="p2")])],
        "beta",
    )
    assert rows == [
        {
            "id": "alpha",
            "title": "Alpha work",
            "phases": ["p1", "p2"],
            "tasks": [
                {"id": "alpha-t1", "phase": "p1", "state": "ready", "surfaces": [f"{INSTALLER} (new)", "src/a.py"]},
                {"id": "alpha-t2", "phase": "p2", "state": "ready", "surfaces": []},
            ],
        }
    ]


def test_a_done_task_and_a_dropped_task_are_left_out() -> None:
    rows = _open_initiative_rows(
        [("alpha", "A", [item("t1", "done"), item("t2", "dropped"), item("t3", "blocked", phase="p2")])], None
    )
    assert [(r["phases"], [t["id"] for t in r["tasks"]]) for r in rows] == [(["p2"], ["t3"])]


def test_an_initiative_left_with_no_open_task_is_omitted() -> None:
    assert _open_initiative_rows([("alpha", "A", [item("t1", "done")]), ("gamma", "G", [])], None) == []


def test_the_initiative_being_decomposed_never_appears_in_its_own_rows() -> None:
    rows = _open_initiative_rows([("beta", "B", [item("b1")]), ("alpha", "A", [item("a1")])], "beta")
    assert [r["id"] for r in rows] == ["alpha"]


def test_no_initiatives_yield_no_rows() -> None:
    assert _open_initiative_rows([], "beta") == []


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def task_text(task: str, surfaces: str, state: str = "ready") -> str:
    return f"---\nid: {task}\nstate: {state}\nsurfaces:\n  - {surfaces}\n---\nbody\n"


class Parser:
    def error(self, msg: str) -> None:
        raise SystemExit(msg)


def launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner_cwd: Path | None = None) -> dict[str, Any]:
    """Run the decompose arm of `_run_graph` for initiative `beta`; return the graph args the graph was handed.

    The process directory is `tmp_path`; `runner_cwd`, when given, is the directory the runner reports as its own."""
    monkeypatch.chdir(tmp_path)
    runner = ScriptedRunner({})
    if runner_cwd is not None:
        runner.cwd = runner_cwd
    seen: dict[str, Any] = {}

    def run(graph_args: dict[str, Any], runner: Any) -> dict[str, Any]:
        seen.update(graph_args)
        return {"proposals": []}

    spec = SimpleNamespace(
        name="decompose",
        graph_name=GRAPH_NAME,
        needs=(Need("initiative_id", flag="--initiative-id", required=False),),
        run=run,
    )
    profile = tmp_path / "profile.yaml"
    profile.write_text("provider: test\n", encoding="utf-8")
    args = SimpleNamespace(
        graph="decompose",
        date="2026-12-03",
        runs_dir=tmp_path / "runs",
        ledger=tmp_path / "ledger.jsonl",
        provider_profile=str(profile),
        repo=None,
        assume="a",
        result_out=None,
        initiative_id="beta",
    )
    code = cli._run_graph(
        specs={"decompose": spec},
        parser=Parser(),
        args=args,
        cartridge={
            "cartridge_sha": "sha-1",
            "team": "acme",
            "overlay_sha": None,
            "work_routing": {"states": {"planned": "work"}},
            "write_kinds": {},
        },
        runner=runner,
        run_id="r1",
        ports=decompose_ports(),
    )
    assert code == 0
    return seen


def test_a_launch_passes_the_other_open_initiative_and_never_the_one_being_decomposed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    work = tmp_path / "work"
    write(work, "alpha/initiative.md", "---\ntitle: Alpha installer\n---\nAlpha.\n")
    write(work, "alpha/p1/alpha-t1.md", task_text("alpha-t1", f"{INSTALLER} (new)"))
    write(work, "alpha/p1/alpha-t0.md", task_text("alpha-t0", "src/old.py", "done"))
    write(work, "alpha/p1/broken.md", "no frontmatter here\n")
    write(work, "beta/initiative.md", "---\ntitle: Beta\n---\nBeta.\n")
    write(work, "beta/p1/beta-t1.md", task_text("beta-t1", "src/b.py"))

    seen = launch(tmp_path, monkeypatch)

    assert seen["open_initiatives"] == [
        {
            "id": "alpha",
            "title": "Alpha installer",
            "phases": ["p1"],
            "tasks": [{"id": "alpha-t1", "phase": "p1", "state": "ready", "surfaces": [f"{INSTALLER} (new)"]}],
        }
    ]
    assert "skipping unreadable work item" in caplog.text and "broken.md" in caplog.text


def test_a_launch_reads_the_work_store_under_the_runners_own_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    write(workspace / "work", "alpha/p1/alpha-t1.md", task_text("alpha-t1", f"{INSTALLER} (new)"))
    write(tmp_path / "work", "gamma/p1/gamma-t1.md", task_text("gamma-t1", "src/g.py"))

    seen = launch(tmp_path, monkeypatch, runner_cwd=workspace)

    assert [r["id"] for r in seen["open_initiatives"]] == ["alpha"]


def test_a_launch_over_an_empty_work_store_passes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "work").mkdir()
    assert "open_initiatives" not in launch(tmp_path, monkeypatch)


def test_a_launch_whose_only_initiative_is_its_own_passes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path / "work", "beta/p1/beta-t1.md", task_text("beta-t1", "src/b.py"))
    assert "open_initiatives" not in launch(tmp_path, monkeypatch)
