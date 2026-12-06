"""pytest hooks that mark the tests the optional extras or a test Postgres un-skip, and fail any other skip.

CI's `unit` jobs install no extras and name no test database, so a test that reaches for pyarrow, pyiceberg or
another extra through `pytest.importorskip` or `importlib.util.find_spec`, or that reads COX_TEST_POSTGRES_URL or
COXSWAIN_TEST_PG_URL, skips there. The `extras` jobs install every extra and start a Postgres, and run only those
tests: `-m extras` instead of the whole suite again.

The marks come from source (`marks_for`): a test file that names one of those mechanisms gets `extras` on every test
in it, and one that names a test database's variable also gets `postgres`, which the extras jobs run serially, since
those tests pg_dump the test database. A test also gets the marks of every fixture it uses, from the fixture's own
source, so a conftest fixture that skips without a database (graphs' `store_url`) marks the tests on its database
param, and the marks a `skipif` reason earns (`reason_marks`), so a marker imported from another module marks the
tests it skips. A test can also carry `@pytest.mark.extras` (or `postgres`) by hand, for a skip none of that sees. A
test marked by mistake only runs twice.

The other direction is the guard, which fails every skip it cannot excuse (`unexcused`). With COX_EXTRAS_GUARD=unit,
as the `unit` jobs set it, a skip is excused when the test is marked `extras`, since the extras jobs run it, or when
its reason is on `ALLOWED_SKIPS`, a short list of skips no extra lifts. With COX_EXTRAS_GUARD=extras, as the extras
jobs set it, only `ALLOWED_SKIPS` excuses a skip: a test the extras jobs select must run there. So a test that skips
by any other route (`try: import pyarrow` and a `skipif` in its own words, say) fails `unit` until it is marked.

The proc check is a third hook. A test that passes a proc path to any call (`reads_proc`), directly, through a module
constant or through a helper of its own module, fails in setup unless it carries `linux_only`, whose skip the unit
guard excuses; macOS has no /proc. The check runs on every platform, so Linux CI catches the missing marker before a
macOS lane host does. It reads source, so it has limits: a name resolves only to a module-level string constant, and a
path held in a local or a parameter, a name that shadows a constant, or a join that starts with a non-proc `Path` is not
followed.

A suite's `tests/conftest.py` calls `register(config)` from its `pytest_configure`.
"""

from __future__ import annotations

import ast
import inspect
import os
import sys
import textwrap
from collections.abc import Mapping
from functools import cache
from pathlib import Path

import pytest

EXTRAS_SIGNS = ("importorskip(", "find_spec(")
POSTGRES_SIGNS = ("COX_TEST_POSTGRES_URL", "COXSWAIN_TEST_PG_URL")
# How the skips the extras lift read: importorskip's own message, a skip naming an optional extra, a missing database.
_SKIP_PHRASES = ("could not import", "optional extra", *POSTGRES_SIGNS)
MARKERS = (
    "extras: reaches for an optional extra or a test Postgres; the extras jobs run it (harness/extras_tests.py)",
    "postgres: reads a test Postgres; the extras jobs run it serially (harness/extras_tests.py)",
)
# The reason `linux_only` skips with. Not an extras skip: it holds none of the `_SKIP_PHRASES`.
LINUX_ONLY_REASON = "the test needs a Linux facility (the proc filesystem, systemd), which this platform lacks"
linux_only = pytest.mark.skipif(sys.platform != "linux", reason=LINUX_ONLY_REASON)
GUARD_FAILED = 1
GUARD_ENV = "COX_EXTRAS_GUARD"
GUARD_MODES = ("unit", "extras")
# The skips no extra and no test database lifts, so no job runs the test: (name, the whole reasons, why allowed).
# A reason is excused only when it is one of these exactly, so a reason that also names an extra is not.
ALLOWED_SKIPS = (
    ("rsync", ("rsync is required", "rsync is not installed", "rsync and git are required"),
     "the remote-fetch tests copy with rsync; a host without it cannot run them"),
    ("git", ("needs git", "no git on PATH"), "the test drives a real git; a host without git cannot run it"),
    ("setsid", ("needs util-linux setsid to escape the group",),
     "the test leaves its process group with util-linux setsid, which is Linux only"),
    ("root", ("root can write to any directory", "root reads files regardless of mode",
              "running as a user that ignores file modes", "root reads a mode-000 directory"),
     "a file-mode refusal does not hold for root"),
    ("win32", ("needs /bin/sh", "POSIX shells and process groups"), "POSIX-only behaviour, skipped on Windows"),
    ("ripgrep", ("ripgrep not installed",), "the digest test shells out to rg, which the CI image does not carry"),
    ("linux", (LINUX_ONLY_REASON,), "the test reads the proc filesystem or drives systemd, which macOS lacks"),
    ("sqlite dialect", ("the trigger statement is sqlite's; the exemption rule itself is dialect-free",),
     "a sqlite-only statement, skipped on a dialect test's postgres param"),
)


