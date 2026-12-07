from __future__ import annotations

import pytest

from core.landing import (
    base_by_kind_problems,
    initiative_branch_name,
    is_kind_word,
    landing_config_problems,
    resolve_target_branch,
    valid_branch,
)

CARTRIDGE = {"landing_areas": {"target_branch": "release"}}


@pytest.mark.parametrize("name", ["main", "feature/x-1", "release-2.0", "a.b", "v1@x"])
def test_valid_branch_accepts_bare_names(name: str) -> None:
    assert valid_branch(name, "initiative") == name


@pytest.mark.parametrize(
    "name",
    ["", "a b", "a\tb", "a\x7fb", "a~b", "a^b", "a:b", "a?b", "a*b", "a[b", "a\\b", "a..b", "a@{b",
     "-a", "/a", "a/", "a.", "a.lock", 3, None, ["main"]],
)  # fmt: skip
def test_valid_branch_refuses_broken_names(name: object) -> None:
    with pytest.raises(ValueError) as err:
        valid_branch(name, "epic")
    assert str(err.value) == f"epic target_branch must be a valid branch name, got {name!r}"


def test_initiative_wins_over_epic_and_cartridge() -> None:
    assert resolve_target_branch(CARTRIDGE, "epic-b", "init-b") == "init-b"


def test_epic_wins_over_cartridge() -> None:
    assert resolve_target_branch(CARTRIDGE, "epic-b", None) == "epic-b"


def test_cartridge_value_applies_alone() -> None:
    assert resolve_target_branch(CARTRIDGE, None, None) == "release"


@pytest.mark.parametrize("cartridge", [{}, {"landing_areas": {}}, {"landing_areas": None}])
def test_none_when_nothing_is_set(cartridge: dict) -> None:
    assert resolve_target_branch(cartridge, None, None) is None


def test_bad_initiative_value_is_refused() -> None:
    with pytest.raises(ValueError, match="initiative target_branch must be a valid branch name, got 'a..b'"):
        resolve_target_branch(CARTRIDGE, "epic-b", "a..b")


def test_bad_epic_value_is_refused_even_when_initiative_would_win() -> None:
    with pytest.raises(ValueError, match="epic target_branch must be a valid branch name, got '-x'"):
        resolve_target_branch(CARTRIDGE, "-x", "init-b")


def test_bad_cartridge_value_is_refused_even_when_initiative_would_win() -> None:
    with pytest.raises(ValueError, match="cartridge target_branch must be a valid branch name, got 'a b'"):
        resolve_target_branch({"landing_areas": {"target_branch": "a b"}}, "epic-b", "init-b")


def test_empty_string_is_refused_not_skipped() -> None:
    with pytest.raises(ValueError, match="epic target_branch"):
        resolve_target_branch(CARTRIDGE, "", None)


BY_KIND = {"landing_areas": {"base_by_kind": {"hotfix": "main"}, "target_branch": "release"}}
BAD_WORDS = "landing_areas.base_by_kind must map a lowercase word to a valid branch name"


def test_kind_entry_wins_over_epic_and_cartridge() -> None:
    assert resolve_target_branch(BY_KIND, "epic-b", None, "hotfix") == "main"


def test_initiative_wins_over_kind_entry() -> None:
    assert resolve_target_branch(BY_KIND, "epic-b", "init-b", "hotfix") == "init-b"


def test_kind_with_no_entry_falls_through_to_epic_then_cartridge() -> None:
    assert resolve_target_branch(BY_KIND, "epic-b", None, "feature") == "epic-b"
    assert resolve_target_branch(BY_KIND, None, None, "feature") == "release"


def test_default_is_unchanged_when_kind_is_absent() -> None:
    assert resolve_target_branch(BY_KIND, "epic-b", None) == "epic-b"
    assert resolve_target_branch(BY_KIND, None, None) == "release"
    assert resolve_target_branch({"landing_areas": {"base_by_kind": {"hotfix": "main"}}}, None, None) is None


def test_bad_kind_entry_is_refused_even_when_the_initiative_wins() -> None:
    cartridge = {"landing_areas": {"base_by_kind": {"hotfix": "a..b"}}}
    with pytest.raises(ValueError, match="base_by_kind target_branch must be a valid branch name, got 'a..b'"):
        resolve_target_branch(cartridge, None, "init-b", "other")


@pytest.mark.parametrize("value", [{"hotfix": "main"}, {"hotfix": "release/2.0", "docs": "main"}, None])
def test_base_by_kind_problems_accepts_a_word_to_branch_map(value: object) -> None:
    assert base_by_kind_problems(value) == []


@pytest.mark.parametrize("value", [["main"], "main", {"Hot": "main"}, {"": "main"}, {"hotfix": "bad..name"}, {"hotfix": 3}, {3: "main"}])
def test_base_by_kind_problems_refuses_a_bad_map(value: object) -> None:
    assert base_by_kind_problems(value) == [BAD_WORDS]


def test_landing_config_problems_checks_base_by_kind_without_an_initiative_pr_block() -> None:
    assert landing_config_problems({"base_by_kind": {"Hot": "main"}}) == [BAD_WORDS]
    assert landing_config_problems({"base_by_kind": {"hotfix": "main"}}) == []


def test_a_main_target_renders_the_main_branch_template() -> None:
    cartridge = {"landing_areas": {"initiative_pr": {"branch": {"develop": "feat/{name}", "main": "fix/{name}"}}}}
    assert initiative_branch_name(cartridge, {"id": "Fix-Login", "title": "Fix login"}, "main") == "fix/fix-login"


@pytest.mark.parametrize("word", ["hotfix", "a-b", "v2"])
def test_is_kind_word_accepts_a_lowercase_word(word: str) -> None:
    assert is_kind_word(word)


@pytest.mark.parametrize("word", ["", "Hot", "a b", "a_b", 3, None])
def test_is_kind_word_refuses_anything_else(word: object) -> None:
    assert not is_kind_word(word)
