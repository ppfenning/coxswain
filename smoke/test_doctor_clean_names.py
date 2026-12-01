"""`cox setup doctor` judges the units' environment file for COXSWAIN_CLEAN_DENY on a lane host, end to end.

A real installed `cox`, a real profile, and an active hosts row with capacity for this machine. The row must read the
env file, never the doctor process's environment. The verdicts have unit tests in src/tools/tests/test_doctor_clean_names.py.
"""

import json
import socket
from dataclasses import replace

import psycopg

CHECK = "privacy check names"
NAMES = "acme|globex"


def _doctor(sandbox):
    done = sandbox.cox("setup", "doctor", "--json", timeout=300)
    row = next(r for r in json.loads(done.stdout)["rows"] if r["check"] == CHECK)
    return done, row


def test_the_row_judges_the_env_file_not_the_process_environment(sandbox):
    with psycopg.connect(sandbox.store_url, autocommit=True, connect_timeout=10) as conn:
        conn.execute("INSERT INTO hosts (name, ssh, capacity, state, beat_at, versions_json, updated_at, updated_by, "
                     "threads) VALUES (%s, '', 2, 'active', '', '{}', '', 'smoke', 1)", (socket.gethostname(),))
    env_file = sandbox.home / ".config" / "agent-tools" / "garage.env"
    env_file.write_text("OTHER=1\n", encoding="utf-8")

    done, row = _doctor(sandbox)
    assert row["ok"] is False
    assert "COXSWAIN_CLEAN_DENY" in row["detail"] and str(env_file) in row["detail"]
    assert done.returncode != 0

    shell = replace(sandbox, env={**sandbox.env, "COXSWAIN_CLEAN_DENY": NAMES})
    done, row = _doctor(shell)
    assert row["ok"] is False

    env_file.write_text(f"OTHER=1\nCOXSWAIN_CLEAN_DENY={NAMES}\n", encoding="utf-8")
    done, row = _doctor(sandbox)
    assert row["ok"] is True
    assert NAMES not in done.stdout
