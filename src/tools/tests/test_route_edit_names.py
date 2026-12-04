"""`route edit` under a names rule. The names rule itself is tested in test_route_names.py. `apply_edit` runs against the sqlite store double of
`board_store` and files in `tmp_path`. The refusals of a body, title and note, on a dry run too, run through the real
command in smoke/test_route_edit_names.py; the cases here are the ones that file does not reach: a body file, the
replacement on each kind of target and the order in which options and the body file speak."""

import pytest

from agent_tools import route_edit, route_names, run_store

DENY = "acme-box|globex-node"
ACME, GLOBEX = route_names.placeholder_for_name("acme-box"), route_names.placeholder_for_name("globex-node")
INTAKE = "---\nid: fix-it\ntitle: Old title\nrepo: r\n---\n\nOld body\n"
TICKET = "---\nstate: todo\ntitle: Old title\nid: t1\nphase: p1\nrepo: r\n---\n\nOld body\n"
INITIATIVE = "---\nid: ship\ntitle: Old title\nrepo: r\n---\n\nOld body\n"


@pytest.fixture
def workspace(tmp_path, board_store):
    """The intake, the task ticket and the initiative as files in `tmp_path` and as rows in its store."""
    files = {
        "intake": (tmp_path / "intake" / "fix-it.md", INTAKE),
        "ticket": (tmp_path / "work" / "ship" / "p1" / "t1.md", TICKET),
        "initiative": (tmp_path / "work" / "ship" / "initiative.md", INITIATIVE),
    }
    for path, text in files.values():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    rows = (
        {"kind": "intake", "initiative": "intake", "task_id": "fix-it", "phase": "", "state": "queued",
         "extra": {}},
        {"kind": "task", "initiative": "ship", "task_id": "t1", "phase": "p1", "state": "todo", "title": "Old title",
         "body": "Old body", "extra": {}},
    )
    for row in rows:
        assert run_store.upsert_row_detail(tmp_path, {"needs": [], "surfaces": [], "title": "", "body": "", **row}) == ""
    return {name: path for name, (path, _) in files.items()}


def _body_file(tmp_path, text):
    path = tmp_path / "body.txt"
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_a_body_file_naming_a_denied_host_is_refused(tmp_path, workspace):
    body = _body_file(tmp_path, "seen on globex-node\n")
    result = route_edit.apply_edit(tmp_path, tmp_path, "fix-it", body_file=body, live_runs=(), deny=DENY)
    assert result.code == route_edit.REFUSED and "names globex-node," in result.text
    assert workspace["intake"].read_text(encoding="utf-8") == INTAKE


def test_a_pattern_that_does_not_compile_refuses_the_edit_even_with_the_flag(tmp_path, workspace):
    result = route_edit.apply_edit(tmp_path, tmp_path, "fix-it", body="x", live_runs=(), deny="acme(", placeholder_names=True)
    assert result.code == route_edit.REFUSED and "not a usable regex" in result.text


def test_placeholder_names_replaces_a_body_file_on_an_intake(tmp_path, workspace):
    body = _body_file(tmp_path, "seen on acme-box and globex-node\n")
    result = route_edit.apply_edit(
        tmp_path, tmp_path, "fix-it", body_file=body, live_runs=(), deny=DENY, placeholder_names=True
    )
    assert result.code == route_edit.DONE and f"{ACME} for acme-box" in result.text and f"{GLOBEX} for globex-node" in result.text
    assert workspace["intake"].read_text(encoding="utf-8").endswith(f"\n\nseen on {ACME} and {GLOBEX}\n")


def test_placeholder_names_replaces_a_body_file_on_a_task_ticket(tmp_path, workspace):
    body = _body_file(tmp_path, "seen on globex-node\n")
    result = route_edit.apply_edit(
        tmp_path, tmp_path, "t1", initiative="ship", body_file=body, dry_run=True, live_runs=(), deny=DENY, placeholder_names=True
    )
    assert result.code == route_edit.DONE and f"seen on {GLOBEX}" in result.text and f"{GLOBEX} for globex-node" in result.text
    assert workspace["ticket"].read_text(encoding="utf-8") == TICKET


def test_placeholder_names_replaces_a_body_file_on_an_initiative(tmp_path, workspace):
    body = _body_file(tmp_path, "seen on acme-box\n")
    result = route_edit.apply_edit(
        tmp_path, tmp_path, "ship", body_file=body, live_runs=(), deny=DENY, placeholder_names=True
    )
    assert result.code == route_edit.DONE and f"{ACME} for acme-box" in result.text
    assert workspace["initiative"].read_text(encoding="utf-8").endswith(f"\n\nseen on {ACME}\n")


def test_a_bad_option_and_an_unknown_id_speak_before_an_unreadable_body_file(tmp_path, workspace):
    missing = str(tmp_path / "missing.txt")
    both = route_edit.apply_edit(tmp_path, tmp_path, "fix-it", body="x", body_file=missing, live_runs=(), deny=DENY)
    assert both.code == route_edit.REFUSED and "either --body or --body-file" in both.text
    unknown = route_edit.apply_edit(tmp_path, tmp_path, "nope", body_file=missing, live_runs=(), deny=DENY)
    assert unknown.code == route_edit.REFUSED and "no queued intake or initiative" in unknown.text
    known = route_edit.apply_edit(tmp_path, tmp_path, "fix-it", body_file=missing, live_runs=(), deny=DENY)
    assert known.code == route_edit.FAILED and known.text.startswith("cannot read:")