def marks_for(source: str) -> frozenset[str]:
    """The marks a test file's source earns: `postgres` implies `extras`."""
    postgres = any(sign in source for sign in POSTGRES_SIGNS)
    extras = postgres or any(sign in source for sign in EXTRAS_SIGNS)
    return frozenset({"extras"} if extras else set()) | frozenset({"postgres"} if postgres else set())


def reason_marks(reason: str) -> frozenset[str]:
    """The marks a skip's reason earns: `extras` for any skip an extra or a database lifts, `postgres` for a database."""
    if not is_extras_skip(reason):
        return frozenset()
    return frozenset({"extras", "postgres"} if any(sign in reason for sign in POSTGRES_SIGNS) else {"extras"})


def is_extras_skip(reason: str) -> bool:
    """Whether a skip's reason is one an installed extra or a named test database would lift."""
    return any(phrase in reason for phrase in _SKIP_PHRASES)


def allowed_skip(reason: str) -> str | None:
    """The `ALLOWED_SKIPS` name whose wording is the skip's whole reason, or None."""
    return next((name for name, reasons, _ in ALLOWED_SKIPS if reason.strip() in reasons), None)


def unexcused(skips: list[tuple[str, str, frozenset[str]]], mode: str) -> list[str]:
    """`<nodeid>: <reason>` for each (nodeid, reason, marks) skip the guard fails in `mode` (`unit` or `extras`)."""
    return [
        f"{nodeid}: {reason}"
        for nodeid, reason, marks in skips
        if allowed_skip(reason) is None and not (mode == "unit" and "extras" in marks)
    ]


def reads_proc(source: str, constants: Mapping[str, str]) -> bool:
    """Whether `source` passes a proc path (`/proc` or `/proc/...`) as an argument to any call: `Path`, `open`,
    `os.listdir`, `os.path.exists`. A proc path is a string, an f-string or a `/` join that starts with one, or a name
    `constants` maps to one. A dict key, a docstring or the message of a `raise` is not a read."""
    try:
        tree = ast.parse(textwrap.dedent(source))
    except SyntaxError:
        return False
    return any(
        isinstance(node, ast.Call) and any(_is_proc_string(arg, constants) for arg in node.args)
        for node in _outside_raise(tree)
    )


def _outside_raise(node: ast.AST):
    for child in ast.iter_child_nodes(node):
        if not isinstance(child, ast.Raise):
            yield child
            yield from _outside_raise(child)


def _is_proc_string(arg: ast.expr, constants: Mapping[str, str]) -> bool:
    if isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Div):
        return _is_proc_string(arg.left, constants)
    if isinstance(arg, ast.Name):
        return _is_proc_path(constants.get(arg.id, ""))
    head = arg.values[0] if isinstance(arg, ast.JoinedStr) and arg.values else arg
    return isinstance(head, ast.Constant) and isinstance(head.value, str) and _is_proc_path(head.value)


def _is_proc_path(text: str) -> bool:
    return text == "/proc" or text.startswith("/proc/")


def has_linux_marker(skipifs) -> bool:
    """Whether any of these `skipif` marks carries `LINUX_ONLY_REASON`."""
    return any(mark.kwargs.get("reason") == LINUX_ONLY_REASON for mark in skipifs)


def _called_names(source: str) -> frozenset[str]:
    try:
        tree = ast.parse(textwrap.dedent(source))
    except SyntaxError:
        return frozenset()
    return frozenset(
        node.func.id for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    )


@cache
def reads_proc_through(func) -> bool:
    """Whether `func`, or a function of its own module that it calls by name (at any depth), reads the proc filesystem.

    A read made inside another module (the doctor's mountinfo read in `agent_tools.cli_doctor`) is not followed. Names
    resolve by bare name against the module's string globals, so a local or parameter that shares a constant's name is
    misread and a path held in a local is missed."""
    seen, pending = set(), [func]
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        try:
            source = inspect.getsource(current)
        except (OSError, TypeError):
            continue
        scope = getattr(current, "__globals__", {})
        if reads_proc(source, {name: value for name, value in scope.items() if isinstance(value, str)}):
            return True
        pending.extend(
            helper for name in _called_names(source)
            if inspect.isfunction(helper := scope.get(name)) and helper.__module__ == current.__module__
        )
    return False


