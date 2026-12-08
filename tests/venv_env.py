from collections.abc import Mapping


def shared_venv_env(base: Mapping[str, str]) -> dict[str, str]:
    """A test that links a .venv to the shared venv must use this, because without UV_NO_SYNC the project runner syncs the shared venv to the linked clone and rewrites the editable install."""
    return {**base, "UV_NO_SYNC": "1"}
