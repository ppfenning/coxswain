"""The review roles on agy, the builder on the default runner: `cox route launch epic` with a provider profile whose
`role_providers` puts review_charter on the shipped `providers/antigravity.yaml` (owner ruling 2026-12-07).

The default runner is the harness's scripted one, and its answers hold no review_charter, so a review that did not
reach agy fails the run. `agy` on PATH is a stand-in for the external Antigravity CLI only: a real executable that
logs its argv and prints agy's recorded result shape, `structured_output` included. Everything coxswain runs is real.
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

# agy's headless result (1.5.25): json mode prints it whole, stream-json ends on one `result` event carrying it.
FAKE_AGY = """#!{python}
import json, sys
from pathlib import Path
here = Path(__file__).resolve().parent
argv = sys.argv[1:]
with open(here / "agy.calls.jsonl", "a", encoding="utf-8") as log:
    log.write(json.dumps(argv) + "\\n")
answer = json.loads((here / "agy.answer.json").read_text(encoding="utf-8"))
result = {{"conversation_id": "conv-1", "status": "SUCCESS", "response": json.dumps(answer), "duration_seconds": 1.5,
          "num_turns": 2, "structured_output": answer,
          "usage": {{"input_tokens": 100, "output_tokens": 20, "thinking_tokens": 5, "cache_read_tokens": 0,
                    "total_tokens": 125}}}}
streamed = argv[argv.index("--output-format") + 1] == "stream-json"
print(json.dumps({{"event": "result", "result": result}}) if streamed else json.dumps(result))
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


def test_a_review_role_routed_to_antigravity_runs_on_agy_and_the_builder_does_not(launchable, repo, tmp_path):
    sandbox = launchable.sandbox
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
    assert argv[argv.index("--mode") + 1] == "plan", argv
    assert argv[argv.index("--model") + 1] == "gemini-4-carbon-high", argv
    assert json.loads(argv[argv.index("--json-schema") + 1])["type"] == "object", argv
    assert _calls(sandbox, RUN) == [("review_charter", "antigravity", "gemini-4-carbon-high")]
    # The call's trace, archived at the run's end where `runs top` and `runs trace` read it, ends on its result line.
    [archived] = (sandbox.workspace / "runs" / "traces").rglob(f"{RUN}.parquet")
    rows = sandbox.python_json(TRACE_ROWS.format(path=str(archived)))
    assert isinstance(rows, list) and rows[-1] == ["result", "success"], rows
    assert sandbox.store_row(INITIATIVE, TASK)["state"] == "approved"
