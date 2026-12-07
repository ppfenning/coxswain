from harness import ref_lock_fault

REF_LOCK = "routing: git fetch origin in the checkout exited 1: error: cannot lock ref refs/remotes/origin/main"


def test_the_ref_lock_text_of_a_routing_fetch_is_a_harness_fault():
    assert ref_lock_fault.is_ref_lock_fault(REF_LOCK) is True
    assert ref_lock_fault.is_ref_lock_fault(REF_LOCK.upper() + "\n") is True


def test_an_unrelated_launch_failure_is_not_a_ref_lock_fault():
    assert ref_lock_fault.is_ref_lock_fault("routing: usage stop: weekly ceiling") is False
    assert ref_lock_fault.is_ref_lock_fault("") is False


def test_a_fetch_that_failed_for_a_network_reason_is_not_a_ref_lock_fault():
    down = "routing: git fetch origin in the checkout exited 128: fatal: unable to access: Could not resolve host: forge.example"
    assert ref_lock_fault.is_ref_lock_fault(down) is False


def test_a_cannot_lock_ref_from_another_command_is_not_a_routing_fetch_fault():
    assert ref_lock_fault.is_ref_lock_fault("error: cannot lock ref refs/heads/x: unable to resolve reference") is False


def test_the_shared_ref_lock_text_is_one_of_the_markers():
    assert ref_lock_fault.REF_LOCK_TEXT in ref_lock_fault.MARKERS
