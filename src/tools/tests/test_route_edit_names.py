"""`route edit` under a names rule. `names_gate` takes literals; `apply_edit` refuses before it reads the store,
so a refusal needs only a workspace in `tmp_path`. The edit that replaces names runs in smoke/test_route_edit_names.py."""

import pytest

from agent_tools import route_edit

DENY = "acme-box|globex-node"
INTAKE = "---\nid: fix-it\ntitle: Old title\nrepo: r\n---\n\nOld body\n"
TICKET = "---\nstate: todo\ntitle: Old title\nid: t1\nphase: p1\nrepo: r\n---\n\nOld body\n"


def _workspace(tmp_path):
    intake = tmp_path / "intake" / "fix-it.md"
    ticket = tmp_path / "work" / "ship" / "p1" / "t1.md"
    for path, text in ((intake, INTAKE), (ticket, TICKET)):
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")
    return intake, ticket


def test_names_gate_with_an_empty_pattern_changes_nothing():
    assert route_edit.names_gate("", True, "acme-box", "globex-node", "acme-box") == ("acme-box", "globex-node", "acme-box", [], None)


def test_names_gate_with_no_text_given_changes_nothing():
    assert route_edit.names_gate(DENY, False, None, None, None) == (None, None, None, [], None)


def test_names_gate_with_no_name_in_the_text_changes_nothing():
    assert route_edit.names_gate(DENY, False, "Fix it", "Body", None) == ("Fix it", "Body", None, [], None)


def test_names_gate_refuses_a_name_in_any_one_text_and_names_them_all():
    for given in (("acme-box", None, None), (None, "acme-box", None), (None, None, "acme-box")):
        refusal = route_edit.names_gate(DENY, False, *given).refusal
        assert refusal is not None and "names acme-box," in refusal and "--placeholder-names" in refusal
    assert "acme-box, globex-node" in route_edit.names_gate(DENY, False, "globex-node", "acme-box", None).refusal


def test_names_gate_replaces_the_same_name_with_the_same_placeholder_in_every_text():
    gated = route_edit.names_gate(DENY, True, "Fix globex-node", "acme-box then globex-node\nacme-box", "acme-box")
    assert gated == ("Fix host-b", "host-a then host-b\nhost-a", "host-a", [("acme-box", "host-a"), ("globex-node", "host-b")], None)


def test_names_gate_leaves_a_text_that_is_not_given_as_none():
    assert route_edit.names_gate(DENY, True, "acme-box", None, None) == ("host-a", None, None, [("acme-box", "host-a")], None)


def test_names_gate_refuses_a_pattern_that_does_not_compile_even_when_replacing():
    assert "not a usable regex" in route_edit.names_gate("acme(", True, "x", None, None).refusal


@pytest.mark.parametrize(
    "option",
    [{"body": "seen on acme-box"}, {"title": "Fix globex-node"}, {"title": "Fine", "body": "and acme-box"}],
)
def test_an_intake_edit_naming_a_denied_host_is_refused_and_writes_nothing(tmp_path, option):
    intake, _ = _workspace(tmp_path)
    result = route_edit.apply_edit(tmp_path, tmp_path, "fix-it", live_runs=(), deny=DENY, **option)
    assert result.code == route_edit.REFUSED and "which the deny pattern refuses" in result.text
    assert intake.read_text(encoding="utf-8") == INTAKE


@pytest.mark.parametrize("option", [{"body": "seen on acme-box"}, {"note": "seen on globex-node"}, {"title": "Fix acme-box"}])
def test_a_task_ticket_edit_naming_a_denied_host_is_refused_and_writes_nothing(tmp_path, option):
    _, ticket = _workspace(tmp_path)
    result = route_edit.apply_edit(tmp_path, tmp_path, "t1", initiative="ship", live_runs=(), deny=DENY, **option)
    assert result.code == route_edit.REFUSED and "which the deny pattern refuses" in result.text
    assert ticket.read_text(encoding="utf-8") == TICKET


def test_a_body_file_naming_a_denied_host_is_refused(tmp_path):
    intake, _ = _workspace(tmp_path)
    body = tmp_path / "body.txt"
    body.write_text("seen on globex-node\n", encoding="utf-8")
    result = route_edit.apply_edit(tmp_path, tmp_path, "fix-it", body_file=str(body), live_runs=(), deny=DENY)
    assert result.code == route_edit.REFUSED and "names globex-node," in result.text
    assert intake.read_text(encoding="utf-8") == INTAKE


def test_a_denied_name_is_refused_on_a_dry_run_too(tmp_path):
    intake, _ = _workspace(tmp_path)
    result = route_edit.apply_edit(tmp_path, tmp_path, "fix-it", body="acme-box", dry_run=True, live_runs=(), deny=DENY)
    assert result.code == route_edit.REFUSED
    assert intake.read_text(encoding="utf-8") == INTAKE


def test_a_pattern_that_does_not_compile_refuses_the_edit_even_with_the_flag(tmp_path):
    _workspace(tmp_path)
    result = route_edit.apply_edit(tmp_path, tmp_path, "fix-it", body="x", live_runs=(), deny="acme(", placeholder_names=True)
    assert result.code == route_edit.REFUSED and "not a usable regex" in result.text


def test_an_unreadable_body_file_fails_before_the_names_rule(tmp_path):
    result = route_edit.apply_edit(tmp_path, tmp_path, "fix-it", body_file=str(tmp_path / "absent.txt"), live_runs=(), deny=DENY)
    assert result.code == route_edit.FAILED and result.text.startswith("cannot read:")


def test_body_and_body_file_together_are_still_refused_under_a_pattern(tmp_path):
    body = tmp_path / "body.txt"
    body.write_text("fine\n", encoding="utf-8")
    result = route_edit.apply_edit(tmp_path, tmp_path, "fix-it", body="fine", body_file=str(body), live_runs=(), deny=DENY)
    assert result == route_edit.EditResult("give either --body or --body-file, not both", route_edit.REFUSED)
