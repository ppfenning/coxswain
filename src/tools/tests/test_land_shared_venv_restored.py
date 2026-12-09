"""The lander's gate puts a moved shared-venv mapping back and says so, on a real linked tree and a real sync command."""

from __future__ import annotations

import sys
from pathlib import Path

from agent_tools import lander_ports
from harness.shared_venv import RESTORED_CHECK, finder_mapping

SYNC = (
    "import pathlib, sys; f = next(pathlib.Path('.venv').glob('lib/python*/site-packages/__editable__*_finder.py')); "
    "f.write_text('MAPPING = ' + repr({'agent_tools': sys.argv[1]}) + chr(10))"
)


def test_the_land_gate_restores_a_moved_mapping_and_names_it_in_the_detail(tmp_path: Path) -> None:
    checkout, tree = tmp_path / "checkout", tmp_path / "tree"
    finder = checkout / ".venv" / "lib" / "python3.12" / "site-packages" / "__editable___pkg_0_finder.py"
    finder.parent.mkdir(parents=True)
    gone = str(tmp_path / "gone" / "clone" / "agent_tools")
    finder.write_text(f"MAPPING = {{'agent_tools': {gone!r}}}\n", encoding="utf-8")
    tree.mkdir()
    (tree / ".venv").symlink_to(checkout / ".venv")  # as `link_venv` links a lane tree, which needs a git worktree
    home = str(checkout / "src" / "tools" / "agent_tools")
    landing = {"level_checks": [{"name": "smoke", "cmd": "true"}], "sync": [sys.executable, "-c", SYNC, home]}

    passed, detail = lander_ports.run_gate(checkout, tree, "level", landing, None)

    assert passed
    assert finder_mapping(finder.read_text(encoding="utf-8")) == {"agent_tools": home}
    assert detail.startswith(f"{RESTORED_CHECK}: the checks smoke left agent_tools mapped outside the checkout")
