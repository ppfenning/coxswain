"""2026-12-04: the decompose lint's How this is proven rule never ran on a launch, which passes no --tree.

The harness's `decompose` entry point, started as `cox` starts it with the offline scripted runner, over a real git clone
that tracks one smoke case behind the forge mark and one the phase smoke selects. A task whose body names the forge-marked
case is sent back for a rewrite, and the rewrite that names the selected case is the one stored.

A second case lists a new cli module and a new smoke file. The stored task also lists the registry, the README and the
existing timings file, the last without a `(new)` marker.
"""

from __future__ import annotations

import json

from smoke import plan
from smoke.conftest import ROOT, TEAM

SKILLS = {**plan.SMOKE_SKILLS, "decompose": "smoke-skills:decompose", "review_adversary": "smoke-skills:review-adversary"}
FORGED = "smoke/test_forged_case.py"
SELECTED = "smoke/test_selected_case.py"
NEW_CLI = "src/tools/agent_tools/cli_foo.py"
NEW_SMOKE = "smoke/test_foo.py"
REGISTRY = "src/tools/agent_tools/cli.py"
README = "src/tools/README.md"
TIMINGS = "smoke/timings.json"
ACCEPTED = {"spurious_edges": [], "missing_edges": [], "verdict": "accept", "summary": "the edges stand"}


def _decomposition(body: str, surfaces: list[str] | None = None) -> dict:
    task = {"id": "t1-add-note", "phase": "p1-note", "title": "Add a note", "body": body, "needs": [], "surfaces": surfaces or []}
    return {"phases": [{"id": "p1-note", "goal": "add the note"}], "tasks": [task], "rationale": "one task"}


def _commit(sandbox, repo, files: dict[str, str]) -> None:
    for name, text in files.items():
        (repo.path / name).parent.mkdir(parents=True, exist_ok=True)
        (repo.path / name).write_text(text, encoding="utf-8")
        sandbox.git(repo.path, "add", name)
    sandbox.git(repo.path, "commit", "--quiet", "-m", "smoke cases")


def _decompose(launchable, repo, responses: dict) -> dict:
    """Runs the real `decompose` entry point offline over `repo` and returns the stored result."""
    sandbox = launchable.sandbox
    cartridge = launchable.cartridges / TEAM / "cartridge.yaml"
    arms = {"write_kinds": {"item_create": {"apply_arm": "workstore"}}, "policy": {"dispatch": {"max_in_flight": 1}}}
    cartridge.write_text(json.dumps({**json.loads(cartridge.read_text(encoding="utf-8")), **arms, "skills": SKILLS}, indent=2) + "\n", encoding="utf-8")
    for relative, body in plan.skill_plugin_files(SKILLS).items():
        (launchable.skills / relative).parent.mkdir(parents=True, exist_ok=True)
        (launchable.skills / relative).write_text(body, encoding="utf-8")
    launchable.scripted(json.loads((ROOT / "src" / "graphs" / "fixtures" / "decompose-run.json").read_text(encoding="utf-8")))
    result = sandbox.home / "decompose-1.result.json"
    argv = [str(sandbox.install.python), str(sandbox.install.root / "shell.py"), "decompose",
            *launchable.harness_flags(), "--run-id", "decompose-1", "--idea", "Add a note to the app.",
            "--repo", str(repo.path), "--scripted", str(launchable.scripted(responses)), "--result-out", str(result)]
    done = launchable.run(argv, cwd=sandbox.workspace, repo=repo.path, run_id="decompose-1")
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    return json.loads(result.read_text(encoding="utf-8"))


def test_a_launch_with_no_tree_sends_a_forge_marked_how_proven_line_back_for_a_rewrite(launchable, repo):
    forged_text = "import pytest\n\n\n@pytest.mark.forge\ndef test_forged() -> None:\n    pass\n"
    _commit(launchable.sandbox, repo, {FORGED: forged_text, SELECTED: "def test_selected() -> None:\n    pass\n"})

    forged = f"Add the note.\nHow this is proven: {FORGED} runs the real command."
    proven = f"Add the note.\nHow this is proven: {SELECTED} runs the real command."
    responses = {"decompose": [_decomposition(forged), _decomposition(proven)], "review_adversary": ACCEPTED}
    record = json.dumps(_decompose(launchable, repo, responses))
    assert SELECTED in record and f"How this is proven: {FORGED}" not in record, record[-3000:]


def test_a_new_cli_module_and_smoke_file_bring_the_registry_readme_and_existing_timings(launchable, repo):
    _commit(launchable.sandbox, repo, {SELECTED: "def test_selected() -> None:\n    pass\n", REGISTRY: "x = 1\n",
                                       README: "tools\n", TIMINGS: "{}\n"})
    body = (f"Add the note command in {NEW_CLI} and its case in {NEW_SMOKE}.\n"
            f"How this is proven: {SELECTED} runs the real command.")
    surfaces = [f"{NEW_CLI} (new)", f"{NEW_SMOKE} (new)", f"{TIMINGS} (new)"]
    responses = {"decompose": [_decomposition(body, surfaces)], "review_adversary": ACCEPTED}
    stored = _decompose(launchable, repo, responses)

    task = next(t for t in stored["tasks"] if t["id"] == "t1-add-note")
    assert [s for s in task["surfaces"] if s in (REGISTRY, README, TIMINGS)] == [TIMINGS, REGISTRY, README], task["surfaces"]
    assert f"{TIMINGS} (new)" not in task["surfaces"], task["surfaces"]
