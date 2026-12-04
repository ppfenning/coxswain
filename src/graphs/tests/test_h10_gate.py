"""The H10 gate: a patch that adds a patched seam to a test is refused before handoff and review."""

from __future__ import annotations

import pytest

from graphs.delivery import lifecycle_propose
from graphs.delivery.h10_gate import h10_finding, with_h10
from runner import ScriptedRunner

HIT = '    monkeypatch.setattr(mod, "x", 1)'
APPROVE = {"verdict": "approve", "findings": [], "rationale": "ok"}


def _diff(path: str, body: tuple[str, ...]) -> str:
    """One modified file; `body` lines open with a space, `+` or `-`, and the hunk counts are computed."""
    old = sum(1 for line in body if not line.startswith("+"))
    new = sum(1 for line in body if not line.startswith("-"))
    text = "".join(f"{line}\n" for line in body)
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1,{old} +1,{new} @@\n{text}"


def test_an_added_setattr_in_a_test_file_is_flagged_with_its_file_and_line() -> None:
    finding = h10_finding(_diff("tests/test_a.py", (" import mod", " ", f"+{HIT}", "+    assert mod.x == 1")))
    assert finding is not None
    assert f"  tests/test_a.py:3: {HIT.strip()}" in finding
    assert "pure function" in finding and "smoke case" in finding


@pytest.mark.parametrize(
    "line",
    [
        '    monkeypatch.setattr(mod, "x", 1)',
        '    monkeypatch.setattr("graphs.delivery.mod.x", 1)',
        '    mocker.patch("graphs.delivery.mod.run")',
        "    mocker.patch.object(mod, 'run')",
        '    with mock.patch("graphs.delivery.mod.run"):',
        '    with unittest.mock.patch("graphs.delivery.mod.run"):',
        '@patch("mod.run")',
        "    with patch.object(mod, 'run'):",
        "    monkeypatch.setattr (",
        "    monkeypatch.setattr(",
    ],
)
def test_each_way_to_patch_a_seam_is_flagged(line: str) -> None:
    assert h10_finding(_diff("tests/test_a.py", (f"+{line}",)))


@pytest.mark.parametrize(
    "line",
    [
        '    monkeypatch.setattr(time, "sleep", lambda s: None)',
        '    monkeypatch.setattr(subprocess, "run", fake)',
        '    monkeypatch.setattr("os.getcwd", lambda: ".")',
        '    mocker.patch("subprocess.run")',
        '    with mock.patch("subprocess.run"):',
        '@patch("os.getcwd")',
        "    result = patch(text)",
    ],
)
def test_a_patch_of_the_clock_or_the_standard_library_or_a_call_named_patch_is_not_flagged(line: str) -> None:
    assert h10_finding(_diff("tests/test_a.py", (f"+{line}",))) is None


@pytest.mark.parametrize(
    "path, flagged",
    [
        ("tests/x.py", True),
        ("smoke/x.py", True),
        ("smoke/gh_replay.py", True),
        ("pkg/test/x.py", True),
        ("a/fixtures/x.py", True),
        ("src/graphs/tests/support.py", True),
        ("smoke/test_x.py", True),
        ("pkg/test_x.py", True),
        ("pkg/x_test.py", True),
        ("pkg/conftest.py", True),
        ("pkg/contest.py", False),
        ("pkg/x.py", False),
    ],
)
def test_every_test_path_shape_is_flagged_and_a_lookalike_is_not(path: str, flagged: bool) -> None:
    assert bool(h10_finding(_diff(path, (f"+{HIT}",)))) is flagged


def test_more_than_twenty_hits_are_capped_and_counted() -> None:
    finding = h10_finding(_diff("tests/test_a.py", tuple(f"+{HIT}  # {n}" for n in range(25)))) or ""
    assert finding.count("tests/test_a.py:") == 20
    assert "  +5 more" in finding


