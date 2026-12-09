from collections.abc import Mapping


def shared_venv_env(base: Mapping[str, str]) -> dict[str, str]:
    """A test that links a .venv to the shared venv must use this, because without UV_NO_SYNC the project runner syncs the shared venv to the linked clone and rewrites the editable install. The lane's own copy is `harness.worktree.shared_venv_env`, which also reorders PATH and is not importable from the root tests."""
    return {**base, "UV_NO_SYNC": "1"}