_UNSET = object()


def fixture_param_marks(marks: frozenset[str], param: object = _UNSET) -> frozenset[str]:
    """A fixture's marks as one test earns them. A fixture parametrized by backend (graphs' `store_url`: sqlite and
    postgres) skips only its database param, so a test on another param earns none: it runs, and passes, in `unit`."""
    if param is _UNSET or "postgres" not in marks:
        return marks
    return marks if any(word in str(param).lower() for word in ("postgres", "pg")) else frozenset()


@cache
def _file_marks(path: Path) -> frozenset[str]:
    try:
        return marks_for(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return frozenset()


@cache
def _fixture_marks(func) -> frozenset[str]:
    try:
        return marks_for(inspect.getsource(func))
    except (OSError, TypeError):
        return frozenset()


def _item_marks(item) -> frozenset[str]:
    """The file's marks, those of every fixture the test uses, and those its `skipif` reasons earn."""
    marks = _file_marks(Path(item.path))
    for skipif in item.iter_markers("skipif"):
        marks |= reason_marks(str(skipif.kwargs.get("reason", "")))
    fixtures = getattr(item, "_fixtureinfo", None)
    params = getattr(getattr(item, "callspec", None), "params", {})
    for name, definitions in (fixtures.name2fixturedefs.items() if fixtures is not None else ()):
        for definition in definitions:
            marks |= fixture_param_marks(_fixture_marks(definition.func), params.get(name, _UNSET))
    return marks


def _reason(report) -> str:
    longrepr = report.longrepr
    reason = str(longrepr[2]) if isinstance(longrepr, tuple) and len(longrepr) == 3 else str(longrepr)
    return reason.removeprefix("Skipped: ")


class _Plugin:
    def __init__(self, config) -> None:
        self.config = config
        self.skips: list[tuple[str, str, frozenset[str]]] = []
        self.controller = not hasattr(config, "workerinput")

    def pytest_runtest_setup(self, item) -> None:
        func = getattr(item, "function", None)
        fixtures = getattr(item, "_fixtureinfo", None)
        definitions = [d for found in (fixtures.name2fixturedefs.values() if fixtures is not None else ()) for d in found]
        funcs = [func, *(definition.func for definition in definitions)] if func is not None else []
        if any(reads_proc_through(f) for f in funcs) and not has_linux_marker(item.iter_markers("skipif")):
            pytest.fail(
                f"{item.nodeid} reads the proc filesystem, which macOS lacks (a literal or module-constant proc path "
                "passed to a call): apply @linux_only from harness.extras_tests",
                pytrace=False,
            )

    def pytest_itemcollected(self, item) -> None:
        for name in sorted(_item_marks(item)):
            item.add_marker(name)

    def _record(self, report) -> None:
        if not (self.controller and report.skipped) or hasattr(report, "wasxfail"):  # an xfail reports as skipped
            return
        nodeid = report.nodeid
        # a test's report carries the marks it was collected with; a module skipped at import has only its file's
        marks = _file_marks(self.config.rootpath / nodeid.split("::")[0])
        marks |= frozenset(name for name in ("extras", "postgres") if name in getattr(report, "keywords", {}))
        self.skips.append((nodeid, _reason(report), marks))

    def pytest_runtest_logreport(self, report) -> None:
        if report.when == "setup" or report.when == "call":
            self._record(report)

    def pytest_collectreport(self, report) -> None:
        self._record(report)

    def pytest_sessionfinish(self, session) -> None:
        mode = os.environ.get(GUARD_ENV, "")
        if not self.controller or not mode:
            return
        reporter = self.config.pluginmanager.get_plugin("terminalreporter")
        if mode not in GUARD_MODES:
            if reporter is not None:
                reporter.write_line(f"extras guard: {GUARD_ENV} must be one of {', '.join(GUARD_MODES)}, not {mode!r}")
            session.exitstatus = GUARD_FAILED
            return
        failed = unexcused(self.skips, mode)
        if reporter is not None:
            reporter.write_line(f"extras guard ({mode}): {len(self.skips)} skipped, {len(failed)} not excused")
            for line in failed:
                reporter.write_line(f"  {line} (mark it extras, or name its reason in ALLOWED_SKIPS)")
        if failed:
            session.exitstatus = GUARD_FAILED


def register(config) -> None:
    """Add the marks and the guard to this session, once."""
    if config.pluginmanager.has_plugin("extras_tests"):
        return
    for line in MARKERS:
        config.addinivalue_line("markers", line)
    config.pluginmanager.register(_Plugin(config), "extras_tests")
