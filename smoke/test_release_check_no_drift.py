"""`devtools release-check` on this repository reports no drift, run as the real command.

The exit code says nothing here: `_release_check` returns 0 whether or not it found drift, so only the JSON it
prints can fail. `notes_citation` needs a dash checkout beside the clone, so it is left out; every other check
reads only this repository.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

from devtools import release_check

REPO = Path(__file__).resolve().parents[1]
# `devtools` imports agent_tools; a python that never installed the project finds it only through these folders.
SOURCE_DIRS = [str(REPO / "src" / part) for part in ("tools", "graphs", "cartridges")]


def test_release_check_on_this_repository_reports_no_drift_outside_notes_citation():
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([*SOURCE_DIRS, os.environ.get("PYTHONPATH", "")])}
    done = subprocess.run(
        [sys.executable, "-m", "devtools", "release-check", "--json", "--manifest", str(REPO / "manifest.toml")],
        cwd=REPO, capture_output=True, text=True, timeout=300, env=env,
    )
    # A run that prints no JSON fails here with its exit code and stderr, not as a bare JSONDecodeError.
    assert done.stdout.strip(), f"release-check printed no JSON (exit {done.returncode}):\n{done.stderr}"
    out = json.loads(done.stdout)
    assert out["checks_run"] == len(release_check.CHECKS), done.stdout + done.stderr
    drifts = [d for d in out["drifts"] if d["check"] != "notes_citation"]
    assert drifts == [], drifts
