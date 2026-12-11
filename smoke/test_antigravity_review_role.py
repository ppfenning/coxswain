"""The review roles on agy, the builder on the default runner: `cox route launch epic` with a provider profile whose
`role_providers` puts review_charter on the shipped `providers/antigravity.yaml` (owner ruling 2026-12-07).

The default runner is the harness's scripted one, and its answers hold no review_charter, so a review that did not
reach agy fails the run. `agy` on PATH is a stand-in for the external Antigravity CLI only: a real executable that
logs its argv, refuses any flag or value the owner ruling did not verify, and prints agy's json result shape,
`structured_output` included. Everything coxswain runs is real.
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
MAX_PROMPT_BYTES = 120_000  # antigravity_runner.MAX_PROMPT_BYTES: the most one agy argv string carries

# agy's headless json result (1.5.25). Only the flags the owner ruling of 2026-12-07 verified are accepted, each once
# and in pairs after `-p PROMPT`; any other flag, or a value the ruling did not verify, exits 2 as an unknown CLI would.
FAKE_AGY = """#!{python}
import json, sys
from pathlib import Path
here = Path(__file__).resolve().parent
argv = sys.argv[1:]
with open(here / "agy.calls.jsonl", "a", encoding="utf-8") as log:
    log.write(json.dumps(argv) + "\\n")
fixed = {{"--output-format": "json", "--mode": "plan"}}
free = {{"--json-schema", "--model", "--effort"}}
if len(argv) < 2 or argv[0] != "-p" or len(argv) % 2:
    sys.exit("agy: expected -p PROMPT then flag/value pairs: " + json.dumps(argv))
pairs = list(zip(argv[2::2], argv[3::2]))
flags = [flag for flag, _ in pairs]
for flag, value in pairs:
    if flag not in fixed and flag not in free:
        print("agy: unknown flag " + flag, file=sys.stderr)
        sys.exit(2)
    if flag in fixed and value != fixed[flag]:
        print("agy: unverified value " + flag + " " + value, file=sys.stderr)
        sys.exit(2)
if len(set(flags)) != len(flags) or set(flags) != set(fixed) | free:
    print("agy: expected each verified flag once, got " + json.dumps(flags), file=sys.stderr)
    sys.exit(2)
answer = json.loads((here / "agy.answer.json").read_text(encoding="utf-8"))
result = {{"conversation_id": "conv-1", "status": "SUCCESS", "response": json.dumps(answer), "duration_seconds": 1.5,
          "num_turns": 2, "structured_output": answer,
          "usage": {{"input_tokens": 100, "output_tokens": 20, "thinking_tokens": 5, "cache_read_tokens": 0,
                    "total_tokens": 125}}}}
print(json.dumps(result))
"""

TRACE_ROWS = """import json, pyarrow.parquet as pq
print(json.dumps([[r["type"], r["subtype"]] for r in pq.read_table({path!r}).to_pylist()]))"""


def _calls(sandbox, run_id: str) -> list[tuple]:
    """The run's node_calls as (role, provider, model), in seq order."""
    psycopg = pytest.importorskip("psycopg")
    with psycopg.connect(sandbox.store_url, connect_timeout=10) as conn:
        rows = conn.execute("SELECT role, detail_json, model_alias FROM node_calls WHERE run_id = %s ORDER BY seq",
                            (run_id,)).fetchall()
    return [(role, (detail if isinstance(detail, dict) else json.loads(detail or "{}")).get("provider"), model)
            for role, detail, model in rows]


def _route_review_to_agy(sandbox, tmp_path):
    """Put the fake `agy` first on PATH and route review_charter to the shipped antigravity profile; its directory."""
    fake = tmp_path / "agy-bin"
    fake.mkdir()
    (fake / "agy").write_text(FAKE_AGY.format(python=sandbox.install.python), encoding="utf-8")
    (fake / "agy").chmod(0o755)
    (fake / "agy.answer.json").write_text(json.dumps(REVIEW), encoding="utf-8")
    sandbox.env["PATH"] = f"{fake}:{sandbox.env['PATH']}"
    config = sandbox.home / ".config" / "agent-tools"
    shutil.copy2(ROOT / "src" / "cartridges" / "providers" / "antigravity.yaml", config / "antigravity.yaml")
    provider = config / "provider.yaml"
    provider.write_text(provider.read_text(encoding="utf-8") + "role_providers:\n  review_charter: antigravity.yaml\n",
                        encoding="utf-8")
    return fake


