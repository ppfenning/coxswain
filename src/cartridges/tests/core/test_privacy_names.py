from core.privacy_names import NAMES_VARIABLE, names_usable


def test_the_variable_is_the_one_check_clean_reads():
    assert NAMES_VARIABLE == "COXSWAIN_CLEAN_DENY"


def test_an_unset_or_empty_value_is_not_usable():
    assert names_usable(None) is False
    assert names_usable("") is False


def test_a_value_that_is_no_regex_is_not_usable():
    assert names_usable("(unclosed") is False


def test_a_compiling_value_is_usable():
    assert names_usable("acme|globex") is True
