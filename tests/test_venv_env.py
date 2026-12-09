from tests.venv_env import shared_venv_env


def test_the_result_sets_uv_no_sync_over_the_base_and_keeps_its_other_entries() -> None:
    assert shared_venv_env({"PATH": "/bin", "UV_NO_SYNC": "0"}) == {"PATH": "/bin", "UV_NO_SYNC": "1"}
