"""The H10 gate: a patch that adds a patched seam to a test is refused before handoff and review."""

from __future__ import annotations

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
    patch = _diff("tests/test_a.py", (" import mod", " ", f"+{HIT}", "+    assert mod.x == 1"))
    finding = h10_finding(patch)
    assert finding is not None
    assert finding.splitlines()[0].startswith("The H10 check")
    assert f"  tests/test_a.py:3: {HIT.strip()}" in finding
    assert "pure function" in finding and "smoke case" in finding


def test_the_same_text_in_a_source_file_is_not_flagged() -> None:
    assert h10_finding(_diff("src/mod.py", (" import mod", f"+{HIT}"))) is None


def test_a_removed_line_and_a_context_line_are_not_flagged() -> None:
    patch = _diff("tests/test_a.py", (f"-{HIT}", f" {HIT}", "+    assert True"))
    assert h10_finding(patch) is None


def test_setenv_setitem_and_chdir_are_not_flagged() -> None:
    body = ('+    monkeypatch.setenv("A", "1")', '+    monkeypatch.setitem(d, "k", 1)', "+    monkeypatch.chdir(tmp_path)")
    assert h10_finding(_diff("tests/test_a.py", body)) is None


def test_every_test_path_shape_is_flagged_and_a_lookalike_is_not() -> None:
    flagged = ("smoke/x.py", "pkg/test/x.py", "a/fixtures/x.py", "pkg/test_x.py", "pkg/x_test.py", "pkg/conftest.py")
    assert all(h10_finding(_diff(path, (f"+{HIT}",))) for path in flagged)
    assert h10_finding(_diff("pkg/contest.py", (f"+{HIT}",))) is None


def test_hits_across_two_files_are_both_quoted() -> None:
    patch = _diff("tests/test_a.py", (f"+{HIT}",)) + _diff("smoke/test_b.py", (" x", f"+{HIT}"))
    finding = h10_finding(patch) or ""
    assert "tests/test_a.py:1:" in finding and "smoke/test_b.py:2:" in finding


def test_the_needle_in_a_string_a_backticked_sentence_or_a_comment_is_not_flagged() -> None:
    body = (
        '+    assert "A unit test adds no `monkeypatch.setattr`, mock, stub or fake on the code\'s own seams." in text',
        '+    assert "The harness flags an added `monkeypatch.setattr` in a test before review" in text',
        '+    text = "monkeypatch.setattr(mod, x, 1)"',
        "+    # monkeypatch.setattr(mod, x, 1) is what H10 refuses",
    )
    assert h10_finding(_diff("tests/test_a.py", body)) is None


def test_a_call_after_code_or_split_over_lines_is_flagged() -> None:
    body = ("+    with ctx: monkeypatch.setattr(mod, 'x', 1)", "+    monkeypatch.setattr (", '+        mod, "x", 1)')
    finding = h10_finding(_diff("tests/test_a.py", body)) or ""
    assert "tests/test_a.py:1:" in finding and "tests/test_a.py:2:" in finding


def test_more_than_twenty_hits_are_capped_and_counted() -> None:
    finding = h10_finding(_diff("tests/test_a.py", tuple(f"+{HIT}  # {n}" for n in range(25)))) or ""
    assert finding.count("tests/test_a.py:") == 20
    assert "  +5 more" in finding


def test_with_h10_puts_the_clean_text_first_and_returns_none_for_nothing() -> None:
    patch = _diff("tests/test_a.py", (f"+{HIT}",))
    joined = with_h10("clean text", patch) or ""
    assert joined.startswith("clean text\n\nThe H10 check")
    assert (with_h10(None, patch) or "").startswith("The H10 check")
    assert with_h10("clean text", "") == "clean text"
    assert with_h10(None, "") is None


def test_a_patch_of_the_clock_or_the_standard_library_is_not_flagged() -> None:
    body = ('+    monkeypatch.setattr(time, "sleep", lambda s: None)', '+    monkeypatch.setattr("os.getcwd", lambda: ".")')
    assert h10_finding(_diff("tests/test_a.py", body)) is None


