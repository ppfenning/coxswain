"""The H10 gate: a patch that adds a patched seam to a test is refused before handoff and review."""

from __future__ import annotations

import pytest

from graphs.delivery import lifecycle_propose
from graphs.delivery.h10_gate import h10_finding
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
        '    monkeypatch.setattr(time, "sleep", lambda s: None)',
        '    monkeypatch.setattr("os.getcwd", lambda: ".")',
        '    mocker.patch("graphs.delivery.mod.run")',
        "    mocker.patch.object(mod, 'run')",
        '    with mock.patch("subprocess.run"):',
        '    with unittest.mock.patch("subprocess.run"):',
        '@patch("mod.run")',
        "    with patch.object(mod, 'run'):",
    ],
)
def test_each_way_to_patch_a_target_is_flagged(line: str) -> None:
    assert h10_finding(_diff("tests/test_a.py", (f"+{line}",)))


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
