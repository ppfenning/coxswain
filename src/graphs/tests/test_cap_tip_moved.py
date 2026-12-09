"""The "has the tip moved since the cap quarantine" decision, the quarantine read from review rounds, the git log it
parses, and the one final round the review loop grants after it: literal inputs only."""

from harness import review_loop
from harness.cap_tip_moved import CapQuarantine, Commit, cap_quarantine, log_args, parse_log, tip_moved
from harness.review_loop import BUDGET_SPENT, FINAL_PREFIX, FINAL_REVIEW, Progress, Round, Step

OURS = {"Cox-Initiative": ("ship",), "Cox-Phase": ("p1",), "Cox-Task": ("t1",)}
OTHER_PHASE = {"Cox-Initiative": ("ship",), "Cox-Phase": ("p2",)}
AT = "2026-12-08T09:03:00+00:00"
TIPPED = CapQuarantine(3, AT, "aaa", False)
UNTIPPED = CapQuarantine(3, AT, None, False)


def test_a_commit_with_the_phase_trailers_after_the_recorded_tip_moves_it():
    assert tip_moved(TIPPED, [Commit("bbb", "2026-12-08T09:29:00+00:00", OURS)], "ship", "p1")


def test_a_commit_without_the_phase_trailers_does_not_move_it():
    commits = [Commit("bbb", "2026-12-08T09:29:00+00:00", OTHER_PHASE), Commit("ccc", "2026-12-08T09:30:00+00:00", {})]
    assert not tip_moved(TIPPED, commits, "ship", "p1")
    assert not tip_moved(UNTIPPED, commits, "ship", "p1")


def test_no_commit_since_or_only_the_recorded_tip_is_not_a_move():
    assert not tip_moved(TIPPED, [], "ship", "p1")
    assert not tip_moved(TIPPED, [Commit("aaa", "2026-12-08T09:00:00+00:00", OURS)], "ship", "p1")


def test_with_no_tip_recorded_the_quarantine_time_decides():
    before = Commit("bbb", "2026-12-08T09:00:00Z", OURS)
    after = Commit("ccc", "2026-12-08T10:29:00+01:00", OURS)  # 09:29 UTC
    assert not tip_moved(UNTIPPED, [before], "ship", "p1")
    assert tip_moved(UNTIPPED, [before, after], "ship", "p1")
    assert not tip_moved(CapQuarantine(3, "", None, False), [after], "ship", "p1")  # no time: no guess
    assert not tip_moved(CapQuarantine(3, "not a time", None, False), [after], "ship", "p1")


def test_a_quarantine_whose_extra_round_was_used_never_qualifies():
    moved = [Commit("bbb", "2026-12-08T09:29:00+00:00", OURS)]
    assert not tip_moved(CapQuarantine(3, AT, "aaa", True), moved, "ship", "p1")
    assert not tip_moved(CapQuarantine(3, AT, None, True), moved, "ship", "p1")


def _row(number, verdict, reason="", head="", at=""):
    return {"round": number, "verdict": verdict, "reason": reason, "head_sha": head, "revision_json": {},
            "cost_usd": 0.0, "decided_at": at}


def test_cap_quarantine_reads_the_episode_s_last_budget_quarantine_with_its_tip_and_time():
    rows = [_row(1, "revise"), _row(2, "revise"), _row(3, "quarantine", f"{BUDGET_SPENT}: a helper twice", "aaa", AT)]
    assert cap_quarantine(rows) == CapQuarantine(3, AT, "aaa", False)
    assert cap_quarantine([*rows[:2], _row(3, "quarantine", BUDGET_SPENT, "", AT)]) == CapQuarantine(3, AT, None, False)
    granted = [*rows, _row(4, FINAL_REVIEW, "the branch moved")]
    assert cap_quarantine(granted) == CapQuarantine(3, AT, "aaa", True)
    again = [*granted, _row(5, "quarantine", f"{FINAL_PREFIX}: still twice", "bbb", "2026-12-09T00:00:00+00:00")]
    assert cap_quarantine(again) == CapQuarantine(5, "2026-12-09T00:00:00+00:00", "bbb", True)


def test_cap_quarantine_is_none_for_any_other_end():
    assert cap_quarantine([]) is None
    assert cap_quarantine([_row(1, "quarantine", "the goal is missed", "aaa", AT)]) is None
    assert cap_quarantine([_row(1, "approve", "", "aaa", AT)]) is None
    closed = [_row(1, "quarantine", BUDGET_SPENT, "aaa", AT), _row(2, review_loop.REOPENED)]
    assert cap_quarantine(closed) is None  # the episode it ended is over


def test_log_args_list_since_the_tip_or_since_the_time():
    assert log_args(TIPPED, "origin/b")[-1] == "aaa..origin/b"
    assert log_args(UNTIPPED, "origin/b")[-2:] == [f"--since={AT}", "origin/b"]


def test_parse_log_reads_sha_time_and_repeated_trailers():
    text = ("bbb\x1f2026-12-08T09:29:00+00:00\x1fCox-Initiative: ship\nCox-Phase: p1\nCox-Task: t1\nCox-Task: t2\n\x1e\n"
            "ccc\x1f2026-12-08T09:20:00+00:00\x1f\x1e\n")
    assert parse_log(text) == [
        Commit("bbb", "2026-12-08T09:29:00+00:00",
               {"Cox-Initiative": ("ship",), "Cox-Phase": ("p1",), "Cox-Task": ("t1", "t2")}),
        Commit("ccc", "2026-12-08T09:20:00+00:00", {}),
    ]
    assert parse_log("") == []


CAPPED = [Round(1, "revise", "dup"), Round(2, "revise", "dup"), Round(3, "quarantine", f"{BUDGET_SPENT}: dup")]
GRANTED = [*CAPPED, Round(4, FINAL_REVIEW, "moved")]


def test_the_final_review_row_runs_one_more_round_on_the_new_tip():
    assert review_loop.next(CAPPED, Progress()) == Step("finish", 3, "quarantined", f"{BUDGET_SPENT}: dup")
    assert review_loop.next(GRANTED, Progress()) == Step("smoke", 5)
    assert review_loop.next(GRANTED, Progress.of((), {5})) == Step("review", 5)


def test_the_final_round_is_final_approve_or_a_quarantine_naming_what_is_missing():
    assert review_loop.recorded(GRANTED, 5, "approve", "", Progress.of((), {5})) == ("approve", "", None)
    assert review_loop.recorded(GRANTED, 5, "revise", "still twice", Progress.of((), {5})) == (
        "quarantine", f"{FINAL_PREFIX}: still twice", None)
    ended = [*GRANTED, Round(5, "quarantine", f"{FINAL_PREFIX}: still twice")]
    assert review_loop.next(ended, Progress()) == Step("finish", 5, "quarantined", f"{FINAL_PREFIX}: still twice")


def test_the_final_round_buys_no_revision_even_under_the_cap():
    under = [Round(1, "quarantine", f"{BUDGET_SPENT}: money"), Round(2, FINAL_REVIEW, "moved"), Round(3, "revise", "x")]
    assert review_loop.next(under, Progress(), cap=9) == Step("finish", 3, "quarantined", BUDGET_SPENT)
