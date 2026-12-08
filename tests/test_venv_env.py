import re
from pathlib import Path

from tests.venv_env import shared_venv_env

RENDER_TEST = Path(__file__).parent / "devtools" / "test_commands_render.py"
VENV_LINK = re.compile(r"symlink(_to)?\([^\n]*\.venv|\.venv[^\n]*symlink_to")


def links_a_venv(text: str) -> bool:
    return VENV_LINK.search(text) is not None


def test_the_result_keeps_the_entries_of_the_base() -> None:
    env = shared_venv_env({"PATH": "/bin", "HOME": "/h"})
    assert env["PATH"] == "/bin"
    assert env["HOME"] == "/h"


def test_the_result_carries_uv_no_sync_of_one() -> None:
    assert shared_venv_env({"PATH": "/bin"})["UV_NO_SYNC"] == "1"


def test_a_uv_no_sync_of_zero_in_the_base_is_overridden() -> None:
    assert shared_venv_env({"UV_NO_SYNC": "0"})["UV_NO_SYNC"] == "1"


def test_the_base_is_left_unchanged() -> None:
    base = {"PATH": "/bin", "UV_NO_SYNC": "0"}
    env = shared_venv_env(base)
    assert base == {"PATH": "/bin", "UV_NO_SYNC": "0"}
    assert env is not base


def test_links_a_venv_sees_a_symlink_to_a_venv() -> None:
    assert links_a_venv('(clone / ".venv").symlink_to(shared / ".venv")')
    assert links_a_venv('os.symlink(shared, clone / ".venv")')
    assert not links_a_venv('subprocess.run(["cox", "render"], env=env)')


def test_a_render_test_that_links_a_venv_uses_the_no_sync_env() -> None:
    text = RENDER_TEST.read_text() if RENDER_TEST.exists() else ""
    assert not links_a_venv(text) or "shared_venv_env" in text
