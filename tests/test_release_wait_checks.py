import json

from devtools import cli, release, release_pr_checks, run_status
from devtools.cli import _await_checks, _runs_verdict

NO_CHECKS = (1, "no checks reported on the 'release/1.0' branch")
URL = "https://github.com/o/r/actions/runs/1"


class Clock:
    """A fake clock that only `sleep` advances; `sleeps` records every wait."""

    def __init__(self):
        self.t, self.sleeps = 0.0, []

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds


def _listing(runs):
    calls = []

    def list_runs():
        calls.append(1)
        return 0, json.dumps(runs)

    return list_runs, calls


def _wait(poll, list_runs):
    clock = Clock()
    result = _await_checks(poll, timeout_s=180.0, sleep=clock.sleep, now=clock.now, list_runs=list_runs, branch="release/1.0")
    return result, clock


def test_startup_failure_fails_on_first_poll_with_url_and_no_sleep():
    list_runs, _ = _listing([{"conclusion": "startup_failure", "name": "CI", "url": URL}])
    (ok, message), clock = _wait(lambda: NO_CHECKS, list_runs)
    assert not ok
    assert URL in message and "startup_failure" in message
    assert clock.sleeps == []


def test_startup_failure_after_a_retry_still_stops_before_timeout():
    answers = iter([[], [{"conclusion": "startup_failure", "name": "CI", "url": URL}]])

    def list_runs():
        return 0, json.dumps(next(answers))

    (ok, message), clock = _wait(lambda: NO_CHECKS, list_runs)
    assert not ok and URL in message
    assert clock.sleeps == [15]


def test_empty_run_list_at_timeout_says_no_workflow_ran():
    list_runs, _ = _listing([])
    (ok, message), _clock = _wait(lambda: NO_CHECKS, list_runs)
    assert not ok
    assert message.startswith("no checks reported within 180s")
    assert "no workflow ran for branch release/1.0" in message


def test_runs_without_startup_failure_at_timeout_says_runs_exist():
    list_runs, _ = _listing([{"conclusion": "success", "name": "CI", "url": URL}])
    (ok, message), clock = _wait(lambda: NO_CHECKS, list_runs)
    assert not ok
    assert "no checks reported within 180s, though runs exist" in message
    assert "no startup_failure among the runs for branch release/1.0" in message
    assert sum(clock.sleeps) >= 180


def test_green_and_failed_results_pass_through_without_listing_runs():
    list_runs, calls = _listing([])
    assert _wait(lambda: (0, "all good"), list_runs)[0] == (True, "green")
    assert _wait(lambda: (1, " build failed \n"), list_runs)[0] == (False, "build failed")
    assert calls == []


def test_unusable_listing_keeps_the_bare_timeout_message():
    for listing in (lambda: (1, "gh: boom"), lambda: (0, "not json")):
        (ok, message), _clock = _wait(lambda: NO_CHECKS, listing)
        assert (ok, message) == (False, "no checks reported within 180s")


def test_runs_verdict_none_on_bad_json_and_no_workflow_on_empty_list():
    assert _runs_verdict(lambda: (0, "{")) is None
    assert _runs_verdict(lambda: (0, "[]")).kind == "no_workflow"


def test_without_list_runs_behaviour_is_unchanged():
    clock = Clock()
    result = _await_checks(lambda: NO_CHECKS, sleep=clock.sleep, now=clock.now)
    assert result == (False, "no checks reported within 180s")


def test_classify_runs_and_pr_runs_state_scope_by_head_sha():
    old_sha, head_sha = "1" * 40, "2" * 40
    runs = [
        {"headSha": old_sha, "conclusion": "startup_failure", "status": "completed", "name": "CI", "url": URL},
        {"headSha": head_sha, "conclusion": "success", "status": "completed", "name": "CI", "url": URL},
    ]
    assert run_status.classify_runs(runs, head_sha=head_sha).kind == "unknown"
    assert run_status.pr_runs_state(runs, "release/1.0", head_sha=head_sha) == ("green", "")
    assert run_status.pr_runs_state([runs[0]], "release/1.0", head_sha=head_sha) == ("missing", "")
    pending = [{"headSha": head_sha, "status": "in_progress", "conclusion": None, "name": "CI", "url": URL}]
    assert run_status.pr_runs_state(pending, "release/1.0", head_sha=head_sha) == ("pending", "")
    failed = [{"headSha": head_sha, "status": "completed", "conclusion": "failure", "name": "CI", "url": URL}]
    assert run_status.pr_runs_state(failed, "release/1.0", head_sha=head_sha)[0] == "failed"


