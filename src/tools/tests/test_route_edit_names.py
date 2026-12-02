"""`route edit` under a names rule. `names_gate` takes literals. `apply_edit` runs against the sqlite store double of
`board_store` and files in `tmp_path`. The refusals of a body, title and note run through the real command in
smoke/test_route_edit_names.py; the cases here are the ones that file does not reach."""

import pytest

from agent_tools import route_edit, run_store

DENY = "acme-box|globex-node"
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


def test_names_gate_with_an_empty_pattern_or_no_text_changes_nothing():
    assert route_edit.names_gate("", True, "acme-box", "globex-node", "acme-box") == ("acme-box", "globex-node", "acme-box", [], None)
    assert route_edit.names_gate(DENY, False, None, None, None) == (None, None, None, [], None)


def test_names_gate_with_no_name_in_the_text_changes_nothing():
    assert route_edit.names_gate(DENY, False, "Fix it", "Body", None) == ("Fix it", "Body", None, [], None)


def test_names_gate_refuses_a_name_in_any_one_text_and_names_them_all():
    for given in (("acme-box", None, None), (None, "acme-box", None), (None, None, "acme-box")):
        refusal = route_edit.names_gate(DENY, False, *given).refusal
        assert refusal is not None and "names acme-box," in refusal and "--placeholder-names" in refusal
    assert "acme-box, globex-node" in route_edit.names_gate(DENY, False, "globex-node", "acme-box", None).refusal


def test_names_gate_says_which_texts_it_was_given():
    assert route_edit.names_gate(DENY, False, None, None, "acme-box").refusal.startswith("refusing: the note names acme-box,")
    assert route_edit.names_gate(DENY, False, None, "acme-box", None).refusal.startswith("refusing: the body names acme-box,")
    assert route_edit.names_gate(DENY, False, "acme-box", "x", None).refusal.startswith("refusing: the title or body names acme-box,")
    assert route_edit.names_gate(DENY, False, "x", "x", "acme-box").refusal.startswith("refusing: the title, body or note names")


def test_names_gate_replaces_the_same_name_with_the_same_placeholder_in_every_text():
    gated = route_edit.names_gate(DENY, True, "Fix globex-node", "acme-box then globex-node\nacme-box", "acme-box")
    assert gated == ("Fix host-b", "host-a then host-b\nhost-a", "host-a", [("acme-box", "host-a"), ("globex-node", "host-b")], None)


def test_names_gate_leaves_a_text_that_is_not_given_as_none():
    assert route_edit.names_gate(DENY, True, "acme-box", None, None) == ("host-a", None, None, [("acme-box", "host-a")], None)


def test_names_gate_refuses_a_pattern_that_does_not_compile_even_when_replacing():
    assert "not a usable regex" in route_edit.names_gate("acme(", True, "x", None, None).refusal


def test_a_body_file_naming_a_denied_host_is_refused(tmp_path, workspace):
    body = _body_file(tmp_path, "seen on globex-node\n")
    result = route_edit.apply_edit(tmp_path, tmp_path, "fix-it", body_file=body, live_runs=(), deny=DENY)
    assert result.code == route_edit.REFUSED and "names globex-node," in result.text
    assert workspace["intake"].read_text(encoding="utf-8") == INTAKE


def test_a_denied_name_is_refused_on_a_dry_run_too(tmp_path, workspace):
    result = route_edit.apply_edit(tmp_path, tmp_path, "fix-it", body="acme-box", dry_run=True, live_runs=(), deny=DENY)
    assert result.code == route_edit.REFUSED
    assert workspace["intake"].read_text(encoding="utf-8") == INTAKE


def test_a_pattern_that_does_not_compile_refuses_the_edit_even_with_the_flag(tmp_path, workspace):
    result = route_edit.apply_edit(tmp_path, tmp_path, "fix-it", body="x", live_runs=(), deny="acme(", placeholder_names=True)
    assert result.code == route_edit.REFUSED and "not a usable regex" in result.text


def test_a_note_naming_a_denied_host_is_refused_as_the_note(tmp_path, workspace):
    result = route_edit.apply_edit(tmp_path, tmp_path, "t1", initiative="ship", note="seen on acme-box", live_runs=(), deny=DENY)
    assert result.code == route_edit.REFUSED and result.text.startswith("refusing: the note names acme-box,")
    assert workspace["ticket"].read_text(encoding="utf-8") == TICKET


def test_placeholder_names_replaces_a_body_file_on_an_intake(tmp_path, workspace):
    body = _body_file(tmp_path, "seen on acme-box and globex-node\n")
    result = route_edit.apply_edit(
        tmp_path, tmp_path, "fix-it", body_file=body, live_runs=(), deny=DENY, placeholder_names=True
    )
    assert result.code == route_edit.DONE and "host-a for acme-box" in result.text and "host-b for globex-node" in result.text
    assert workspace["intake"].read_text(encoding="utf-8").endswith("\n\nseen on host-a and host-b\n")


def test_placeholder_names_replaces_a_body_file_on_a_task_ticket(tmp_path, workspace):
    body = _body_file(tmp_path, "seen on globex-node\n")
    result = route_edit.apply_edit(
        tmp_path, tmp_path, "t1", initiative="ship", body_file=body, dry_run=True, live_runs=(), deny=DENY, placeholder_names=True
    )
    assert result.code == route_edit.DONE and "seen on host-a" in result.text and "host-a for globex-node" in result.text
    assert workspace["ticket"].read_text(encoding="utf-8") == TICKET


def test_placeholder_names_replaces_a_body_file_on_an_initiative(tmp_path, workspace):
    body = _body_file(tmp_path, "seen on acme-box\n")
    result = route_edit.apply_edit(
        tmp_path, tmp_path, "ship", body_file=body, live_runs=(), deny=DENY, placeholder_names=True
    )
    assert result.code == route_edit.DONE and "host-a for acme-box" in result.text
    assert workspace["initiative"].read_text(encoding="utf-8").endswith("\n\nseen on host-a\n")


def test_a_bad_option_and_an_unknown_id_speak_before_an_unreadable_body_file(tmp_path, workspace):
    missing = str(tmp_path / "missing.txt")
    both = route_edit.apply_edit(tmp_path, tmp_path, "fix-it", body="x", body_file=missing, live_runs=(), deny=DENY)
    assert both.code == route_edit.REFUSED and "either --body or --body-file" in both.text
    unknown = route_edit.apply_edit(tmp_path, tmp_path, "nope", body_file=missing, live_runs=(), deny=DENY)
    assert unknown.code == route_edit.REFUSED and "no queued intake or initiative" in unknown.text
    known = route_edit.apply_edit(tmp_path, tmp_path, "fix-it", body_file=missing, live_runs=(), deny=DENY)
    assert known.code == route_edit.FAILED and known.text.startswith("cannot read:")
