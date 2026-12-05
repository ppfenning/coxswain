"""A build that returns nothing because its base lacks the ticket's files is `stale_base`, not `no_work`."""

# ruff: noqa: F811  (cart and repo are imported fixtures that each test takes by name)

from __future__ import annotations

from datetime import UTC, datetime

from harness.store_migrate import open_store
from harness.store_write import Store
from runner.protocol import RunnerError
from tests.test_epic_driver import (  # noqa: F401 -- cart and repo are fixtures
    Runner,
    cart,
    drive,
    git,
    initiative,
    repo,
)

TASK = "t1-probe"


class FailingBuild(Runner):
    """Every build call raises `message`, the way the runner reports a build that produced no patch."""

    def __init__(self, message: str) -> None:
        super().__init__({})
        self.message = message

    def run(self, *, role, **kw):
        if role == "build":
            raise RunnerError(self.message)
        return super().run(role=role, **kw)


class CountingFailingBuild(FailingBuild):
    """A FailingBuild that counts its build calls, so a free retry would show."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.builds = 0

    def run(self, *, role, **kw):
        if role == "build":
            with self.lock:
                self.builds += 1
        return super().run(role=role, **kw)


def _one_task(surfaces: list[str], body: str = "read the vendor schema") -> dict:
    work = initiative(two_phases=False)
    probe = {**work["items"][0], "surfaces": surfaces, "body": body}
    return {**work, "items": [probe]}


def _quarantine_of(repo, cart, tmp_path, message: str, surfaces: list[str]):
    store = Store(open_store("sqlite:///:memory:", datetime.now(UTC).isoformat()))
    result, _ = drive(
        repo, cart, tmp_path, runner=FailingBuild(message), work=_one_task(surfaces), store=store, run_id="epic-stale"
    )
    entry = next(q for q in result["quarantined"] if q["id"] == TASK)
    attempt = store.conn.query_one(f"SELECT kind, cause FROM attempts WHERE task_id = '{TASK}'")
    return entry, attempt


def test_a_patch_empty_build_whose_surface_is_absent_is_the_ticket_s(repo, cart, tmp_path) -> None:
    # One surface exists, so the surface preflight passes; the other is missing from the level worktree.
    store = Store(open_store("sqlite:///:memory:", datetime.now(UTC).isoformat()))
    runner = CountingFailingBuild("node 'build' failed: patch_empty")
    work = _one_task(["README.md", "src/absent_module.py"])
    result, _ = drive(repo, cart, tmp_path, runner=runner, work=work, store=store, run_id="epic-absent")

    entry = next(q for q in result["quarantined"] if q["id"] == TASK)
    assert entry["kind"] == "stale_base"
    assert entry["reason"].startswith("missing target:")
    assert "src/absent_module.py" in entry["reason"]
    assert "patch_kept" not in entry
    attempt = store.conn.query_one(f"SELECT kind, cause FROM attempts WHERE task_id = '{TASK}'")
    assert tuple(attempt) == ("stale_base", "ticket")
    assert runner.builds == 1


class LandingBuild(CountingFailingBuild):
    """Commits `path` to the default branch of `repo` on the first build, after the phase base was cut, then fails."""

    def __init__(self, message: str, repo, path: str) -> None:
        super().__init__(message)
        self.repo, self.path = repo, path

    def run(self, *, role, **kw):
        if role == "build" and self.builds == 0:
            (self.repo / self.path).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / self.path).write_text("landed\n", encoding="utf-8")
            git("add", "-A", cwd=self.repo)
            git("commit", "-qm", "land after the base was cut", cwd=self.repo)
        return super().run(role=role, **kw)


def test_a_patch_empty_build_whose_file_the_default_branch_gained_is_the_base_s(repo, cart, tmp_path) -> None:
    store = Store(open_store("sqlite:///:memory:", datetime.now(UTC).isoformat()))
    runner = LandingBuild("node 'build' failed: patch_empty", repo, "src/landed_later.py")
    work = _one_task(["README.md", "src/landed_later.py"])
    result, _ = drive(repo, cart, tmp_path, runner=runner, work=work, store=store, run_id="epic-landed-later")

    entry = next(q for q in result["quarantined"] if q["id"] == TASK)
    assert entry["kind"] == "stale_base"
    assert entry["reason"] == f"{TASK}: the build base predates files the ticket needs: src/landed_later.py"
    attempt = store.conn.query_one(f"SELECT kind, cause FROM attempts WHERE task_id = '{TASK}'")
    assert tuple(attempt) == ("stale_base", "harness")


def test_a_patch_empty_build_whose_files_all_exist_stays_no_work(repo, cart, tmp_path) -> None:
    entry, attempt = _quarantine_of(repo, cart, tmp_path, "node 'build' failed: patch_empty", ["README.md"])

    assert entry["kind"] == "no_work"
    assert attempt[0] == "no_work"


def test_a_failure_that_is_not_patch_empty_stays_no_work_with_a_missing_file(repo, cart, tmp_path) -> None:
    surfaces = ["README.md", "src/absent_module.py"]
    entry, attempt = _quarantine_of(repo, cart, tmp_path, "provider-side safeguard error", surfaces)

    assert entry["kind"] == "no_work"
    assert attempt[0] == "no_work"


def test_a_patch_empty_build_on_another_repository_s_file_is_the_ticket_s(repo, cart, tmp_path) -> None:
    # The run drives a repository whose key is coxswain; src/ui/ belongs to coxswain-dash.
    own = repo.parent / "coxswain"
    repo.rename(own)
    store = Store(open_store("sqlite:///:memory:", datetime.now(UTC).isoformat()))
    runner = CountingFailingBuild("node 'build' failed: patch_empty")
    work = _one_task(["README.md", "src/ui/regatta.rs"])
    result, _ = drive(own, cart, tmp_path, runner=runner, work=work, store=store, run_id="epic-wrong-repo")

    entry = next(q for q in result["quarantined"] if q["id"] == TASK)
    assert entry["kind"] == "stale_base"
    assert entry["reason"].startswith("wrong repository:")
    assert "src/ui/regatta.rs" in entry["reason"]
    assert "coxswain-dash" in entry["reason"]
    attempt = store.conn.query_one(f"SELECT kind, cause FROM attempts WHERE task_id = '{TASK}'")
    assert tuple(attempt) == ("stale_base", "ticket")
    assert runner.builds == 1


def _command_task(body: str) -> dict:
    return _one_task(["src/new_thing.py (new)"], body=body)


def test_a_patch_empty_build_adding_a_command_no_file_holds_stays_no_work(repo, cart, tmp_path) -> None:
    store = Store(open_store("sqlite:///:memory:", datetime.now(UTC).isoformat()))
    runner = FailingBuild("node 'build' failed: patch_empty")
    work = _command_task("Add `cox zzqx frobnicate widgets` to the installer.")
    result, _ = drive(repo, cart, tmp_path, runner=runner, work=work, store=store, run_id="epic-added-command")

    entry = next(q for q in result["quarantined"] if q["id"] == TASK)
    assert entry["kind"] == "no_work"
    attempt = store.conn.query_one(f"SELECT kind, cause FROM attempts WHERE task_id = '{TASK}'")
    assert attempt[0] == "no_work"


def test_a_patch_empty_build_using_a_command_no_file_holds_is_the_ticket_s(repo, cart, tmp_path) -> None:
    store = Store(open_store("sqlite:///:memory:", datetime.now(UTC).isoformat()))
    runner = CountingFailingBuild("node 'build' failed: patch_empty")
    work = _command_task("Check the units that `cox zzqx frobnicate widgets` writes.")
    result, _ = drive(repo, cart, tmp_path, runner=runner, work=work, store=store, run_id="epic-missing-command")

    entry = next(q for q in result["quarantined"] if q["id"] == TASK)
    assert entry["kind"] == "stale_base"
    assert entry["reason"].startswith("missing target:")
    assert "cox zzqx frobnicate widgets" in entry["reason"]
    attempt = store.conn.query_one(f"SELECT kind, cause FROM attempts WHERE task_id = '{TASK}'")
    assert tuple(attempt) == ("stale_base", "ticket")
    assert runner.builds == 1


SMOKE_UNITS = (
    'assert agent["ProgramArguments"][-7:] == ["worker", "--kind", kind, "--label", "chair", "--profile", str(profile)]\n'
    + "\n" * 15
    + 'status = _cox(install, env, home, "chair", "service", "--install", "--queues", "--label", "chair")\n'
)


def test_a_smoke_file_quoting_the_words_does_not_make_a_missing_command_present(repo, cart, tmp_path) -> None:
    (repo / "smoke").mkdir()
    (repo / "smoke" / "test_units_stub.py").write_text(SMOKE_UNITS, encoding="utf-8")
    git("add", "-A", cwd=repo)
    git("commit", "-qm", "a smoke test that quotes worker and service", cwd=repo)
    store = Store(open_store("sqlite:///:memory:", datetime.now(UTC).isoformat()))
    runner = CountingFailingBuild("node 'build' failed: patch_empty")
    work = _command_task("Check the units that `cox worker service` writes.")
    result, _ = drive(repo, cart, tmp_path, runner=runner, work=work, store=store, run_id="epic-smoke-quoted")

    entry = next(q for q in result["quarantined"] if q["id"] == TASK)
    assert entry["kind"] == "stale_base"
    assert entry["reason"].startswith("missing target:")
    assert "cox worker service" in entry["reason"]
    attempt = store.conn.query_one(f"SELECT kind, cause FROM attempts WHERE task_id = '{TASK}'")
    assert tuple(attempt) == ("stale_base", "ticket")
    assert runner.builds == 1


def test_a_patch_empty_build_naming_a_command_a_tracked_file_holds_stays_no_work(repo, cart, tmp_path) -> None:
    (repo / "held_stub.py").write_text('add_parser("import")\nadd_parser("pathlib")\n', encoding="utf-8")
    git("add", "-A", cwd=repo)
    git("commit", "-qm", "held command", cwd=repo)
    work = _command_task("Add `cox import pathlib` to the installer.")
    store = Store(open_store("sqlite:///:memory:", datetime.now(UTC).isoformat()))
    runner = FailingBuild("node 'build' failed: patch_empty")
    result, _ = drive(repo, cart, tmp_path, runner=runner, work=work, store=store, run_id="epic-held-command")

    entry = next(q for q in result["quarantined"] if q["id"] == TASK)
    assert entry["kind"] == "no_work"
    attempt = store.conn.query_one(f"SELECT kind, cause FROM attempts WHERE task_id = '{TASK}'")
    assert attempt[0] == "no_work"


def test_a_patch_empty_build_using_a_nested_command_the_cli_registers_stays_no_work(repo, cart, tmp_path) -> None:
    # The words of `cox host beat` sit on separate lines of one file, as the real CLI registers them.
    (repo / "cli_stub.py").write_text(
        'host = commands.add_parser("host", help="list hosts")\n'
        'beat = host_actions.add_parser("beat", help="stamp a time")\n',
        encoding="utf-8",
    )
    git("add", "-A", cwd=repo)
    git("commit", "-qm", "nested command", cwd=repo)
    store = Store(open_store("sqlite:///:memory:", datetime.now(UTC).isoformat()))
    runner = FailingBuild("node 'build' failed: patch_empty")
    work = _command_task("Check what `cox host beat` stamps.")
    result, _ = drive(repo, cart, tmp_path, runner=runner, work=work, store=store, run_id="epic-nested-command")

    entry = next(q for q in result["quarantined"] if q["id"] == TASK)
    assert entry["kind"] == "no_work"
    attempt = store.conn.query_one(f"SELECT kind, cause FROM attempts WHERE task_id = '{TASK}'")
    assert attempt[0] == "no_work"


def test_a_patch_empty_build_naming_a_command_only_a_docstring_mentions_is_the_ticket_s(repo, cart, tmp_path) -> None:
    (repo / "ddl_stub.py").write_text('"""`workers` is one row per worker service."""\n', encoding="utf-8")
    git("add", "-A", cwd=repo)
    git("commit", "-qm", "prose only", cwd=repo)
    store = Store(open_store("sqlite:///:memory:", datetime.now(UTC).isoformat()))
    runner = CountingFailingBuild("node 'build' failed: patch_empty")
    work = _command_task("Check the units that `cox worker service` writes.")
    result, _ = drive(repo, cart, tmp_path, runner=runner, work=work, store=store, run_id="epic-prose-command")

    entry = next(q for q in result["quarantined"] if q["id"] == TASK)
    assert entry["kind"] == "stale_base"
    assert entry["reason"].startswith("missing target:")
    assert "cox worker service" in entry["reason"]
    assert runner.builds == 1


def test_a_command_named_only_in_docs_is_still_missing_from_the_base(repo, cart, tmp_path) -> None:
    (repo / "docs").mkdir()
    (repo / "docs" / "plan.md").write_text("Later: cox zzqx frobnicate widgets.\n", encoding="utf-8")
    git("add", "-A", cwd=repo)
    git("commit", "-qm", "docs only", cwd=repo)
    store = Store(open_store("sqlite:///:memory:", datetime.now(UTC).isoformat()))
    runner = CountingFailingBuild("node 'build' failed: patch_empty")
    work = _command_task("Check the units that `cox zzqx frobnicate widgets` writes.")
    result, _ = drive(repo, cart, tmp_path, runner=runner, work=work, store=store, run_id="epic-docs-command")

    entry = next(q for q in result["quarantined"] if q["id"] == TASK)
    assert entry["reason"].startswith("missing target:")
    attempt = store.conn.query_one(f"SELECT kind, cause FROM attempts WHERE task_id = '{TASK}'")
    assert tuple(attempt) == ("stale_base", "ticket")
    assert runner.builds == 1


def test_a_surface_marked_new_never_counts_as_missing(repo, cart, tmp_path) -> None:
    surfaces = ["README.md", "src/new_thing.py (new)"]
    entry, attempt = _quarantine_of(repo, cart, tmp_path, "node 'build' failed: patch_empty", surfaces)

    assert entry["kind"] == "no_work"
    assert attempt[0] == "no_work"


# A tree with its own command table: `worker` has no `service`, though a decoy tuple puts the words in the row form
# the text match took for a registration; `epic` is nested under `launch` but names the root group `route`.
TREE_CLI = """from dataclasses import dataclass


