"""`cox route priority --pin` and `--unpin`: `pinned: true|false` on every item, store row first and file second."""

import pytest

from agent_tools import chair_read_phase_queue, open_queue_priority, route, route_plan, run_store
from agent_tools.cli import main
from harness.store_dialect import connect
from harness.store_migrate import default_modules, migrate

ATTEMPTS = "attempts:\n- run: r1\n  outcome: failed\n"


def _workspace(tmp_path, items: dict[str, dict[str, int | None]]):
    ws = tmp_path / "workspace"
    for phase, named in items.items():
        (ws / "work" / "alpha" / phase).mkdir(parents=True)
        for name, priority in named.items():
            key = "" if priority is None else f"priority: {priority}\n"
            (ws / "work" / "alpha" / phase / f"{name}.md").write_text(f"---\nstate: ready\ntitle: {name}\n{key}---\nBody.\n")
    profile = tmp_path / "profile.yaml"
    profile.write_text(
        "team: acme\n"
        f"workspace_dir: {ws}\n"
        "harness_dir: /opt/coxswain-graphs\n"
        "cartridges_dir: /opt/cartridges\n"
        "provider_profile: /opt/providers/acme.yaml\n"
    )
    runs = ws / "runs"
    runs.mkdir(parents=True)
    conn = connect(run_store.store_url_for(runs))  # a real sqlite store, migrated, in the test's own runs dir
    try:
        migrate(conn, "2026-01-01T00:00:00Z", default_modules())
    finally:
        conn.close()
    return profile, ws


def _run(profile, *args: str) -> int:
    return main(["route", "priority", *args, "--profile", str(profile)])


def _files(ws):
    return sorted((ws / "work" / "alpha").glob("*/*.md"))


def _stored(ws, initiative="alpha") -> dict[str, dict]:
    """The rows of `initiative` as the real store returns them, keyed by task id."""
    return {r["task_id"]: r for r in run_store.read_queue(ws / "runs") if r.get("initiative") == initiative}


def _second_initiative(profile, ws, priority: int) -> None:
    """`beta`, one ready item at `priority`, written into the store by the same command under test."""
    (ws / "work" / "beta" / "1-a").mkdir(parents=True)
    (ws / "work" / "beta" / "1-a" / "b1.md").write_text("---\nstate: ready\ntitle: b1\n---\nBody.\n")
    assert _run(profile, "beta", "--set", str(priority)) == 0


@pytest.mark.usefixtures("board_store")
def test_pin_writes_true_on_every_file_and_stored_row_and_leaves_priority(tmp_path, capsys):
    profile, ws = _workspace(tmp_path, {"1-a": {"t1": None, "t2": 4}, "2-b": {"t3": 1}})

    assert _run(profile, "alpha", "--pin") == 0

    assert capsys.readouterr().out == "alpha: pinned on 3 item(s)\n"
    files = _files(ws)
    assert [f.read_text().count("priority:") for f in files] == [0, 1, 1]
    assert all("pinned: true\n" in f.read_text() for f in files)
    rows = _stored(ws)
    assert sorted(rows) == ["t1", "t2", "t3"]
    assert all(open_queue_priority.is_pinned(row["extra"]) for row in rows.values())
    assert {k: row["priority"] for k, row in rows.items()} == {"t1": 0, "t2": 0, "t3": 0}
    assert "priority: 4\n" in (ws / "work/alpha/1-a/t2.md").read_text()


@pytest.mark.usefixtures("board_store")
def test_unpin_writes_false_on_every_file_and_stored_row(tmp_path, capsys):
    profile, ws = _workspace(tmp_path, {"1-a": {"t1": 2}, "2-b": {"t2": None}})
    assert _run(profile, "alpha", "--pin") == 0
    capsys.readouterr()

    assert _run(profile, "alpha", "--unpin") == 0

    assert capsys.readouterr().out == "alpha: unpinned on 2 item(s)\n"
    assert all("pinned: false\n" in f.read_text() and "pinned: true" not in f.read_text() for f in _files(ws))
    rows = _stored(ws)
    assert sorted(rows) == ["t1", "t2"]
    assert not any(open_queue_priority.is_pinned(row["extra"]) for row in rows.values())


@pytest.mark.usefixtures("board_store")
def test_a_pin_set_from_the_cli_is_read_by_the_chair_listed_and_cleared_when_the_initiative_lands(tmp_path, capsys):
    profile, ws = _workspace(tmp_path, {"1-a": {"t1": None}})
    _second_initiative(profile, ws, 9)
    assert _run(profile, "alpha", "--pin") == 0
    capsys.readouterr()

    assert chair_read_phase_queue.initiative_pins(run_store.read_queue(ws / "runs")) == ["alpha"]
    assert _run(profile) == 0
    listing = capsys.readouterr().out.splitlines()
    assert listing == ["9  beta  1", "0  alpha  1  [pinned]"]

    for row in _stored(ws).values():
        assert run_store.upsert_row(ws / "runs", {**row, "state": "done"})
    assert chair_read_phase_queue.initiative_pins(run_store.read_queue(ws / "runs")) == []


