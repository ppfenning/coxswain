"""`route_names`: the names rule of `.github/check_clean.py` applied to the texts of a filing."""

from agent_tools import route_names

PATTERN = "acme-box|globex-node"
ACME = route_names.placeholder_for_name("acme-box")
GLOBEX = route_names.placeholder_for_name("globex-node")


def _gate(title, body, replace, **kwargs):
    return route_names.gate(PATTERN, {"title": title, "body": body}, replace, **kwargs)


def test_an_empty_pattern_matches_nothing():
    assert route_names.gate("", {"title": "acme-box", "body": "globex-node"}, False) == (
        {"title": "acme-box", "body": "globex-node"}, [], None
    )


def test_a_refusal_names_each_word_and_suggests_placeholders():
    *_, line = _gate("Fix acme-box", "seen on globex-node", False)
    assert line is not None and line.startswith("refusing: the title or body names acme-box, globex-node,")
    assert "host-a and host-b" in line and "--placeholder-names" in line


def test_a_refusal_without_the_flag_does_not_offer_it():
    *_, line = _gate("Fix acme-box", "", False, flag_offered=False)
    assert line is not None and "--placeholder-names" not in line


def test_the_refusal_says_which_texts_it_was_given():
    assert route_names.gate(PATTERN, {"note": "acme-box"}, False)[2].startswith("refusing: the note names acme-box,")
    texts = {"title": "x", "body": "x", "note": "acme-box"}
    assert route_names.gate(PATTERN, texts, False)[2].startswith("refusing: the title, body or note names")


def test_an_unusable_pattern_refuses_even_when_replacing():
    *_, line = route_names.gate("acme(", {"title": "t", "body": "b"}, True)
    assert line is not None and "not a usable regex" in line


def test_a_name_takes_one_placeholder_in_every_text_whatever_its_order():
    forward = _gate("acme-box", "globex-node and acme-box", True)
    backward = _gate("globex-node", "acme-box then globex-node", True)
    assert forward == ({"title": ACME, "body": f"{GLOBEX} and {ACME}"}, [("acme-box", ACME), ("globex-node", GLOBEX)], None)
    assert backward == ({"title": GLOBEX, "body": f"{ACME} then {GLOBEX}"}, forward[1], None)


def test_a_name_takes_the_same_placeholder_alone_and_beside_another_name():
    alone = _gate("t", "seen on acme-box", True)
    both = _gate("t", "seen on acme-box and globex-node", True)
    assert alone[1] == [("acme-box", ACME)]
    assert both[1] == [("acme-box", ACME), ("globex-node", GLOBEX)]


def test_the_placeholder_is_a_function_of_the_lower_cased_name():
    assert route_names.placeholder_for_name("acme-box") == route_names.placeholder_for_name("ACME-BOX")
    assert route_names.placeholder_for_name("acme-box") != route_names.placeholder_for_name("globex-node")
    assert route_names.placeholder_for_name("acme-box").startswith("host-") and len(ACME) == len("host-") + 3


def test_colliding_names_are_lengthened_and_no_other_name_changes():
    by_mark: dict[str, list[str]] = {}
    for name in (f"n{i}" for i in range(2000)):
        by_mark.setdefault(route_names.placeholder_for_name(name), []).append(name)
    pair = next(group[:2] for group in by_mark.values() if len(group) > 1)
    marks = route_names.placeholders([*pair, "acme-box"])
    assert marks[pair[0]] != marks[pair[1]] and marks["acme-box"] == ACME
    assert len(marks[pair[0]]) == len(marks[pair[1]]) == len("host-") + 4


def test_case_variants_of_one_host_take_one_placeholder():
    marks = route_names.placeholders(["Acme-Box", "acme-box", "globex-node"])
    assert marks == {"Acme-Box": ACME, "acme-box": ACME, "globex-node": GLOBEX}


def test_settle_stops_at_the_digest_width():
    marks = route_names._settle(["Acme-Box", "acme-box"], {"Acme-Box": 32, "acme-box": 32})
    assert marks["Acme-Box"] == marks["acme-box"]


def test_gate_survives_case_variant_hits():
    texts = {"body": "Acme-Box and acme-box"}
    refused = route_names.gate("(?i)acme-box", texts, False)
    assert refused[0] == texts and refused[2] is not None and "Acme-Box, acme-box" in refused[2]
    replaced = route_names.gate("(?i)acme-box", texts, True)
    assert replaced == ({"body": f"{ACME} and {ACME}"}, [("Acme-Box", ACME), ("acme-box", ACME)], None)


def test_a_placeholder_the_deny_pattern_matches_is_refused():
    texts = {"body": "seen on acme-box"}
    kept, pairs, line = route_names.gate("acme-box|host-[a-z]+", texts, True)
    assert kept == texts and pairs == []
    assert line is not None and ACME in line and "nothing was filed" in line


def test_a_placeholder_the_deny_pattern_does_not_match_is_filed():
    assert route_names.gate("acme-box", {"body": "seen on acme-box"}, True)[2] is None


def test_a_text_that_is_not_given_is_not_a_key():
    assert route_names.gate(PATTERN, {"title": "acme-box"}, True) == ({"title": ACME}, [("acme-box", ACME)], None)


def test_the_notice_says_the_rule_is_off_only_for_an_empty_pattern():
    assert route_names.skipped_notice("") == "names rule skipped: COXSWAIN_CLEAN_DENY is not set"
    assert route_names.skipped_notice(PATTERN) is None
