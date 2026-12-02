"""`route_names`: the names rule of `.github/check_clean.py` applied to a filing's title and body."""

from agent_tools import route_names

PATTERN = "acme-box|globex-node"


def test_an_empty_pattern_matches_nothing():
    assert route_names.gate("", "acme-box", "globex-node", False) == ("acme-box", "globex-node", [], None)


def test_a_refusal_names_each_word_and_suggests_placeholders():
    *_, line = route_names.gate(PATTERN, "Fix acme-box", "seen on globex-node", False)
    assert line is not None
    assert "acme-box, globex-node" in line and "host-a and host-b" in line and "--placeholder-names" in line


def test_a_refusal_without_the_flag_does_not_offer_it():
    *_, line = route_names.gate(PATTERN, "Fix acme-box", "", False, flag_offered=False)
    assert line is not None and "--placeholder-names" not in line


def test_an_unusable_pattern_refuses_even_when_replacing():
    *_, line = route_names.gate("acme(", "title", "body", True)
    assert line is not None and "not a usable regex" in line


def test_names_take_placeholders_in_sorted_order_whatever_the_text_order():
    forward = route_names.gate(PATTERN, "acme-box", "globex-node and acme-box", True)
    backward = route_names.gate(PATTERN, "globex-node", "acme-box then globex-node", True)
    assert forward == ("host-a", "host-b and host-a", [("acme-box", "host-a"), ("globex-node", "host-b")], None)
    assert backward == ("host-b", "host-a then host-b", forward[2], None)
