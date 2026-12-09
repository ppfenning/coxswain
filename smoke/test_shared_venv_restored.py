"""A check that moves the shared venv's editable install, and the lane putting it back, end to end.

The epic is launched the way a person launches it (`cox route launch epic`, as in `test_harness_launch.py`) against a
throwaway clone whose `.venv` holds an `__editable__` finder mapping `app` under the clone. The team cartridge adds a
check that rewrites that mapping to a deleted temp clone, as a `uv run` without UV_NO_SYNC in a linked tree does
(2026-12-08). Its `landing_areas.sync` stands in for the frozen sync: run in the clone, it writes the mapping back under
it. After the task's checks the lane finds the mapping moved, re-syncs it, and records `shared-venv:restored` naming
the check, which the run log carries. The venv is the test's own; the shared one this tree runs from is never touched.
"""

from __future__ import annotations

import json

import pytest

from harness.shared_venv import RESTORED_CHECK, finder_mapping
from smoke import plan
from smoke.conftest import TEAM

pytest.importorskip("psycopg")

INITIATIVE, TASK, NOTE, RUN = "ship", "t1", plan.SMOKE_NOTE, "ship-1"
SUMMARY = f"epic {RUN}: 1 phase(s) complete, 0 partial, 0 blocked, 0 awaiting land, 0 task(s) quarantined"
FINDER = ".venv/lib/python3.12/site-packages/__editable___app_0_finder.py"
MOVER = "moves-venv"


def _mapping_line(path_expr: str) -> str:
    """A shell `printf` writing a finder that maps `app` to `path_expr` (a shell word) into `FINDER`."""
    return f"""printf "MAPPING = {{'app': '%s'}}\\n" {path_expr} > {FINDER}"""


def test_a_check_that_moves_the_shared_venvs_mapping_is_restored_and_named(launchable, repo, tmp_path):
    sandbox = launchable.sandbox
    gone = tmp_path / "pytest-0" / "clone" / "src" / "app"
    gone.mkdir(parents=True)
    gone.rmdir()  # a temp clone that has since been deleted
    finder = repo.path / FINDER
    finder.parent.mkdir(parents=True)
    finder.write_text(f"MAPPING = {{'app': {str(repo.path / 'src' / 'app')!r}}}\n", encoding="utf-8")

    path = launchable.cartridges / TEAM / "cartridge.yaml"
    cartridge = json.loads(path.read_text(encoding="utf-8"))
    cartridge["landing_areas"]["checks"].append({"name": MOVER, "cmd": _mapping_line(f"'{gone}'")})
    cartridge["landing_areas"]["sync"] = ["sh", "-c", _mapping_line('"$(pwd -P)/src/app"')]
    path.write_text(json.dumps(cartridge, indent=2) + "\n", encoding="utf-8")

    sandbox.file_initiative(INITIATIVE, TASK, "Ship the note.", "Add the note", f"Add {NOTE} holding ok.")
    launchable.scripted(plan.scripted_epic_responses(plan.new_file_patch(NOTE, "ok"), [NOTE]))
    launch, log = sandbox.launch_epic(INITIATIVE, RUN)
    assert f"run {RUN}" in launch.stdout.splitlines(), launch.stdout
    assert SUMMARY in log, log[-3000:]

    mapped = finder_mapping(finder.read_text(encoding="utf-8"))
    assert mapped == {"app": str(repo.path.resolve() / "src" / "app")}, mapped
    # The task's evidence rows, which the run writes to its log as the gate reads them: one per gate check run.
    rows = [line for line in log.splitlines() if f"- {RESTORED_CHECK}: " in line]
    assert rows, log[-3000:]
    for row in rows:
        assert f"{MOVER} left app mapped outside the checkout" in row, row
        assert row.endswith("re-synced, and the mapping is back under the checkout"), row
