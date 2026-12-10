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
from harness.cli_run_graph import _initiative_branch_meta, _open_initiative_rows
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


class Parser:
    def error(self, msg: str) -> None:
        raise SystemExit(msg)


def launch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner_cwd: Path | None = None,
    landing_areas: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run the decompose arm of `_run_graph` for initiative `beta`; return the graph args the graph was handed.

    The process directory is `tmp_path`; `runner_cwd`, when given, is the directory the runner reports as its own.
    `landing_areas`, when given, is the cartridge's `landing_areas` block."""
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
        needs=(
            Need("initiative_id", flag="--initiative-id", required=False),
        ),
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
    cartridge: dict[str, Any] = {
        "cartridge_sha": "sha-1",
        "team": "acme",
        "overlay_sha": None,
        "work_routing": {"states": {"planned": "work"}},
        "write_kinds": {},
    }
    if landing_areas is not None:
        cartridge["landing_areas"] = landing_areas
    code = cli._run_graph(
        specs={"decompose": spec},
        parser=Parser(),
        args=args,
        cartridge=cartridge,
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


def git(repo: Path, *args: str) -> None:
    identity = ("-c", "user.name=tester", "-c", "user.email=tester@example.invalid")
    subprocess.run(["git", *identity, "-C", str(repo), *args], check=True, capture_output=True, timeout=60)


def test_a_launch_passes_the_names_an_in_flight_branch_adds_under_the_initiatives_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = "src/tools/agent_tools/chair_kept_causes.py"
    write(tmp_path / "work", "alpha/p1/alpha-t1.md", task_text("alpha-t1", f"{kept} (new)"))
    write(tmp_path / "work", "beta/p1/beta-t1.md", task_text("beta-t1", "src/b.py"))
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "commit", "-q", "--allow-empty", "-m", "base")
    git(tmp_path, "checkout", "-q", "-b", "init/alpha")
    write(tmp_path, kept, "KEPT_CAUSES = frozenset()\n")
    git(tmp_path, "add", kept)
    git(tmp_path, "commit", "-q", "-m", "work")
    git(tmp_path, "checkout", "-q", "main")
    git(tmp_path, "branch", "init/beta")

    added = launch(tmp_path, monkeypatch)["branch_added"]

    assert {kept, "KEPT_CAUSES"} <= set(added["alpha"])
    assert added["beta"] == []


def test_branch_meta_keeps_only_the_naming_fields_that_are_set(tmp_path: Path) -> None:
    text = "---\nid: alpha\ntitle: A\nbranch: feature/x\nissue: 7\nepic_issue: ''\nbranch_kind: fix\n---\nbody\n"
    write(tmp_path, "alpha/initiative.md", text)
    (tmp_path / "bare").mkdir()

    assert _initiative_branch_meta(tmp_path / "alpha") == (
        "alpha",
        {"branch": "feature/x", "issue": 7, "branch_kind": "fix"},
    )
    assert _initiative_branch_meta(tmp_path / "bare") == ("bare", {})


KEPT = "src/tools/agent_tools/chair_kept_causes.py"


def branch_adding_kept_causes(repo: Path, branch: str) -> None:
    git(repo, "init", "-q", "-b", "main")
    git(repo, "commit", "-q", "--allow-empty", "-m", "base")
    git(repo, "checkout", "-q", "-b", branch)
    write(repo, KEPT, "KEPT_CAUSES = frozenset()\n")
    git(repo, "add", KEPT)
    git(repo, "commit", "-q", "-m", "work")
    git(repo, "checkout", "-q", "main")


def test_a_launch_names_the_branch_from_initiative_md_and_omits_an_unreadable_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    branch_adding_kept_causes(tmp_path, "feature/own-name")
    write(tmp_path / "work", "alpha/initiative.md", "---\ntitle: Alpha\nbranch: feature/own-name\n---\nAlpha.\n")
    write(tmp_path / "work", "ghost/initiative.md", "---\ntitle: Ghost\n---\nGhost.\n")

    added = launch(tmp_path, monkeypatch)["branch_added"]

    assert {KEPT, "KEPT_CAUSES"} <= set(added["alpha"])
    assert "ghost" not in added
    assert "decompose: branch init/ghost of ghost could not be read" in capsys.readouterr().err


def test_a_launch_renders_an_issue_template_from_the_initiatives_issue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    branch_adding_kept_causes(tmp_path, "work/42")
    write(tmp_path / "work", "alpha/initiative.md", "---\ntitle: Alpha\nissue: 42\n---\nAlpha.\n")

    areas = {"initiative_pr": {"branch": "work/{issue}"}}
    added = launch(tmp_path, monkeypatch, landing_areas=areas)["branch_added"]

    assert {KEPT, "KEPT_CAUSES"} <= set(added["alpha"])
