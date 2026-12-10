"""The decompose launch fills `open_initiatives` from the work store as shaped rows; the graph filters them.

Entry point: `cli._run_graph` with the decompose graph. The spec stands in for the model run and records the
graph args it is handed; the work store is a real directory tree under `tmp_path`.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import harness.cli as cli
from agent_tools.harness_ports import decompose_ports
from graphs._spec import Need
from graphs.delivery.initiative_decompose import GRAPH_NAME
from harness.cli_run_graph import _decompose_branch_added, _open_initiative_rows
from runner.scripted import ScriptedRunner

INSTALLER = "deploy/installer.sh"


def item(task: str, state: str = "ready", surfaces: tuple[str, ...] = (), phase: str = "p1") -> dict[str, Any]:
    return {"id": task, "phase": phase, "state": state, "surfaces": list(surfaces)}


def test_a_row_carries_the_id_title_and_each_tasks_surfaces_with_the_new_marker() -> None:
    rows = _open_initiative_rows(
        [("alpha", "Alpha work", [item("alpha-t1", surfaces=(f"{INSTALLER} (new)", "src/a.py")), item("alpha-t2", phase="p2")])]
    )
    assert rows == [
        {
            "id": "alpha",
            "title": "Alpha work",
            "tasks": [
                {"id": "alpha-t1", "phase": "p1", "state": "ready", "surfaces": [f"{INSTALLER} (new)", "src/a.py"]},
                {"id": "alpha-t2", "phase": "p2", "state": "ready", "surfaces": []},
            ],
        }
    ]


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def task_text(task: str, surfaces: str, state: str = "ready") -> str:
    return f"---\nid: {task}\nstate: {state}\nsurfaces:\n  - {surfaces}\n---\nbody\n"


def _git(repo: Path, *argv: str) -> None:
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "-C", str(repo), *ident, *argv], check=True, capture_output=True, text=True)


def test_the_names_a_branch_adds_come_from_each_other_initiatives_unlanded_branch(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "--quiet", "-b", "main")
    write(repo, "src/app.py", "APP = 1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "--quiet", "-m", "base")
    _git(repo, "checkout", "--quiet", "-b", "epic/alpha/p1")
    write(repo, "src/kept.py", "KEPT_CAUSES = 1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "--quiet", "-m", "add")
    _git(repo, "checkout", "--quiet", "main")
    rows = [{"id": "alpha", "tasks": []}, {"id": "beta", "tasks": []}, {"id": "gamma", "tasks": []}]

    got = _decompose_branch_added(rows, str(repo), "beta")

    assert set(got) == {"alpha"}
    assert {"KEPT_CAUSES", "src/kept.py"} <= set(got["alpha"])
    assert _decompose_branch_added(rows, "", "beta") == {}
    assert _decompose_branch_added(rows, str(tmp_path / "missing"), "beta") == {}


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


def test_a_launch_passes_every_initiative_in_the_store_unfiltered(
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

    alpha, beta = seen["open_initiatives"]
    assert alpha == {
        "id": "alpha",
        "title": "Alpha installer",
        "tasks": [
            {"id": "alpha-t0", "phase": "p1", "state": "done", "surfaces": ["src/old.py"]},
            {"id": "alpha-t1", "phase": "p1", "state": "ready", "surfaces": [f"{INSTALLER} (new)"]},
        ],
    }
    assert beta["id"] == "beta"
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


def test_a_launch_hands_over_its_own_initiative_too_for_the_graph_to_drop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path / "work", "beta/p1/beta-t1.md", task_text("beta-t1", "src/b.py"))
    assert [r["id"] for r in launch(tmp_path, monkeypatch)["open_initiatives"]] == ["beta"]
