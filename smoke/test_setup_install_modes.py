"""`cox setup install` under a group-writable umask: the chair service file it writes is 0644 whatever the umask.

The real installed `cox` runs as a child in a shell that set the umask first, as on a host whose user umask is 002.
The child's PATH holds the install's bin and nothing else, so `uv` and `claude` are absent and the plan skips the
venv sync and the plugin steps: only the home, the workspace and the chair service file are written, all under tmp_path.
"""

from __future__ import annotations

import stat
import subprocess
import sys
from pathlib import Path

import pytest

from agent_tools import chair_service


@pytest.mark.parametrize("umask", ["002", "022"])
def test_setup_install_writes_the_chair_service_file_at_0644_under_any_umask(sandbox, tmp_path: Path, umask: str) -> None:
    if sys.platform not in ("linux", "darwin"):
        pytest.skip("setup install writes a chair service file on linux and darwin only")
    coxswain_home = tmp_path / "coxswain-home"
    argv = ["/bin/sh", "-c", f'umask {umask}; exec "$@"', "sh", str(sandbox.install.cox), "setup", "install",
            "--team", "smoke", "--home", str(coxswain_home), "--workspace", str(sandbox.workspace)]
    env = {**sandbox.env, "PATH": str(sandbox.install.bin)}
    done = subprocess.run(argv, env=env, cwd=sandbox.home, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stdout + done.stderr

    unit = chair_service.service_file(sys.platform, sandbox.home)
    assert unit is not None and unit.is_file(), done.stdout + done.stderr
    assert stat.S_IMODE(unit.stat().st_mode) == 0o644
