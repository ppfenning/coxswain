"""`route_names`: the names rule of `.github/check_clean.py` applied to the texts of a filing."""

from agent_tools import route_names

PATTERN = "acme-box|globex-node"


def _gate(title, body, replace, **kwargs):
    return route_names.gate(PATTERN, (("title", title), ("body", body)), replace, **kwargs)


def test_an_empty_pattern_matches_nothing():
    assert route_names.gate("", (("title", "acme-box"), ("body", "globex-node")), False) == (["acme-box", "globex-node"], [], None)


def test_a_refusal_names_each_word_and_suggests_placeholders():
    *_, line = _gate("Fix acme-box", "seen on globex-node", False)
    assert line is not None and line.startswith("refusing: the title or body names acme-box, globex-node,")
    assert "host-a and host-b" in line and "--placeholder-names" in line


def test_a_refusal_without_the_flag_does_not_offer_it():
    *_, line = _gate("Fix acme-box", "", False, flag_offered=False)
    assert line is not None and "--placeholder-names" not in line


def test_the_refusal_says_which_texts_it_was_given():
    texts = (("title", None), ("body", None), ("note", "acme-box"))
    assert route_names.gate(PATTERN, texts, False)[2].startswith("refusing: the note names acme-box,")
    texts = (("title", "x"), ("body", "x"), ("note", "acme-box"))
    assert route_names.gate(PATTERN, texts, False)[2].startswith("refusing: the title, body or note names")


def test_an_unusable_pattern_refuses_even_when_replacing():
    *_, line = route_names.gate("acme(", (("title", "t"), ("body", "b")), True)
    assert line is not None and "not a usable regex" in line


def test_names_take_placeholders_in_sorted_order_whatever_the_text_order():
    forward = _gate("acme-box", "globex-node and acme-box", True)
    backward = _gate("globex-node", "acme-box then globex-node", True)
    assert forward == (["host-a", "host-b and host-a"], [("acme-box", "host-a"), ("globex-node", "host-b")], None)
    assert backward == (["host-b", "host-a then host-b"], forward[1], None)


def test_the_numbering_belongs_to_one_filing_not_to_the_name():
    alone = _gate("t", "seen on globex-node", True)
    both = _gate("t", "seen on acme-box and globex-node", True)
    assert alone[1] == [("globex-node", "host-a")]
    assert both[1] == [("acme-box", "host-a"), ("globex-node", "host-b")]


def test_a_text_that_is_not_given_stays_none_and_is_not_searched():
    texts = (("title", "acme-box"), ("body", None))
    assert route_names.gate(PATTERN, texts, True) == (["host-a", None], [("acme-box", "host-a")], None)


def test_the_notice_says_the_rule_is_off_only_for_an_empty_pattern():
    assert route_names.skipped_notice("") == "names rule skipped: COXSWAIN_CLEAN_DENY is not set"
    assert route_names.skipped_notice(PATTERN) is None