def test_with_h10_puts_the_clean_text_first_and_returns_none_for_nothing() -> None:
    patch = _diff("tests/test_a.py", (f"+{HIT}",))
    assert (with_h10("clean text", patch) or "").startswith("clean text\n\nThe H10 check")
    assert (with_h10(None, patch) or "").startswith("The H10 check")
    assert with_h10("clean text", "") == "clean text"
    assert with_h10(None, "") is None


def test_a_setattr_on_a_monkeypatch_context_name_is_flagged_and_on_another_name_is_not() -> None:
    body = ("+    with monkeypatch.context() as m:", '+        m.setattr(mod, "x", 1)', '+    other.setattr(mod, "x", 1)')
    finding = h10_finding(_diff("tests/test_a.py", body)) or ""
    assert "tests/test_a.py:2:" in finding and "tests/test_a.py:3:" not in finding


@pytest.mark.parametrize(
    "path, body",
    [
        ("src/mod.py", (f"+{HIT}",)),
        ("tests/test_a.py", (f"-{HIT}", f" {HIT}", "+    assert True")),
        ("tests/test_a.py", ('+    monkeypatch.setenv("A", "1")', "+    monkeypatch.chdir(tmp_path)")),
        ("tests/test_a.py", ('+    text = "monkeypatch.setattr(mod, x, 1)"', "+    # mock.patch(mod) is what H10 refuses")),
        ("tests/test_a.py", ("+def patch(text: str) -> str:", "+    return dispatch(text)")),
    ],
)
def test_a_line_that_does_not_patch_a_target_in_a_test_is_not_flagged(path: str, body: tuple[str, ...]) -> None:
    assert h10_finding(_diff(path, body)) is None


def _build(build_response: dict, *lines: str) -> dict:
    patch = _diff("tests/test_a.py", (" import mod", *(f"+{line}" for line in lines)))
    return {**build_response, "patch": patch, "files_touched": ["tests/test_a.py"]}


def test_a_build_adding_a_setattr_is_a_revise_with_no_reviewer_and_the_retry_is_approved(
    cartridge, plan_response, build_response
) -> None:
    first = _build(build_response, HIT, "    assert mod.x == 1")
    second = _build(build_response, "def test_x_is_one_by_default() -> None:", "    assert mod.compute(1) == 1")
    scripted = ScriptedRunner({"plan": plan_response, "build": [first, second], "review_charter": [APPROVE]})
    result = lifecycle_propose.run(
        {"run_id": "run-1", "date": "2026-12-02", "ticket": "TICKET-1", "cartridge": cartridge}, scripted
    )

    rounds = result["fix_loop"]["rounds"]
    assert [(r["attempt"], r["source"], r["verdict"]) for r in rounds] == [
        (1, "clean check", "revise"),
        (2, "review", "approve"),
    ]
    assert [c["role"] for c in scripted.calls if c["role"] in ("build", "review_charter")] == [
        "build",
        "build",
        "review_charter",
    ]
    retry_prompt = next(c["prompt"] for c in scripted.calls if c["role"] == "build" and "Standing critique" in c["prompt"])
    assert f"tests/test_a.py:2: {HIT.strip()}" in retry_prompt


def test_a_retry_that_still_adds_a_setattr_is_flagged_again_with_no_reviewer(
    cartridge, plan_response, build_response
) -> None:
    builds = [
        _build(build_response, HIT, "    assert mod.x == 1"),
        _build(build_response, "def test_x_still_patched() -> None:", HIT.replace('"x", 1', '"y", 2'), "    assert mod.y == 2"),
        _build(build_response, "def test_x_is_one_by_default() -> None:", "    assert mod.compute(1) == 1"),
    ]
    scripted = ScriptedRunner({"plan": plan_response, "build": builds, "review_charter": [APPROVE]})
    result = lifecycle_propose.run(
        {"run_id": "run-1", "date": "2026-12-02", "ticket": "TICKET-1", "cartridge": cartridge}, scripted
    )

    assert [(r["attempt"], r["source"]) for r in result["fix_loop"]["rounds"]] == [
        (1, "clean check"),
        (2, "clean check"),
        (3, "review"),
    ]
    assert len([c for c in scripted.calls if c["role"] == "review_charter"]) == 1
