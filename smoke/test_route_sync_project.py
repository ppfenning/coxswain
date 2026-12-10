"""`cox route sync` with `tracker_project` set, run through the installed `cox` and a fake `gh` first on PATH.

The unit tests of the planner and of `execute` hand both a double for `gh`, so a profile key that never reaches the
board passes there. Here the profile names `org-a/7` and the fake `gh` logs every argv it receives: each synced issue
must be added to that project, and its State column set through the project-set mutation.
"""

import json
import re
from dataclasses import replace

from smoke import plan

FIELDS = {"fields": [
    {"id": "F_STATE", "name": "State", "options": [{"id": f"O_{name.upper()}", "name": name}
                                                    for name in ("Queued", "Decomposed", "Ready", "Running", "Quarantined", "Landed")]},
    *({"id": f"F_{name.upper()}", "name": name} for name in ("Phase", "Run", "Cost", "Gate", "PR")),
]}

# Answers the calls `route_sync_gh` makes and appends each argv to LOG; issue numbers count up from 41.
FAKE_GH = """#!/bin/sh
printf '%s\\n' "$*" >> {log}
case "$1 $2" in
  "auth status") exit 0 ;;
  "issue list") echo '[]' ;;
  "issue create")
    n=$(( $(cat {count} 2>/dev/null || echo 40) + 1 ))
    echo "$n" > {count}
    echo "https://github.com/acme/app/issues/$n" ;;
  "pr list") echo '[]' ;;
  "project view") echo '{{"id": "PVT_1"}}' ;;
  "project field-list") cat {fields} ;;
  "project item-list") echo '{{"items": []}}' ;;
  "project item-add") echo '{{"id": "PVTI_1"}}' ;;
  "api graphql") echo '{{"data": {{"node": {{"parent": null}}}}}}' ;;
  api*) echo "NODE_1" ;;
esac
exit 0
"""


def test_route_sync_adds_each_issue_to_the_configured_project_and_sets_its_state(sandbox, tmp_path):
    config = sandbox.home / ".config" / "agent-tools"
    (config / "profile.yaml").write_text(plan.routing_profile_text(
        team="smoke", workspace=str(sandbox.workspace), harness_dir=str(sandbox.install.root),
        provider_profile=str(config / "provider.yaml"),
        extra={"tracker": "github-projects", "tracker_project": "org-a/7"}), encoding="utf-8")
    fakes = tmp_path / "fakebin"
    fakes.mkdir()
    log, count, fields = tmp_path / "gh.log", tmp_path / "gh.count", tmp_path / "gh.fields"
    fields.write_text(json.dumps(FIELDS), encoding="utf-8")
    (fakes / "gh").write_text(FAKE_GH.format(log=log, count=count, fields=fields), encoding="utf-8")
    (fakes / "gh").chmod(0o755)
    sandbox.write("work/ship/initiative.md", plan.work_item_text({"title": "Ship", "repo": "acme/app", "draft": "true"}, "An initiative."))
    task = {"id": "t1", "title": "First task", "phase": "p1", "repo": "acme/app"}
    sandbox.write("work/ship/p1/t1.md", plan.work_item_text({**task, "state": "ready"}, "Task body."))
    assert sandbox.cox("route", "import").returncode == 0
    with_gh = replace(sandbox, env={**sandbox.env, "PATH": f"{fakes}:{sandbox.env['PATH']}"})

    done = with_gh.cox("route", "sync")
    assert done.returncode == 0, done.stdout + done.stderr

    calls = log.read_text(encoding="utf-8").splitlines()
    created = [c for c in calls if c.startswith("issue create ")]
    assert created, calls
    issue_url = "https://github.com/acme/app/issues/{}"
    added = {c for c in calls if c.startswith("project item-add ")}
    assert added == {f"project item-add 7 --owner org-a --url {issue_url.format(40 + n)} --format json"
                     for n in range(1, len(created) + 1)}, calls
    state_sets = [c for c in calls if c.startswith("api graphql") and re.search(r"field=F_STATE\b", c) and re.search(r"option=O_READY\b", c)]
    assert state_sets, calls
    assert all("project=PVT_1" in c and "item=PVTI_1" in c for c in state_sets), state_sets
    assert not any("option=O_RUNNING" in c for c in calls), calls

    # The item moves to in_flight: the next sync edits its State column to Running.
    sandbox.write("work/ship/p1/t1.md", plan.work_item_text({**task, "state": "in_flight"}, "Task body."))
    assert sandbox.cox("route", "import").returncode == 0
    again = with_gh.cox("route", "sync")
    assert again.returncode == 0, again.stdout + again.stderr
    later = log.read_text(encoding="utf-8").splitlines()[len(calls):]
    assert [c for c in later if c.startswith("api graphql") and re.search(r"field=F_STATE\b", c) and re.search(r"option=O_RUNNING\b", c)], later
