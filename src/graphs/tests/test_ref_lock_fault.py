from harness import ref_lock_fault

REF_LOCK = "routing: git fetch origin in the checkout exited 1: error: cannot lock ref refs/remotes/origin/main"
RACED = "routing: git fetch origin in the checkout exited 1: error: fetching ref refs/remotes/origin/main failed: reference already exists"


def test_the_ref_lock_text_of_a_routing_fetch_is_a_harness_fault():
    assert ref_lock_fault.is_ref_lock_fault(REF_LOCK) is True
    assert ref_lock_fault.is_ref_lock_fault(REF_LOCK.upper() + "\n") is True


def test_git_2_53_reports_the_same_race_as_a_ref_that_already_exists():
    assert ref_lock_fault.is_ref_lock_fault(RACED) is True
    assert ref_lock_fault.is_ref_lock_text("error: fetching ref refs/remotes/origin/main failed: reference already exists\n") is True
    assert ref_lock_fault.is_ref_lock_text("fatal: reference already exists\n") is False
    assert ref_lock_fault.is_ref_lock_text("fatal: could not read from remote repository\n") is False
    assert ref_lock_fault.is_ref_lock_text("fatal: Cannot lock ref 'x'") is True
    assert ref_lock_fault.is_ref_lock_text("") is False


def test_an_unrelated_launch_failure_is_not_a_ref_lock_fault():
    assert ref_lock_fault.is_ref_lock_fault("routing: usage stop: weekly ceiling") is False
    assert ref_lock_fault.is_ref_lock_fault("") is False


def test_a_fetch_that_failed_for_a_network_reason_is_not_a_ref_lock_fault():
    down = "routing: git fetch origin in the checkout exited 128: fatal: unable to access: Could not resolve host: forge.example"
    assert ref_lock_fault.is_ref_lock_fault(down) is False


def test_a_cannot_lock_ref_from_another_command_is_not_a_routing_fetch_fault():
    assert ref_lock_fault.is_ref_lock_fault("error: cannot lock ref refs/heads/x: unable to resolve reference") is False