def test_declares_pr_trigger_reads_workflow_on_rules():
    assert release.declares_pr_trigger("on:\n  pull_request:\n  push:\n    branches: [main]\n", "release/1.0")
    assert release.declares_pr_trigger("on: [push, pull_request]\n", "release/1.0")
    assert release.declares_pr_trigger("on:\n  pull_request:\n    branches: [main]\n", "main")
    assert not release.declares_pr_trigger("on:\n  pull_request:\n    branches: [main]\n", "release/1.0")
    assert not release.declares_pr_trigger("on:\n  pull_request:\n    branches-ignore: ['release/*']\n", "release/1.0")
    assert not release.declares_pr_trigger("on:\n  push:\n    branches: [main]\n", "main")


def test_merge_back_ignores_other_sha_startup_failure_and_waits_for_pr_workflow(tmp_path):
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "ci.yml").write_text("on:\n  pull_request:\n")
    head_sha, old_sha = "a" * 40, "b" * 40
    branch = "release/2026.12.4"
    # Poll 1: pr checks reports no checks yet, run list has stale startup_failure for old_sha -> must NOT abort
    # Poll 2: pr checks exits 0 prematurely on push checks, run list has no PR run for head_sha yet -> retry
    # Poll 3: pr checks exits 0, run list shows PR run in_progress -> sleep and re-poll
    # Poll 4: pr checks exits 0, run list shows PR run completed success -> merge
    pr_check_answers = iter([NO_CHECKS, (0, "push-lint\tpass\n"), (0, "push-lint\tpass\n"), (0, "test\tpass\n")])
    run_list_answers = iter([
        (0, json.dumps([{"headSha": old_sha, "status": "completed", "conclusion": "startup_failure", "name": "CI", "url": URL}])),
        (0, json.dumps([{"headSha": old_sha, "status": "completed", "conclusion": "startup_failure", "name": "CI", "url": URL}])),
        (0, json.dumps([{"headSha": old_sha, "status": "completed", "conclusion": "startup_failure", "name": "CI", "url": URL}])),
        (0, json.dumps([{"headSha": head_sha, "status": "in_progress", "conclusion": None, "name": "CI", "url": URL}])),
        (0, json.dumps([{"headSha": head_sha, "status": "completed", "conclusion": "success", "name": "CI", "url": URL}])),
    ])
    calls = []

    def run(argv, cwd):
        calls.append(argv)
        if argv[:4] == ["git", "-C", str(tmp_path), "ls-remote"]:
            return 0, f"{head_sha}\trefs/heads/{branch}\n"
        if argv[:3] == ["gh", "pr", "list"]:
            return 0, '[{"number": 1}]'
        if argv[:3] == ["gh", "pr", "checks"]:
            return next(pr_check_answers)
        if argv[:3] == ["gh", "run", "list"]:
            assert "--event" in argv and argv[argv.index("--event") + 1] == "pull_request"
            return next(run_list_answers)
        if argv[:2] == ["gh", "api"]:
            return 1, "gh: Branch not protected (HTTP 404)"
        return 0, ""

    clock = Clock()
    ok, _ = cli._merge_back({"kind": "merge_back", "component": "coxswain", "branch": branch},
                            str(tmp_path), run, clock.sleep, clock.now)
    assert ok
    assert clock.sleeps == [15, 15, 15]
    assert any(argv[:3] == ["gh", "pr", "merge"] for argv in calls)


def test_wait_checks_scopes_run_list_to_pull_request_and_head_sha(tmp_path):
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "ci.yml").write_text("on:\n  pull_request:\n")
    head_sha, old_sha = "c" * 40, "d" * 40
    branch = "release/2026.12.4-bump"
    pr_check_answers = iter([NO_CHECKS, (0, "test\tpass\n")])
    run_list_answers = iter([
        (0, json.dumps([{"headSha": old_sha, "status": "completed", "conclusion": "startup_failure", "name": "CI", "url": URL}])),
        (0, json.dumps([{"headSha": head_sha, "status": "completed", "conclusion": "success", "name": "CI", "url": URL}])),
    ])
    calls = []

    def run(argv, cwd):
        calls.append(argv)
        if argv[:4] == ["git", "-C", str(tmp_path), "rev-parse"] and argv[4] == "HEAD":
            return 0, f"{head_sha}\n"
        if argv[:3] == ["gh", "pr", "checks"]:
            return next(pr_check_answers)
        if argv[:3] == ["gh", "run", "list"]:
            return next(run_list_answers)
        if argv[:2] == ["gh", "api"]:
            return 1, "gh: Branch not protected (HTTP 404)"
        return 0, ""

    clock = Clock()
    steps = [{"kind": "push", "component": "coxswain", "branch": branch},
             {"kind": "wait_checks", "component": "coxswain", "base": "release/2026.12.4"}]
    rc = cli._release_execute(steps, "2026.12.4", str(tmp_path), {}, str(tmp_path), run, {}, "",
                              sleep=clock.sleep, now=clock.now)
    assert rc == 0
    assert release_pr_checks.pr_run_list_argv(branch) in calls
