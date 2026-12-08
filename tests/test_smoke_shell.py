"""The smoke suite's shell, where it needs no sandbox: no Postgres, no install, no `cox`.

`gh_replay.real_tool` resolving a mise or asdf shim (moved from smoke/test_contract_gh.py, which keeps the tests that
run the real `gh`), and the conftest's refusal to load packages from anywhere but this tree (the guard that replaced
smoke/test_imports_this_tree.py). Real files and real processes; nothing is replaced.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from smoke import gh_replay, plan

ROOT = Path(__file__).resolve().parents[1]


def _executable(path, text):
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def test_a_mise_shim_resolves_to_the_binary_mise_names(tmp_path):
    # A real shim layout: shims/uv links to an executable named `mise`, which answers `which uv` as mise does.
    real = _executable(tmp_path / "real-uv", "#!/bin/sh\nexit 0\n")
    mise = _executable(tmp_path / "mise", f'#!/bin/sh\n[ "$1 $2" = "which uv" ] && echo {real} && exit 0\nexit 2\n')
    (tmp_path / "shims").mkdir()
    (tmp_path / "shims" / "uv").symlink_to(mise)
    assert gh_replay.real_tool("uv", str(tmp_path / "shims" / "uv")) == str(real)


def test_a_shim_mise_cannot_resolve_fails_with_mises_stderr(tmp_path):
    mise = _executable(tmp_path / "mise", "#!/bin/sh\necho 'uv is not installed' >&2\nexit 1\n")
    (tmp_path / "uv").symlink_to(mise)
    with pytest.raises(RuntimeError, match="uv is not installed"):
        gh_replay.real_tool("uv", str(tmp_path / "uv"))


def test_an_asdf_shim_resolves_to_the_binary_asdf_names(tmp_path, monkeypatch):
    # asdf shims are scripts in a `shims` folder, not links to asdf; `asdf which uv` names the real file.
    real = _executable(tmp_path / "real-uv", "#!/bin/sh\nexit 0\n")
    (tmp_path / ".asdf" / "shims").mkdir(parents=True)
    shim = _executable(tmp_path / ".asdf" / "shims" / "uv", "#!/bin/sh\nexec asdf exec uv \"$@\"\n")
    (tmp_path / "bin").mkdir()
    _executable(tmp_path / "bin" / "asdf", f'#!/bin/sh\n[ "$1 $2" = "which uv" ] && echo {real} && exit 0\nexit 2\n')
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("ASDF_DATA_DIR", str(tmp_path / ".asdf"))
    assert gh_replay.real_tool("uv", str(shim)) == str(real)


def test_an_asdf_shim_asdf_cannot_resolve_fails_with_asdfs_stderr(tmp_path, monkeypatch):
    (tmp_path / ".asdf" / "shims").mkdir(parents=True)
    shim = _executable(tmp_path / ".asdf" / "shims" / "uv", "#!/bin/sh\nexit 0\n")
    (tmp_path / "bin").mkdir()
    _executable(tmp_path / "bin" / "asdf", "#!/bin/sh\necho 'No version is set for uv' >&2\nexit 1\n")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("ASDF_DATA_DIR", str(tmp_path / ".asdf"))
    with pytest.raises(RuntimeError, match="No version is set for uv"):
        gh_replay.real_tool("uv", str(shim))


def test_an_asdf_shim_with_no_asdf_on_path_is_returned_unchanged(tmp_path, monkeypatch):
    (tmp_path / ".asdf" / "shims").mkdir(parents=True)
    (tmp_path / "empty").mkdir()
    shim = _executable(tmp_path / ".asdf" / "shims" / "uv", "#!/bin/sh\nexit 0\n")
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setenv("ASDF_DATA_DIR", str(tmp_path / ".asdf"))
    assert gh_replay.real_tool("uv", str(shim)) == str(shim)


def test_an_edge_machines_path_holds_the_real_uv_folder_and_not_the_shim_folder(tmp_path):
    (tmp_path / "real").mkdir()
    real = _executable(tmp_path / "real" / "uv", "#!/bin/sh\nexit 0\n")
    mise = _executable(tmp_path / "mise", f'#!/bin/sh\n[ "$1 $2" = "which uv" ] && echo {real} && exit 0\nexit 2\n')
    (tmp_path / "shims").mkdir()
    (tmp_path / "shims" / "uv").symlink_to(mise)
    uv = gh_replay.real_tool("uv", str(tmp_path / "shims" / "uv"))
    entries = plan.edge_path("/h/.local/bin", "/i/bin:/usr/bin", str(Path(uv).parent)).split(":")
    assert entries == ["/h/.local/bin", "/i/bin", "/usr/bin", str(tmp_path / "real")]
    assert str(tmp_path / "shims") not in entries


def test_a_plain_gh_binary_is_its_own_answer(tmp_path):
    gh = _executable(tmp_path / "gh", "#!/bin/sh\nexit 0\n")
    assert gh_replay.real_tool("gh", str(gh)) == str(gh)


def test_the_committed_timings_name_every_smoke_file_and_no_deleted_one():
    """The shards fall back gracefully on a file with no recorded seconds (`plan.file_weights`), so nothing else would
    notice a stale timings file: this does. A forge-only file is named too, at 0 (`plan.file_seconds`)."""
    timings = plan.read_timings((ROOT / "smoke" / plan.TIMINGS_FILE).read_text(encoding="utf-8"))
    files = {f"smoke/{path.name}" for path in (ROOT / "smoke").glob("test_*.py")}
    regenerate = f'regenerate it: {plan.TIMINGS_ENV}=smoke/{plan.TIMINGS_FILE} pytest -p smoke.timings -m "not forge" smoke'
    assert sorted(files - timings.keys()) == [], f"smoke files with no recorded seconds; {regenerate}"
    assert sorted(timings.keys() - files) == [], f"{plan.TIMINGS_FILE} names deleted files; drop them or {regenerate}"


def _collect_smoke(pythonpath: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": pythonpath}
    return subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "smoke"],
                          cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)


def test_a_stale_checkout_ahead_on_the_path_does_not_shadow_this_tree(tmp_path: Path) -> None:
    """A chair lane's failure, rebuilt: an older checkout's packages sit ahead of this tree on the path, and its `core`
    has a `jsontypes` without `conform`, as the stale checkout's did. The smoke conftest still loads, and its guard
    finds agent_tools, harness and core in this tree."""
    stale = tmp_path / "stale-checkout"
    for name in ("agent_tools", "harness", "core"):
        (stale / name).mkdir(parents=True)
        (stale / name / "__init__.py").write_text(f'"""A stale checkout\'s {name}."""\n')
    (stale / "core" / "jsontypes.py").write_text('"""A stale checkout\'s jsontypes: no `conform`."""\n')
    inherited = os.environ.get("PYTHONPATH", "")
    done = _collect_smoke(os.pathsep.join(p for p in (str(stale), inherited) if p))
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-2000:]


