"""The forge probe's policy on literal inputs, and its edge against real git repositories in a temp folder."""

import socket
import subprocess

from agent_tools import forge_probe
from agent_tools.forge_probe import (
    Probe,
    State,
    claiming_allowed,
    classify,
    default_target,
    due,
    interval_of,
    run_probe,
    step,
)

OK = Probe(True, False, "origin answered")
DOWN = Probe(False, True, "could not resolve host")
BROKEN = Probe(False, False, "git is missing")


def test_the_first_call_probes_and_claiming_is_allowed_until_a_probe_fails():
    assert due(State(), 0.0, 60.0)
    assert claiming_allowed(State())


def test_a_failed_probe_blocks_claiming_until_the_interval_passes_and_a_second_probe_succeeds():
    blocked = step(State(), 0.0, 60.0, lambda: DOWN)
    assert blocked == State(DOWN, 0.0)
    assert not claiming_allowed(blocked)
    assert step(blocked, 59.0, 60.0, lambda: OK) is blocked  # inside the interval the answer stands, no probe
    resumed = step(blocked, 60.0, 60.0, lambda: OK)
    assert resumed == State(OK, 60.0)
    assert claiming_allowed(resumed)


def test_a_success_allows_claiming_and_waits_the_interval_before_the_next_probe():
    state = step(State(), 10.0, 60.0, lambda: OK)
    assert claiming_allowed(state)
    assert not due(state, 69.9, 60.0)
    assert due(state, 70.0, 60.0)


def test_a_probe_that_failed_for_a_reason_other_than_the_network_does_not_block():
    state = step(State(), 0.0, 60.0, lambda: BROKEN)
    assert claiming_allowed(state)


def test_a_still_failing_probe_keeps_claiming_blocked():
    again = step(State(DOWN, 0.0), 61.0, 60.0, lambda: DOWN)
    assert again == State(DOWN, 61.0)
    assert not claiming_allowed(again)


def test_classify_reads_exit_zero_as_ok_and_a_timeout_as_the_network():
    assert classify(0, "") == OK
    assert classify(124, "timed out: git ls-remote") == Probe(False, True, "origin listing timed out after 8s")


def test_classify_reads_recorded_outage_stderr_as_the_network_and_a_login_refusal_as_not():
    dns = "fatal: unable to access 'https://forge.example/r.git/': Could not resolve host: forge.example"
    refused = "fatal: unable to access 'https://forge.example/r.git/': Failed to connect: Connection refused"
    slow = "fatal: unable to access 'https://forge.example/r.git/': Connection timed out after 8001 milliseconds"
    assert [classify(128, text).network for text in (dns, refused, slow)] == [True, True, True]
    assert classify(128, "fatal: Authentication failed for 'https://forge.example/r.git/'").network is False


def test_classify_keeps_one_line_of_detail():
    assert classify(128, "fatal: unable to access 'https://h/r.git/':\nCould not resolve host: h\n").detail == (
        "Could not resolve host: h")


def test_classify_reads_any_other_failure_as_not_the_network():
    assert classify(128, "fatal: not a git repository\n") == Probe(False, False, "fatal: not a git repository")
    assert classify(128, "fatal: unable to access 'https://h/r.git/': The requested URL returned error: 403") == Probe(
        False, False, "fatal: unable to access 'https://h/r.git/': The requested URL returned error: 403")
    assert classify(1, "") == Probe(False, False, "git exited 1")


def test_interval_of_reads_a_positive_number_and_otherwise_the_default():
    name = forge_probe.INTERVAL_ENV
    assert interval_of({name: "0.5"}) == 0.5
    assert interval_of({name: "0"}) == forge_probe.INTERVAL_S
    assert interval_of({name: "soon"}) == forge_probe.INTERVAL_S
    assert interval_of({}) == forge_probe.INTERVAL_S


def _git(*args: str) -> None:
    subprocess.run(["git", *args], check=True, capture_output=True)


def test_run_probe_reads_a_reachable_origin_as_ok(tmp_path):
    origin, clone = tmp_path / "origin.git", tmp_path / "clone"
    _git("init", "--quiet", "--bare", str(origin))
    _git("init", "--quiet", str(clone))
    _git("-C", str(clone), "remote", "add", "origin", str(origin))
    assert run_probe(str(clone), timeout_s=20.0).ok


def test_run_probe_reads_a_refused_connection_as_the_network(tmp_path):
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        port = held.getsockname()[1]
    clone = tmp_path / "clone"
    _git("init", "--quiet", str(clone))
    _git("-C", str(clone), "remote", "add", "origin", f"http://127.0.0.1:{port}/o.git")
    got = run_probe(str(clone), timeout_s=20.0)
    assert (got.ok, got.network) == (False, True), got


def test_run_probe_with_no_checkout_found_cannot_run_and_names_the_missing_checkout():
    got = run_probe(None)
    assert (got.ok, got.network) == (False, False), got
    assert "no coxswain checkout" in got.detail, got


def test_the_default_target_is_the_checkout_until_the_override_names_another(tmp_path):
    clone = tmp_path / "clone"
    _git("init", "--quiet", str(clone))
    assert default_target({}, str(clone)) == str(clone)
    assert default_target({forge_probe.REPO_ENV: ""}, str(clone)) == str(clone)
    assert default_target({forge_probe.REPO_ENV: "elsewhere"}, str(clone)) == "elsewhere"
    assert default_target({}, None) is None