@dataclass(frozen=True)
class Row:
    name: str
    group: str
    subcommands: tuple = ()


@dataclass(frozen=True)
class Group:
    name: str


DECOY = ("run", "worker"), ("service", "worker")
COMMAND_TABLE = [
    (Group("worker"), [Row("run", "worker")]),
    (Group("route"), [Row("launch", "route", (Row("epic", "route"),))]),
]
"""


def _with_table(repo) -> None:
    package = repo / "src" / "tools" / "agent_tools"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "cli.py").write_text(TREE_CLI, encoding="utf-8")
    git("add", "-A", cwd=repo)
    git("commit", "-qm", "a command table", cwd=repo)


def test_a_command_the_tree_s_table_lacks_is_the_ticket_s_despite_a_row_form_decoy(repo, cart, tmp_path) -> None:
    _with_table(repo)
    store = Store(open_store("sqlite:///:memory:", datetime.now(UTC).isoformat()))
    runner = CountingFailingBuild("node 'build' failed: patch_empty")
    work = _command_task("Check the units that `cox worker service` writes.")
    result, _ = drive(repo, cart, tmp_path, runner=runner, work=work, store=store, run_id="epic-table-absent")

    entry = next(q for q in result["quarantined"] if q["id"] == TASK)
    assert entry["kind"] == "stale_base"
    assert "cox worker service" in entry["reason"]
    assert runner.builds == 1


def test_a_nested_command_in_the_tree_s_table_stays_no_work(repo, cart, tmp_path) -> None:
    _with_table(repo)
    store = Store(open_store("sqlite:///:memory:", datetime.now(UTC).isoformat()))
    runner = FailingBuild("node 'build' failed: patch_empty")
    work = _command_task("Check what `cox route launch epic` starts.")
    result, _ = drive(repo, cart, tmp_path, runner=runner, work=work, store=store, run_id="epic-table-nested")

    entry = next(q for q in result["quarantined"] if q["id"] == TASK)
    assert entry["kind"] == "no_work"