def test_an_oversized_review_prompt_runs_on_the_default_runner_and_never_reaches_agy(launchable, repo, tmp_path):
    sandbox = launchable.sandbox
    fake = _route_review_to_agy(sandbox, tmp_path)
    prompts = tmp_path / "prompts.jsonl"
    answers = plan.scripted_epic_responses(plan.new_file_patch(NOTE, "ok"), [NOTE])
    answers["@prompts"] = str(prompts)
    launchable.scripted(answers)
    # The ticket body alone is over agy's argv limit, so the review prompt that carries it cannot go to agy.
    body = f"Add {NOTE} holding ok.\n\n" + "Background detail the reviewer is shown.\n" * (MAX_PROMPT_BYTES // 30)
    sandbox.file_initiative(INITIATIVE, TASK, "Ship the note.", "Add the note", body)

    _, log = sandbox.launch_epic(INITIATIVE, RUN)
    assert SUMMARY in log, log[-3000:]
    # The scripted default answered the review, and agy was never run, so the oversized call did not fail or hang.
    seen = [json.loads(line) for line in prompts.read_text(encoding="utf-8").splitlines()]
    reviews = [row for row in seen if row["role"] == "review_charter"]
    assert len(reviews) == 1 and len(reviews[0]["prompt"].encode("utf-8")) > MAX_PROMPT_BYTES, seen
    assert not (fake / "agy.calls.jsonl").exists()
    assert sandbox.store_row(INITIATIVE, TASK)["state"] == "approved"


def test_a_review_role_routed_to_antigravity_runs_on_agy_and_the_builder_does_not(launchable, repo, tmp_path):
    sandbox = launchable.sandbox
    fake = _route_review_to_agy(sandbox, tmp_path)
    answers = plan.scripted_epic_responses(plan.new_file_patch(NOTE, "ok"), [NOTE])
    del answers["review_charter"]
    launchable.scripted(answers)
    sandbox.file_initiative(INITIATIVE, TASK, "Ship the note.", "Add the note", f"Add {NOTE} holding ok.")

    _, log = sandbox.launch_epic(INITIATIVE, RUN)
    assert SUMMARY in log, log[-3000:]
    assert sandbox.git(repo.path, "show", f"epic/{INITIATIVE}/p1:{NOTE}") == "ok"  # the scripted builder built it

    # One agy call, the review: read-only, on the profile's standard model; the build never reached agy.
    argvs = [json.loads(line) for line in (fake / "agy.calls.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(argvs) == 1, argvs
    argv = argvs[0]
    assert argv[0] == "-p" and argv[2::2] == ["--output-format", "--json-schema", "--model", "--effort", "--mode"], argv
    assert argv[argv.index("--output-format") + 1] == "json", argv
    assert argv[argv.index("--mode") + 1] == "plan", argv
    assert argv[argv.index("--model") + 1] == "gemini-4-carbon-high", argv
    assert json.loads(argv[argv.index("--json-schema") + 1])["type"] == "object", argv
    assert _calls(sandbox, RUN) == [("review_charter", "antigravity", "gemini-4-carbon-high")]
    # The call's trace, archived at the run's end where `runs top` and `runs trace` read it, ends on its result line.
    [archived] = (sandbox.workspace / "runs" / "traces").rglob(f"{RUN}.parquet")
    rows = sandbox.python_json(TRACE_ROWS.format(path=str(archived)))
    assert isinstance(rows, list) and rows[-1] == ["result", "success"], rows
    assert sandbox.store_row(INITIATIVE, TASK)["state"] == "approved"
