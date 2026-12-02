from agent_tools import cli_route_launch, machine_refusal, worker

CLEAN = "python .github/check_clean.py . --require-names\n"
VARIABLE = "COXSWAIN_CLEAN_DENY"


def _repo(tmp_path, checks: str):
    (tmp_path / ".agent-checks").write_text(checks, encoding="utf-8")
    return str(tmp_path)


def test_a_repo_whose_clean_check_needs_unset_names_is_refused_naming_the_variable(tmp_path):
    sentence = cli_route_launch._names_refusal(_repo(tmp_path, CLEAN), {})
    assert sentence is not None and VARIABLE in sentence


def test_usable_names_or_no_clean_check_is_not_refused(tmp_path):
    assert cli_route_launch._names_refusal(_repo(tmp_path, CLEAN), {VARIABLE: "acme|globex"}) is None
    other = tmp_path / "other"
    other.mkdir()
    assert cli_route_launch._names_refusal(_repo(other, "pytest -q\n"), {}) is None


def test_a_launch_that_printed_the_marked_refusal_gives_the_claim_back_with_its_attempt_refunded(tmp_path):
    sentence = cli_route_launch._names_refusal(_repo(tmp_path, CLEAN), {}) or ""
    output = f"routing: {sentence}\n{machine_refusal.marked('machine', sentence)}\n"
    verdict, refusal = worker.launch_verdict(2, output, 1)
    assert refusal is not None and refusal.kind == "machine"
    assert verdict.kind == "retry" and verdict.refund and verdict.wait_s == 0
