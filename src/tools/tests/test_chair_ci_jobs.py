from agent_tools.chair_ci_jobs import never_started, run_is_green


def test_only_setup_step_with_null_conclusion_is_never_started():
    payload = {
        "jobs": [
            {
                "name": "test",
                "conclusion": None,
                "steps": [{"name": "Set up job", "number": 1, "conclusion": None}],
            }
        ]
    }
    assert never_started(payload) is True


def test_failed_job_without_steps_is_never_started():
    payload = {"jobs": [{"name": "test", "conclusion": "failure", "steps": []}]}
    assert never_started(payload) is True


def test_later_failed_step_is_a_real_failure():
    payload = {
        "jobs": [
            {
                "name": "test",
                "conclusion": "failure",
                "steps": [
                    {"name": "Set up job", "number": 1, "conclusion": "success"},
                    {"name": "Run tests", "number": 2, "conclusion": "failure"},
                ],
            }
        ]
    }
    assert never_started(payload) is False


def test_one_real_failure_among_never_started_jobs_is_false():
    payload = {
        "jobs": [
            {
                "name": "lint",
                "conclusion": "failure",
                "steps": [{"name": "Set up job", "number": 1, "conclusion": ""}],
            },
            {
                "name": "test",
                "conclusion": "failure",
                "steps": [
                    {"name": "Set up job", "number": 1, "conclusion": "success"},
                    {"name": "Run tests", "number": 2, "conclusion": "failure"},
                ],
            },
        ]
    }
    assert never_started(payload) is False


def test_all_jobs_success_has_no_failed_job():
    payload = {
        "jobs": [
            {
                "name": "test",
                "conclusion": "success",
                "steps": [{"name": "Set up job", "number": 1, "conclusion": "success"}],
            }
        ]
    }
    assert never_started(payload) is False


def test_empty_jobs_is_false():
    assert never_started({"jobs": []}) is False


def _jobs(conclusions: dict[str, str]) -> dict:
    return {"jobs": [{"name": name, "conclusion": conclusion} for name, conclusion in conclusions.items()]}


def test_required_jobs_success_with_the_optional_macos_job_cancelled_is_green():
    assert run_is_green(_jobs({"unit": "success", "lint": "success", "unit-macos-py312": "cancelled"})) is True


def test_a_failed_required_job_is_not_green_even_when_the_macos_job_passed():
    assert run_is_green(_jobs({"unit": "failure", "lint": "success", "unit-macos-py312": "success"})) is False


def test_skipped_optional_jobs_beside_a_succeeded_required_job_are_green():
    assert run_is_green(_jobs({"unit": "success", "unit-macos-py312": "skipped"})) is True


def test_a_run_with_no_jobs_is_not_green():
    assert run_is_green({"jobs": []}) is False
    assert run_is_green({}) is False


def test_a_run_whose_only_passing_jobs_are_optional_is_not_green():
    assert run_is_green(_jobs({"unit-macos-py312": "success", "unit-macos-py313": "success"})) is False
