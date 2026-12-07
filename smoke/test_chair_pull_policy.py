"""The team cartridge's `intake.pull` decides whether a dry-run chair tick plans a pull, through the real `cox`.

The profile names a GitHub source and nothing else is queued, so every other condition of a pull holds. Under `on`,
the default, the tick would run a bare pull; under `off` it plans none; under `explicit` the pull names its label.
A cartridge that cannot be resolved plans none either.
"""

import json

import pytest

from smoke.conftest import TEAM

SOURCES = 'sources: {"github": {"repos": ["acme/widgets"]}}\n'


def _would(launchable, intake: object) -> list[str]:
    """The `would:` items of one dry-run tick, with `intake` set on the team cartridge (None leaves the key out)."""
    path = launchable.cartridges / TEAM / "cartridge.yaml"
    cartridge = json.loads(path.read_text(encoding="utf-8"))
    if intake is not None:
        cartridge["intake"] = intake
    path.write_text(json.dumps(cartridge, indent=2) + "\n", encoding="utf-8")
    profile = launchable.sandbox.home / ".config" / "agent-tools" / "profile.yaml"
    profile.write_text(profile.read_text(encoding="utf-8") + SOURCES, encoding="utf-8")
    done = launchable.sandbox.cox("chair", "run", "--once", "--dry-run", timeout=180)
    assert done.returncode == 0, done.stdout + done.stderr
    status = [line for line in done.stdout.splitlines() if line.startswith("chair ")]
    assert status, done.stdout + done.stderr
    would = [part for part in status[-1].split(" | ") if part.startswith("would: ")]
    return would[0].removeprefix("would: ").split(", ") if would else []


@pytest.mark.parametrize(
    ("intake", "pulls"),
    [
        (None, ["pull:?"]),
        ({"pull": "on"}, ["pull:?"]),
        ({"pull": "off"}, []),
        ({"pull": "explicit", "pull_label": "coxswain"}, ["pull:coxswain"]),
        ({"pull": "sometimes"}, []),
    ],
    ids=["absent", "on", "off", "explicit", "unresolvable"],
)
def test_the_cartridge_decides_whether_a_tick_plans_a_pull(launchable, intake, pulls):
    assert [item for item in _would(launchable, intake) if item.startswith("pull:")] == pulls
