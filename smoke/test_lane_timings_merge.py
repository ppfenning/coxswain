"""The smoke/timings.json merge driver, reached through the real lander.

Two phases cut from one `main` each add their own `smoke/test_*.py` key at the same sorted spot of `smoke/timings.json`,
which `.gitattributes` names `merge=timings`. Real `cox lander adopt --apply` merges the first and `cox lander once` the
second into `init/ship`, against a real clone of a real bare origin. The lander sets the driver itself, from the copy
inside the installed `harness` package, so a lane that could not find the script would stop on the conflict here.
"""

from __future__ import annotations

from pathlib import Path

from smoke.test_lander_lanes import _git, _origin_git, _profile_with_cartridge, _repository
from smoke.test_lander_push import _task_files

BASE = '{\n  "smoke/test_a.py": 1.0,\n  "smoke/test_z.py": 3.0\n}\n'
UNION = ('{\n  "smoke/test_a.py": 1.0,\n  "smoke/test_p1.py": 2.0,\n  "smoke/test_p2.py": 2.0,\n'
         '  "smoke/test_z.py": 3.0\n}\n')


def _phase(sandbox, repo: Path, phase: str) -> str:
    """`epic/ship/<phase>` cut from main, adding its own key between test_a and test_z, and pushed. Its tip."""
    branch = f"epic/ship/{phase}"
    _git(sandbox, repo, "checkout", "--quiet", "-b", branch, "main")
    (repo / "smoke" / "timings.json").write_text(
        f'{{\n  "smoke/test_a.py": 1.0,\n  "smoke/test_{phase}.py": 2.0,\n  "smoke/test_z.py": 3.0\n}}\n', encoding="utf-8")
    _git(sandbox, repo, "add", "smoke/timings.json")
    _git(sandbox, repo, "commit", "--quiet", "-m", f"ship: {phase}")
    _git(sandbox, repo, "push", "--quiet", "origin", branch)
    _git(sandbox, repo, "checkout", "--quiet", "main")
    return _git(sandbox, repo, "rev-parse", branch)


def test_two_phases_that_each_add_a_timings_key_land_as_their_union(sandbox, tmp_path):
    _profile_with_cartridge(sandbox, tmp_path, gate="ticket")
    repo, origin = _repository(sandbox, tmp_path, "app", "exit 0\n")
    (repo / "smoke").mkdir()
    (repo / ".gitattributes").write_text("smoke/timings.json merge=timings\n", encoding="utf-8")
    (repo / "smoke" / "timings.json").write_text(BASE, encoding="utf-8")
    _git(sandbox, repo, "add", "--all")
    _git(sandbox, repo, "commit", "--quiet", "-m", "timings")
    _git(sandbox, repo, "push", "--quiet", "origin", "main")
    p1, p2 = _phase(sandbox, repo, "p1"), _phase(sandbox, repo, "p2")

    _task_files(sandbox, p1=p1)
    first = sandbox.cox("lander", "adopt", "--apply", "ship")
    assert first.returncode == 0 and "phase p1 of ship merged into init/ship" in first.stdout, first.stdout + first.stderr
    _task_files(sandbox, p1=p1, p2=p2)
    second = sandbox.cox("lander", "once")

    assert second.returncode == 0 and "phase p2 of ship merged into init/ship" in second.stdout, second.stdout + second.stderr
    merged = _origin_git(sandbox, origin, "show", "refs/heads/init/ship:smoke/timings.json").stdout
    assert merged == UNION
