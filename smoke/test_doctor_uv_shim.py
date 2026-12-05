"""`cox setup doctor` warns when `uv` on PATH is a version-manager shim, and does not fail for it.

A shim run under another HOME tries to install uv and can fail on the network. The row is advisory: a hand-run
doctor on a shimmed machine exits as it did without the shim (the judgement has unit tests in test_doctor.py).
The bare sandbox has no profile, so the doctor's exit code is already 1 for unrelated rows; the shim is judged by
what it changes, not by the absolute code.
"""

import json
import stat
import subprocess

DOCTOR_TIMEOUT_S = 300


def _doctor(sandbox, path: str, asdf_dir) -> tuple[int, dict[str, dict]]:
    """`cox setup doctor --json` as a person runs it in a shell: the sandbox env with `path` as PATH and the asdf data
    dir set to `asdf_dir`."""
    done = subprocess.run([str(sandbox.install.cox), "setup", "doctor", "--json"],
                          env={**sandbox.env, "PATH": path, "ASDF_DATA_DIR": str(asdf_dir)},
                          cwd=sandbox.home, capture_output=True, text=True, timeout=DOCTOR_TIMEOUT_S)
    return done.returncode, {row["check"]: row for row in json.loads(done.stdout)["rows"]}


def test_a_hand_run_doctor_warns_on_a_shimmed_uv_and_does_not_fail_for_it(sandbox, tmp_path):
    shims = tmp_path / ".asdf" / "shims"
    shims.mkdir(parents=True)
    shim = shims / "uv"
    shim.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    shim.chmod(shim.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)

    bare_rc, bare = _doctor(sandbox, sandbox.env["PATH"], tmp_path / ".asdf")
    shimmed_rc, shimmed = _doctor(sandbox, f"{shims}:{sandbox.env['PATH']}", tmp_path / ".asdf")

    assert bare["uv shim"]["ok"] is True and "warn" not in bare["uv shim"], bare["uv shim"]
    assert shimmed["uv shim"]["ok"] is True and shimmed["uv shim"]["warn"] is True, shimmed["uv shim"]
    assert str(shim) in shimmed["uv shim"]["detail"]
    assert shimmed_rc == bare_rc
    assert {c for c, row in shimmed.items() if not row["ok"]} == {c for c, row in bare.items() if not row["ok"]}
