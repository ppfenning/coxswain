from graphs.delivery.clean_gate import names_missing

CLEAN = {"name": "clean", "cmd": "python .github/check_clean.py . --require-names"}
CLEAN_WITHOUT_FLAG = {"name": "clean", "cmd": "python .github/check_clean.py ."}
OTHER = {"name": "tests", "cmd": "pytest -q"}
VARIABLE = "COXSWAIN_CLEAN_DENY"


def test_no_clean_entry_needs_no_names():
    assert names_missing([OTHER], {}) is None
    assert names_missing([], {}) is None


def test_a_clean_entry_with_the_variable_unset_is_refused_by_name():
    sentence = names_missing([OTHER, CLEAN], {})
    assert sentence is not None
    assert VARIABLE in sentence
    assert "checks could not run" in sentence
    assert "environment file" in sentence


def test_an_empty_value_is_refused():
    assert names_missing([CLEAN], {VARIABLE: ""}) is not None


def test_an_unusable_pattern_is_refused_without_its_value():
    sentence = names_missing([CLEAN], {VARIABLE: "(unclosed"})
    assert sentence is not None
    assert "(unclosed" not in sentence


def test_a_usable_pattern_passes():
    assert names_missing([CLEAN], {VARIABLE: "acme|globex"}) is None


def test_a_clean_entry_without_the_flag_needs_no_names():
    assert names_missing([CLEAN_WITHOUT_FLAG], {}) is None
