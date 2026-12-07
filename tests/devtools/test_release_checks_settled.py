import json

from devtools.release_checks_settled import judge_settled
from devtools.release_required_checks import Judgement


def _rows(*pairs):
    return json.dumps([{"name": n, "state": b, "bucket": b} for n, b in pairs])


def test_a_pending_row_is_pending_and_named():
    assert judge_settled(_rows(("lint", "pass"), ("build", "pending"))) == Judgement("pending", ("build",))


def test_no_rows_yet_is_missing():
    assert judge_settled("[]") == Judgement("missing")


def test_text_that_is_not_json_is_missing():
    assert judge_settled("no checks reported on this branch") == Judgement("missing")


def test_every_row_pass_or_skipping_is_green():
    assert judge_settled(_rows(("lint", "pass"), ("docs", "skipping"))) == Judgement("green")


def test_one_fail_beside_a_pending_row_is_failed_and_names_the_failure():
    assert judge_settled(_rows(("lint", "pending"), ("build", "fail"))) == Judgement("failed", ("build",))


def test_a_bucket_outside_the_known_values_is_pending():
    assert judge_settled(_rows(("build", "queued"))) == Judgement("pending", ("build",))
