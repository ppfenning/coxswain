"""The team cartridge's `intake.pull` decides whether a dry-run chair tick plans a pull, through the real `cox`.

The profile names a GitHub source and nothing else is queued, so every other condition of a pull holds. Under `on`,
the default, the tick would run a bare pull; under `off` it plans none; under `explicit` the pull names its label.
A cartridge that cannot be resolved plans none either. The last two cases run `cox route pull` for real over a `gh`
answered from a script on PATH: the explicit policy's own argv files only the labelled issues, as drafts.
"""

import json
import os
import sys
from pathlib import Path

import pytest

from agent_tools import route
from agent_tools.chair_exec_land import argv_for
from agent_tools.chair_plan_fill import pull_action
from agent_tools.intake_pull_policy import resolve_pull_policy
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


def _issue(n: int, *labels: str) -> dict:
    return {
        "number": n, "title": f"Fix {n}", "body": "b", "url": f"https://github.com/acme/widgets/issues/{n}",
        "labels": [{"name": name} for name in ("intake", *labels)],
    }


def _github_answering(launchable, issues: list[dict]) -> Path:
    """Put a `gh` on the sandbox's PATH that lists `issues` and accepts every mark, and name `acme/widgets` in the
    profile with a repository for it; returns the workspace's intake folder."""
    home = launchable.sandbox.home
    listing = home / "listing.json"
    listing.write_text(json.dumps(issues), encoding="utf-8")
    gh = home / "bin" / "gh"
    gh.parent.mkdir()
    gh.write_text(
        f"#!{sys.executable}\nimport sys\nargs = sys.argv[1:]\n"
        f"print(open({str(listing)!r}).read() if args[:2] == ['issue', 'list'] and 'intake:taken' not in args else '[]')\n",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    launchable.sandbox.env["PATH"] = os.pathsep.join([str(gh.parent), launchable.sandbox.env["PATH"]])
    widgets = home / "widgets"
    (widgets / ".git").mkdir(parents=True)
    profile = home / ".config" / "agent-tools" / "profile.yaml"
    profile.write_text(profile.read_text(encoding="utf-8") + f'{SOURCES}repo_map: {{"acme/widgets": "{widgets}"}}\n', encoding="utf-8")
    return launchable.sandbox.workspace / "intake"


def _filed(intake: Path) -> list[tuple[str, str]]:
    fronts = (route.parse_frontmatter(p.read_text(encoding="utf-8"))[0] for p in sorted(intake.glob("*.md")))
    return [(front["link"].rsplit("/", 1)[-1], front.get("stage", "")) for front in fronts]


def test_the_planned_explicit_pull_run_for_real_files_only_the_labelled_issue_as_a_draft(launchable):
    """The cartridge's `explicit` mode to its resolved policy, the planned action, `argv_for`, and the real `cox`."""
    path = launchable.cartridges / TEAM / "cartridge.yaml"
    cartridge = json.loads(path.read_text(encoding="utf-8"))
    cartridge["intake"] = {"pull": "explicit", "pull_label": "coxswain"}
    policy = resolve_pull_policy(cartridge, None)
    argv = argv_for(pull_action(policy))
    assert argv == ["cox", "route", "pull", "--label", "coxswain"]
    intake = _github_answering(launchable, [_issue(1), _issue(2, "coxswain"), _issue(3, "coxswain", "intake:ready")])
    done = launchable.sandbox.cox(*argv[1:])
    assert done.returncode == 0, done.stdout + done.stderr
    assert _filed(intake) == [("2", "draft"), ("3", "draft")]


def test_a_hand_run_pull_without_the_label_files_every_issue(launchable):
    intake = _github_answering(launchable, [_issue(1), _issue(2, "coxswain")])
    done = launchable.sandbox.cox("route", "pull")
    assert done.returncode == 0, done.stdout + done.stderr
    assert [number for number, _ in _filed(intake)] == ["1", "2"]