def _ignore(folder: str, names: list[str]) -> set[str]:
    return {name for name in names if name in {"tests", "__pycache__"}}


def test_the_conftest_refuses_a_tree_whose_path_fix_no_longer_covers_harness_and_core(tmp_path: Path) -> None:
    """The guard pinned: a copy of this tree whose path fix (`devtools.tree_imports`) puts only src/tools ahead (the
    fix as it first was), with a stale checkout ahead of it on the path that holds real, importable copies of `harness`
    and `core`. Every import succeeds, so only the guard can refuse it, and it must, naming the package and this tree's
    src/ folder."""
    tree, stale = tmp_path / "tree", tmp_path / "stale-checkout"
    shutil.copytree(ROOT / "src" / "tools" / "agent_tools", tree / "src" / "tools" / "agent_tools", ignore=_ignore)
    shutil.copytree(ROOT / "smoke", tree / "smoke", ignore=lambda folder, names: {n for n in names if n.startswith("test_")})
    shutil.copytree(ROOT / "devtools", tree / "devtools", ignore=_ignore)
    shutil.copytree(ROOT / "src" / "graphs" / "harness", stale / "harness", ignore=_ignore)
    shutil.copytree(ROOT / "src" / "cartridges" / "core", stale / "core", ignore=_ignore)
    fixer = tree / "devtools" / "tree_imports.py"
    fix = 'SOURCE_ROOTS = ("tools", "graphs", "cartridges")'
    assert fix in fixer.read_text(encoding="utf-8")
    fixer.write_text(fixer.read_text(encoding="utf-8").replace(fix, 'SOURCE_ROOTS = ("tools",)'), encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(stale)}
    done = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "smoke"],
                          cwd=tree, env=env, capture_output=True, text=True, timeout=120)
    found = (stale / "harness" / "__init__.py").resolve()
    assert done.returncode not in (0, 5), done.stdout[-2000:] + done.stderr[-2000:]
    assert f"harness imported from {found}, not from this tree's src/graphs" in done.stdout + done.stderr, done.stdout[-2000:]