def test_a_patch_of_the_codes_own_module_by_name_or_dotted_string_is_flagged() -> None:
    body = ('+    monkeypatch.setattr("graphs.delivery.mod.x", 1)', '+    monkeypatch.setattr(mod, "x", 1)')
    finding = h10_finding(_diff("tests/test_a.py", body)) or ""
    assert "tests/test_a.py:1:" in finding and "tests/test_a.py:2:" in finding


def test_a_setattr_on_a_monkeypatch_context_name_is_flagged() -> None:
    body = ("+    with monkeypatch.context() as m:", '+        m.setattr(mod, "x", 1)', '+    other.setattr(mod, "x", 1)')
    finding = h10_finding(_diff("tests/test_a.py", body)) or ""
    assert "tests/test_a.py:2:" in finding and "tests/test_a.py:3:" not in finding


def test_mocker_patch_of_the_codes_own_seam_is_flagged_and_of_the_standard_library_is_not() -> None:
    assert h10_finding(_diff("tests/test_a.py", ('+    mocker.patch("graphs.delivery.mod.run")',)))
    assert h10_finding(_diff("tests/test_a.py", ("+    mocker.patch.object(mod, 'run')",)))
    assert h10_finding(_diff("tests/test_a.py", ('+    mocker.patch("subprocess.run")',))) is None


def _build(build_response: dict, *lines: str) -> dict:
    patch = _diff("tests/test_a.py", (" import mod", *(f"+{line}" for line in lines)))
    return {**build_response, "patch": patch, "files_touched": ["tests/test_a.py"]}


def _run(cartridge, scripted):
    return lifecycle_propose.run(
        {"run_id": "run-1", "date": "2026-12-02", "ticket": "TICKET-1", "cartridge": cartridge}, scripted
    )


def test_a_build_adding_a_setattr_is_a_revise_with_no_reviewer_and_the_retry_is_approved(
    cartridge, plan_response, build_response
) -> None:
    first = _build(build_response, HIT, "    assert mod.x == 1")
    second = _build(build_response, "def test_x_is_one_by_default() -> None:", "    assert mod.compute(1) == 1")
    scripted = ScriptedRunner({"plan": plan_response, "build": [first, second], "review_charter": [APPROVE]})
    result = _run(cartridge, scripted)

    rounds = result["fix_loop"]["rounds"]
    assert [(r["attempt"], r["source"], r["verdict"]) for r in rounds] == [
        (1, "clean check", "revise"),
        (2, "review", "approve"),
    ]
    assert rounds[0]["findings"] == ["clean check"]
    assert [c["role"] for c in scripted.calls if c["role"] in ("build", "review_charter")] == [
        "build",
        "build",
        "review_charter",
    ]
    retry_prompt = next(c["prompt"] for c in scripted.calls if c["role"] == "build" and "Standing critique" in c["prompt"])
    assert "(clean check)" in retry_prompt and "The H10 check" in retry_prompt
    assert f"tests/test_a.py:2: {HIT.strip()}" in retry_prompt
    evidence = {e["check"]: e["output"] for e in result["proposals"][0]["evidence"]}
    assert evidence["fix loop"] == "approved on attempt 2 of 3"


def test_a_retry_that_still_adds_a_setattr_is_flagged_again_with_no_reviewer(
    cartridge, plan_response, build_response
) -> None:
    builds = [
        _build(build_response, HIT, "    assert mod.x == 1"),
        _build(build_response, "def test_x_still_patched() -> None:", HIT.replace('"x", 1', '"y", 2'), "    assert mod.y == 2"),
        _build(build_response, "def test_x_is_one_by_default() -> None:", "    assert mod.compute(1) == 1"),
    ]
    scripted = ScriptedRunner({"plan": plan_response, "build": builds, "review_charter": [APPROVE]})
    result = _run(cartridge, scripted)

    assert [(r["attempt"], r["source"]) for r in result["fix_loop"]["rounds"]] == [
        (1, "clean check"),
        (2, "clean check"),
        (3, "review"),
    ]
    assert len([c for c in scripted.calls if c["role"] == "review_charter"]) == 1
