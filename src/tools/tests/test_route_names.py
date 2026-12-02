"""`route_names`: the names rule of `.github/check_clean.py` applied to a filing's title and body."""

import importlib.util
from pathlib import Path

from agent_tools import route_names

PATTERN = "acme-box|globex-node"

_SPEC = importlib.util.spec_from_file_location("check_clean", Path(__file__).resolve().parents[3] / ".github" / "check_clean.py")
check_clean = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(check_clean)


def test_matched_names_are_distinct_and_sorted():
    text = "ran on globex-node\nthen acme-box and globex-node again, acme-box last"
    assert route_names.matched_names(PATTERN, text) == ["acme-box", "globex-node"]


def test_an_empty_pattern_matches_nothing():
    assert route_names.matched_names("", "acme-box") == []
    assert route_names.refusal("", "acme-box", "globex-node") is None
    assert route_names.replace_names("", "acme-box", "globex-node") == ("acme-box", "globex-node", [])


def test_the_clean_allow_marker_is_not_honoured():
    assert route_names.matched_names(PATTERN, "acme-box  # clean: allow") == ["acme-box"]


def test_a_refusal_names_each_word_suggests_placeholders_and_names_the_flag():
    line = route_names.refusal(PATTERN, "Fix acme-box", "seen on globex-node")
    assert line is not None
    assert "acme-box, globex-node" in line and "host-a and host-b" in line and "--placeholder-names" in line


def test_nothing_matched_is_no_refusal():
    assert route_names.refusal(PATTERN, "Fix host-a", "seen on host-b") is None


def test_an_unusable_pattern_refuses_in_its_own_words():
    line = route_names.refusal("acme(", "title", "body")
    assert line is not None and "not a usable regex" in line
    assert route_names.bad_pattern("acme(") == line
    assert route_names.bad_pattern(PATTERN) is None


def test_names_take_placeholders_in_sorted_order_whatever_the_text_order():
    forward = route_names.replace_names(PATTERN, "acme-box", "globex-node and acme-box")
    backward = route_names.replace_names(PATTERN, "globex-node", "acme-box then globex-node")
    assert forward == ("host-a", "host-b and host-a", [("acme-box", "host-a"), ("globex-node", "host-b")])
    assert backward[2] == forward[2]
    assert backward[:2] == ("host-b", "host-a then host-b")


def test_a_name_in_the_title_only_still_takes_its_place_in_the_mapping():
    title, body, pairs = route_names.replace_names(PATTERN, "globex-node down", "acme-box is fine\n")
    assert (title, body) == ("host-b down", "host-a is fine\n")
    assert pairs == [("acme-box", "host-a"), ("globex-node", "host-b")]


def test_placeholders_run_past_z():
    assert [route_names.placeholder_for(i) for i in (0, 1, 25, 26, 27, 51, 52)] == [
        "host-a", "host-b", "host-z", "host-aa", "host-ab", "host-az", "host-ba",
    ]


def test_the_helper_reports_the_text_the_names_rule_of_check_clean_reports():
    names = check_clean.names_rule(PATTERN)
    for line in ("plain text", "see acme-box here", "globex-node, then acme-box", "ACME-BOX", "", "acme-boxes"):
        reported, found = names(line), route_names.matched_names(PATTERN, line)
        assert (reported in found) if reported else found == [], line
