"""`devtools release-check` on this repository reports no drift, run as the real command.

The exit code says nothing here: `_release_check` returns 0 whether or not it found drift, so only the JSON it
prints can fail. `notes_citation` needs a dash checkout beside the clone, so it is left out; every other check
reads only this repository.

The child runs with this tree's source roots ahead of everything on its path. Without them it imports `agent_tools`
from whatever the python's editable install maps, which may be another checkout.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

from devtools import release_check
from devtools.tree_imports import source_paths

REPO = Path(__file__).resolve().parents[1]


def test_release_check_on_this_repository_reports_no_drift_outside_notes_citation():
    path = os.pathsep.join([*source_paths(REPO), *filter(None, [os.environ.get("PYTHONPATH")])])
    done = subprocess.run(
        [sys.executable, "-m", "devtools", "release-check", "--json", "--manifest", str(REPO / "manifest.toml")],
        cwd=REPO, capture_output=True, text=True, timeout=300, env={**os.environ, "PYTHONPATH": path},
    )
    assert done.stdout, done.stderr
    out = json.loads(done.stdout)
    assert out["checks_run"] == len(release_check.CHECKS), done.stdout + done.stderr
    drifts = [d for d in out["drifts"] if d["check"] != "notes_citation"]
    assert drifts == [], drifts
