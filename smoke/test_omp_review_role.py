"""A review role routed to the shipped `providers/omp.yaml` runs on omp, and the builder does not.

`cox route launch epic` with a provider profile whose `role_providers` puts review_charter on omp.yaml. The default
runner is the harness's scripted one and its answers hold no review_charter, so a review that did not reach omp fails
the run. `omp` on PATH is a stand-in for the external oh-my-pi CLI only: a real executable that logs its argv and
prints omp's `--mode json` stream, usage included. Everything coxswain runs is real.
"""

from __future__ import annotations

import json
import shutil

import pytest

from smoke import plan
from smoke.conftest import ROOT

pytest.importorskip("psycopg")

INITIATIVE, TASK, NOTE, RUN = "ship", "t1", plan.SMOKE_NOTE, "ship-1"
SUMMARY = f"epic {RUN}: 1 phase(s) complete, 0 partial, 0 blocked, 0 awaiting land, 0 task(s) quarantined"
REVIEW = {"verdict": "approve", "findings": [], "rationale": "matches the charter"}

FAKE_OMP = """#!{python}
import json, sys
from pathlib import Path
here = Path(__file__).resolve().parent
with open(here / "omp.calls.jsonl", "a", encoding="utf-8") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
valued = {{"--mode", "--model", "--thinking", "--cwd", "--tools", "--profile"}}
bare = {{"--no-tools", "--no-session", "--no-skills", "--no-rules", "--no-context-files", "--no-extensions"}}
argv = sys.argv[1:]
if len(argv) < 2 or argv[0] != "-p":
    sys.exit("omp: expected -p PROMPT first: " + json.dumps(argv))
rest, seen, i = argv[2:], [], 0
while i < len(rest):
    flag = rest[i]
    if flag not in valued and flag not in bare:
        print("omp: unknown flag " + flag, file=sys.stderr)
        sys.exit(2)
    seen.append(flag)
    i += 2 if flag in valued else 1
if len(set(seen)) != len(seen) or not {{"--mode", "--model", "--tools", "--no-tools"}} <= set(seen):
    print("omp: expected each flag once with the json, model and read-tool flags: " + json.dumps(seen), file=sys.stderr)
    sys.exit(2)
answer = (here / "omp.answer.json").read_text(encoding="utf-8")
usage = {{"input": 100, "output": 20, "cost": {{"total": 0.01}}}}
print(json.dumps({{"type": "session", "id": "s-1"}}))
print(json.dumps({{"type": "message_end", "message": {{"role": "assistant", "usage": usage,
                  "content": [{{"type": "text", "text": answer}}]}}}}))
print(json.dumps({{"type": "agent_end"}}))
"""


def test_a_review_role_routed_to_omp_runs_on_omp_read_only_and_the_builder_does_not(launchable, repo, tmp_path):
    sandbox = launchable.sandbox
    fake = tmp_path / "omp-bin"
    fake.mkdir()
    (fake / "omp").write_text(FAKE_OMP.format(python=sandbox.install.python), encoding="utf-8")
    (fake / "omp").chmod(0o755)
    (fake / "omp.answer.json").write_text(json.dumps(REVIEW), encoding="utf-8")
    sandbox.env["PATH"] = f"{fake}:{sandbox.env['PATH']}"
    config = sandbox.home / ".config" / "agent-tools"
    shutil.copy2(ROOT / "src" / "cartridges" / "providers" / "omp.yaml", config / "omp.yaml")
    provider = config / "provider.yaml"
    provider.write_text(provider.read_text(encoding="utf-8") + "role_providers:\n  review_charter: omp.yaml\n", encoding="utf-8")
    answers = plan.scripted_epic_responses(plan.new_file_patch(NOTE, "ok"), [NOTE])
    del answers["review_charter"]
    launchable.scripted(answers)
    sandbox.file_initiative(INITIATIVE, TASK, "Ship the note.", "Add the note", f"Add {NOTE} holding ok.")

    _, log = sandbox.launch_epic(INITIATIVE, RUN)
    assert SUMMARY in log, log[-3000:]
    assert sandbox.git(repo.path, "show", f"epic/{INITIATIVE}/p1:{NOTE}") == "ok"  # the scripted builder built it

    # One omp call, the review: json stream, read tools only, no profile flag, on the standard model.
    argvs = [json.loads(line) for line in (fake / "omp.calls.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(argvs) == 1, argvs
    argv = argvs[0]
    assert argv[0] == "-p" and argv[argv.index("--mode") + 1] == "json", argv
    assert argv[argv.index("--tools") + 1] == "read,grep,glob" and "--no-tools" in argv, argv
    assert argv[argv.index("--model") + 1] == "claude-sonnet-5-5", argv
    assert "--profile" not in argv, argv
    # The review's answer came from omp's stream and the task landed approved on it. The runner writes no node_calls
    # row: that needs a store, which is a later phase's work.
    assert sandbox.store_row(INITIATIVE, TASK)["state"] == "approved"
