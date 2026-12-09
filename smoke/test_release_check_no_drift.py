"""`devtools release-check` on this repository reports no drift, run as the real command.

The exit code says nothing here: `_release_check` returns 0 whether or not it found drift, so only the JSON it
prints can fail. `notes_citation` needs a dash checkout beside the clone, so it is left out; every other check
reads only this repository.

Not everything here reads dash at the manifest pin. Only the `versions` row does, through `git show <pin>:Cargo.toml`
(see smoke/test_release_check_dash_pin.py). `gather_notes_facts` still reads git history in the host's dash
checkout, so `notes_citation` can drift with the host and stays filtered out below. `gather_page_facts` reads
publish.yml, pyproject.toml and README.md from the host's dash checkout and runs `uv build` there, but only when
publish.yml exists; unknown: whether dash carries a publish.yml, so whether any row of it can differ by host.
"""

import json
import subprocess
import sys
from pathlib import Path

from devtools import release_check

REPO = Path(__file__).resolve().parents[1]


def test_release_check_on_this_repository_reports_no_drift_outside_notes_citation():
    done = subprocess.run(
        [sys.executable, "-m", "devtools", "release-check", "--json", "--manifest", str(REPO / "manifest.toml")],
        cwd=REPO, capture_output=True, text=True, timeout=300,
    )
    # A run that prints no JSON fails here with its exit code and stderr, not as a bare JSONDecodeError.
    assert done.stdout.strip(), f"release-check printed no JSON (exit {done.returncode}):\n{done.stderr}"
    out = json.loads(done.stdout)
    assert out["checks_run"] == len(release_check.CHECKS), done.stdout + done.stderr
    drifts = [d for d in out["drifts"] if d["check"] != "notes_citation"]
    assert drifts == [], drifts
