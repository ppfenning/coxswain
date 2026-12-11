import pytest

from agent_tools import route


def test_seat_scope_keeps_the_monthly_budget():
    parsed = route.parse_profile("spend:\n  monthly_budget_usd: 200\n  monthly_budget_scope: seat\n")
    assert parsed["monthly_budget_usd"] == 200.0


def test_an_absent_scope_keeps_the_monthly_budget():
    parsed = route.parse_profile("spend:\n  monthly_budget_usd: 200\n")
    assert parsed["monthly_budget_usd"] == 200.0


@pytest.mark.parametrize(
    "text",
    [
        "spend:\n  monthly_budget_scope: none\n  monthly_budget_usd: 200\n  weekly_ceiling_usd: 50\n",
        "spend:\n  monthly_budget_usd: 200\n  weekly_ceiling_usd: 50\n  monthly_budget_scope: none\n",
        "spend:\n  monthly_budget_usd: 200\n  weekly_ceiling_usd: 50\n  monthly_budget_scope: \"None\"\n",
    ],
)
def test_none_scope_drops_the_monthly_budget_and_keeps_the_other_limits(text):
    parsed = route.parse_profile(text)
    assert "monthly_budget_usd" not in parsed
    assert "monthly_budget_scope" not in parsed
    assert parsed["weekly_ceiling_usd"] == 50.0


def test_none_scope_without_a_budget_parses():
    assert route.parse_profile("spend:\n  monthly_budget_scope: none\n") == {"assume": "a"}


def test_an_invalid_scope_is_a_profile_error_naming_the_key():
    with pytest.raises(route.ProfileError, match="monthly_budget_scope"):
        route.parse_profile("spend:\n  monthly_budget_scope: bogus\n")


def test_seat_scope_still_refuses_a_budget_of_zero():
    with pytest.raises(route.ProfileError):
        route.parse_profile("spend:\n  monthly_budget_usd: 0\n  monthly_budget_scope: seat\n")