@pytest.mark.usefixtures("board_store")
def test_a_missing_initiative_returns_two_with_one_line(tmp_path, capsys):
    profile, _ = _workspace(tmp_path, {"1-a": {"t1": None}})

    assert _run(profile, "nope", "--pin") == 2

    assert capsys.readouterr().out == "routing: unknown initiative nope\n"


@pytest.mark.usefixtures("board_store")
def test_a_queued_intake_is_refused_and_written_nowhere(tmp_path, capsys):
    profile, ws = _workspace(tmp_path, {"1-a": {"t1": None}})
    (ws / "intake").mkdir()
    (ws / "intake" / "idea-1.md").write_text("---\ntitle: Idea\n---\nAn idea.\n")
    assert main(["route", "import", "--profile", str(profile)]) == 0
    capsys.readouterr()

    assert _run(profile, "idea-1", "--pin") == 2

    assert capsys.readouterr().out == "routing: idea-1 is a queued intake; decompose it into an initiative before pinning\n"
    assert not any(open_queue_priority.is_pinned(r.get("extra")) for r in run_store.read_queue(ws / "runs"))
    assert "pinned" not in (ws / "intake" / "idea-1.md").read_text()


def test_pin_without_an_initiative_returns_two_with_the_missing_argument_line(tmp_path, capsys):
    profile, _ = _workspace(tmp_path, {"1-a": {"t1": None}})

    assert _run(profile, "--pin") == 2

    assert capsys.readouterr().out.startswith("routing: an initiative or queued intake is required with --set")


@pytest.mark.parametrize("other", ["--top", "--bottom", "--up", "--down", "--unpin"])
def test_pin_with_another_flag_is_refused_by_the_exclusive_group(tmp_path, other):
    profile, ws = _workspace(tmp_path, {"1-a": {"t1": None}})

    with pytest.raises(SystemExit) as exc:
        _run(profile, "alpha", "--pin", other)

    assert exc.value.code == 2
    assert "pinned" not in _files(ws)[0].read_text()


def test_the_listing_marks_a_pinned_initiative_and_not_an_unpinned_one():
    stored = [
        {"kind": "task", "initiative": "alpha", "state": "ready", "priority": 3, "extra": {"pinned": True}},
        {"kind": "task", "initiative": "beta", "state": "ready", "priority": 1, "extra": {"pinned": "false"}},
        {"kind": "task", "initiative": "gamma", "state": "done", "priority": 0, "extra": {"pinned": "true"}},
    ]
    rows = route_plan.priority_rows(stored)

    assert open_queue_priority.pinned_ids(rows) == {"alpha"}
    entries = open_queue_priority.open_queue(rows)
    assert open_queue_priority.format_listing(entries, open_queue_priority.pinned_ids(rows)) == ["3  alpha  1  [pinned]", "1  beta  1"]


def test_is_pinned_accepts_the_boolean_and_the_string_true_and_nothing_else():
    assert [open_queue_priority.is_pinned({"pinned": v}) for v in (True, "true", " TRUE ", False, "false", "yes", 1, None)] == [
        True, True, True, False, False, False, False, False,
    ]
    assert open_queue_priority.is_pinned(None) is False


def test_header_field_text_adds_replaces_and_creates_a_header():
    assert route_plan.header_field_text("---\na: 1\n---\nB\n", "k", "v") == "---\na: 1\nk: v\n---\nB\n"
    assert route_plan.header_field_text("---\nk: old\na: 1\n---\nB\n", "k", 2) == "---\nk: 2\na: 1\n---\nB\n"
    assert route_plan.header_field_text("Body\n", "k", "v") == "---\nk: v\n---\nBody\n"


def test_pin_text_adds_the_key_to_a_header_without_it():
    assert route.pin_text("---\nstate: ready\n---\nBody.\n", True) == "---\nstate: ready\npinned: true\n---\nBody.\n"


def test_pin_text_replaces_an_existing_value():
    assert route.pin_text("---\npinned: false\nstate: ready\n---\nBody.\n", True) == "---\npinned: true\nstate: ready\n---\nBody.\n"
    assert route.pin_text("---\npinned: true\n---\nBody.\n", False) == "---\npinned: false\n---\nBody.\n"


def test_pin_text_keeps_every_other_header_line():
    original = f"---\nstate: ready\npriority: 2\n{ATTEMPTS}title: T\n---\nBody.\n"
    assert route.pin_text(original, True) == f"---\nstate: ready\npriority: 2\n{ATTEMPTS}title: T\npinned: true\n---\nBody.\n"
