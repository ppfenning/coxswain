"""`cox route priority --pin` and `--unpin`: `pinned: true|false` on every item, store row first and file second."""

import pytest

from agent_tools import route, run_store
from agent_tools.cli import main
from agent_tools.route import parse_frontmatter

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
    return profile, ws


def _fake_store(monkeypatch, intakes: list | None = None) -> dict:
    """A store keyed (initiative, task_id); `read_queue` answers only the intake rows a test hands it."""
    table: dict = {}

    def upsert(runs_dir, row):
        table[(row["initiative"], row["task_id"])] = {**row, "priority": row.get("priority", 0)}
        return True

    def read_queue(runs_dir, *args, **kwargs):
        return [r for r in intakes or [] if kwargs.get("kind") in (None, r["kind"])]

    monkeypatch.setattr(run_store, "upsert_row", upsert)
    monkeypatch.setattr(run_store, "read_queue", read_queue)
    return table


def _run(profile, *args: str) -> int:
    return main(["route", "priority", *args, "--profile", str(profile)])


def _files(ws):
    return sorted((ws / "work" / "alpha").glob("*/*.md"))


def test_pin_writes_true_on_every_file_and_stored_row_and_leaves_priority(tmp_path, monkeypatch, capsys):
    profile, ws = _workspace(tmp_path, {"1-a": {"t1": None, "t2": 4}, "2-b": {"t3": 1}})
    table = _fake_store(monkeypatch)

    assert _run(profile, "alpha", "--pin") == 0

    assert capsys.readouterr().out == "alpha: pinned on 3 item(s)\n"
    files = _files(ws)
    assert [f.read_text().count("priority:") for f in files] == [0, 1, 1]
    assert all(parse_frontmatter(f.read_text())[0]["pinned"] in (True, "true") for f in files)
    assert all("pinned: true\n" in f.read_text() for f in files)
    assert sorted(table) == [("alpha", "t1"), ("alpha", "t2"), ("alpha", "t3")]
    assert all(str(row["extra"]["pinned"]).lower() == "true" for row in table.values())
    assert {k: row["priority"] for k, row in table.items()} == {("alpha", "t1"): 0, ("alpha", "t2"): 0, ("alpha", "t3"): 0}
    assert "priority: 4\n" in (ws / "work/alpha/1-a/t2.md").read_text()


def test_unpin_writes_false_on_every_file_and_stored_row(tmp_path, monkeypatch, capsys):
    profile, ws = _workspace(tmp_path, {"1-a": {"t1": 2}, "2-b": {"t2": None}})
    table = _fake_store(monkeypatch)
    assert _run(profile, "alpha", "--pin") == 0
    capsys.readouterr()

    assert _run(profile, "alpha", "--unpin") == 0

    assert capsys.readouterr().out == "alpha: unpinned on 2 item(s)\n"
    assert all("pinned: false\n" in f.read_text() and "pinned: true" not in f.read_text() for f in _files(ws))
    assert all(str(row["extra"]["pinned"]).lower() == "false" for row in table.values())


def test_a_missing_initiative_returns_two_with_one_line(tmp_path, monkeypatch, capsys):
    profile, _ = _workspace(tmp_path, {"1-a": {"t1": None}})
    _fake_store(monkeypatch)

    assert _run(profile, "nope", "--pin") == 2

    assert capsys.readouterr().out == "routing: unknown initiative nope\n"


def test_a_queued_intake_is_refused_and_written_nowhere(tmp_path, monkeypatch, capsys):
    profile, ws = _workspace(tmp_path, {"1-a": {"t1": None}})
    intake = {"kind": "intake", "task_id": "idea-1", "state": "queued", "initiative": "intake", "extra": {}}
    table = _fake_store(monkeypatch, [intake])

    assert _run(profile, "idea-1", "--pin") == 2

    assert capsys.readouterr().out == "routing: idea-1 is a queued intake; decompose it into an initiative before pinning\n"
    assert table == {}
    assert not (ws / "intake").exists()


def test_pin_without_an_initiative_returns_two_with_the_missing_argument_line(tmp_path, monkeypatch, capsys):
    profile, _ = _workspace(tmp_path, {"1-a": {"t1": None}})
    _fake_store(monkeypatch)

    assert _run(profile, "--pin") == 2

    assert capsys.readouterr().out.startswith("routing: an initiative or queued intake is required with --set")


@pytest.mark.parametrize("other", ["--top", "--bottom", "--up", "--down", "--unpin"])
def test_pin_with_another_flag_is_refused_by_the_exclusive_group(tmp_path, other):
    profile, ws = _workspace(tmp_path, {"1-a": {"t1": None}})

    with pytest.raises(SystemExit) as exc:
        _run(profile, "alpha", "--pin", other)

    assert exc.value.code == 2
    assert "pinned" not in _files(ws)[0].read_text()


def test_pin_text_adds_the_key_to_a_header_without_it():
    assert route.pin_text("---\nstate: ready\n---\nBody.\n", True) == "---\nstate: ready\npinned: true\n---\nBody.\n"


def test_pin_text_replaces_an_existing_value():
    assert route.pin_text("---\npinned: false\nstate: ready\n---\nBody.\n", True) == "---\npinned: true\nstate: ready\n---\nBody.\n"
    assert route.pin_text("---\npinned: true\n---\nBody.\n", False) == "---\npinned: false\n---\nBody.\n"


def test_pin_text_keeps_every_other_header_line():
    original = f"---\nstate: ready\npriority: 2\n{ATTEMPTS}title: T\n---\nBody.\n"
    assert route.pin_text(original, True) == f"---\nstate: ready\npriority: 2\n{ATTEMPTS}title: T\npinned: true\n---\nBody.\n"
