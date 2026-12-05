"""The repo's own overlay leaves the full suite to CI: task checks run narrowed, the phase level runs the smoke once,
the overlay adds no level list (the levels are `.agent-checks` sections), and its ticket gate mirrors CI's `checks` job
and `unit` suites so the unwired check sees the final diff before a PR opens."""

import re
import tomllib
from pathlib import Path

import yaml

from core.cartridge import overlay_errors

ROOT = Path(__file__).resolve().parents[3]
COMPONENTS = ["cartridges", "graphs", "tools"]
CLEAN_LINE = "python .github/check_clean.py . --require-names"
# The smoke suite (docs/smoke.md): real cox against real git and Postgres, run whole from the root.
SMOKE_LINE = "pytest -q -rfEs smoke"
# H10 item 5: a public symbol the patch adds under src/ with no reference outside tests fails the lane.
UNWIRED_LINE = "python .github/check_unwired.py"
# H2: pyright, strict on the typed core and basic elsewhere, configured in pyproject.toml's [tool.pyright].
TYPES_LINE = "python .github/check_types.py"


def overlay() -> dict:
    return yaml.safe_load((ROOT / ".agent" / "cartridge.yaml").read_text())


def test_overlay_is_accepted_and_ci_lands():
    loaded = overlay()
    assert overlay_errors(loaded) == []
    assert loaded["landing_areas"]["land_checks"] == "ci"


def test_the_overlay_adds_no_level_checks():
    # Pat, 2026-11-10: test only what a task touches, and leave the full suite to CI on the PR. The levels are
    # `.agent-checks` sections; only the ticket gate is the overlay's, and it mirrors CI (below).
    assert "level_checks" not in overlay()["landing_areas"]


def _sections() -> dict[str, list[str]]:
    """`.agent-checks`' command lines under each `# level:` marker; the lines before the first are `task`."""
    level, out = "task", {"task": [], "phase": [], "initiative": []}
    for line in (ROOT / ".agent-checks").read_text().splitlines():
        if line.startswith("# level: "):
            level = line.removeprefix("# level: ").strip()
        elif line.strip() and not line.startswith("#"):
            out[level].append(line)
    return out


def test_agent_checks_keeps_task_checks_cheap():
    # E1: a task runs only the component tests it touched (`# touched only`) and lint, beside the static checks; the
    # suites whole are the initiative level's.
    pytest_lines = [f"cd src/{name} && pytest -q -n auto  # touched only" for name in ("tools", "graphs", "cartridges")]
    ruff = "python -m ruff check .  # fix: python -m ruff check --fix .  # new model only"
    assert _sections()["task"] == [*pytest_lines, ruff, CLEAN_LINE, UNWIRED_LINE, TYPES_LINE]


def test_the_phase_level_is_the_smoke_without_the_forge_and_the_initiative_level_is_the_whole_suite():
    # L2: the smoke runs once per phase, never in a task's own checks; the full suite is the initiative's, which
    # `land_checks: ci` leaves to CI on the pull request.
    sections = _sections()
    # E1 (2026-11-21): serially the non-forge smoke outran the runner's 600 s default, so it runs under a
    # timeout of its own, and every initiative line carries one too.
    assert sections["phase"] == [f'{SMOKE_LINE} -m "not forge"  # timeout: 2400']
    pytest_lines = [f"cd src/{name} && pytest -q -n auto  # timeout: 1800" for name in ("tools", "graphs", "cartridges")]
    # D2: and the umbrella's own tests/, which the new model's suite runs before the pull request; the old model's
    # flat list leaves the marked line out (`test_old_model_checks`). Its smoke line's command is main's, unchanged.
    assert sections["initiative"] == [*pytest_lines, f"{SMOKE_LINE}  # timeout: 3600",
                                      "pytest -q -n auto  # timeout: 1800  # new model only"]


def ci_workflow() -> dict:
    return yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())


def gated_jobs(ci: dict) -> dict:
    """The jobs the required `test` check passes only on: the ones it needs."""
    needs = ci["jobs"]["test"]["needs"]
    return {name: ci["jobs"][name] for name in ([needs] if isinstance(needs, str) else needs)}


def test_the_required_check_passes_only_when_every_job_it_needs_succeeded():
    """`test` is the ruleset's one required check. It runs even after a failure (a skipped required check would count
    as passing) and checks each needed job's result."""
    ci = ci_workflow()
    gate = ci["jobs"]["test"]
    assert gate["if"] == "always()"
    script = "\n".join(str(step.get("run", "")) for step in gate["steps"])
    for name in gated_jobs(ci):
        assert f'test "${{{{ needs.{name}.result }}}}" = success' in script


def test_ci_runs_the_unwired_check_against_full_history():
    """A gated job runs the same line as the lane, and fetches the history its merge base needs."""
    job = next(j for j in gated_jobs(ci_workflow()).values() if any(UNWIRED_LINE in str(s.get("run", "")) for s in j["steps"]))
    checkout = next(step for step in job["steps"] if str(step.get("uses", "")).startswith("actions/checkout"))
    assert checkout["with"]["fetch-depth"] == 0


def test_ci_runs_the_unwired_main_scan_in_the_required_job():
    """H10: the whole tree, not only the diff, so a change that deletes a symbol's last caller fails as well."""
    steps = [s for j in gated_jobs(ci_workflow()).values() for s in j["steps"]]
    assert any(step.get("run") == f"uv run {UNWIRED_LINE} --all" for step in steps)


def test_ci_runs_the_type_check_in_the_required_job():
    """A gated job runs pyright over the project's own config, as the lane's line does, with the extras synced."""
    steps = [s for j in gated_jobs(ci_workflow()).values() for s in j["steps"]]
    step = next(s for s in steps if s.get("run") == f"uv run --all-extras {TYPES_LINE}")
    assert step["env"]["COX_TYPES_REQUIRED"] == "1"  # in CI a missing pyright or extra fails, never skips


def test_ci_gates_every_suite_and_both_smoke_parts():
    """Each component's suite and both halves of the smoke suite sit behind the required check."""
    jobs = gated_jobs(ci_workflow())
    suites = {row["dir"] for row in jobs["unit"]["strategy"]["matrix"]["include"]}
    assert suites == {".", "src/tools", "src/graphs", "src/cartridges"}
    runs = [str(s.get("run", "")) for j in jobs.values() for s in j["steps"]]
    assert 'uv run pytest -q -rs -m "not forge" smoke' in runs
    assert "uv run pytest -q -rs -m forge smoke" in runs


# The ticket gate mirrors CI: every run step of the jobs the required `test` check needs becomes a ticket_checks cmd.
# The three steps that need the job's Postgres service, the runner temp directory or a docker forge are exempt, and
# smoke still runs per task from .agent-checks. A `uv sync` step is setup for the job, not a check, and is skipped by
# its own rule, not by an exemption.
CI_EXEMPT_STEPS = frozenset({"bare install (no extras)", "smoke", "smoke (forge)"})
BASE_REF_ARG = re.compile(r"\"?origin/\$\{\{ github\.base_ref \|\| 'main' \}\}\"?")


def normalised_ci_cmd(run: str, working_directory: str | None, env: dict[str, str]) -> str:
    """A CI run step as a root-relative command: base_ref expression to origin/main, `--require-names` on the clean
    step, non-secret step env as a prefix, then a working-directory as a `cd` prefix."""
    cmd = BASE_REF_ARG.sub("origin/main", run.strip())
    if "check_clean.py" in cmd and "--require-names" not in cmd:
        cmd = f"{cmd} --require-names"
    prefix = " ".join(f"{key}={value}" for key, value in env.items() if "${{" not in str(value))
    cmd = f"{prefix} {cmd}" if prefix else cmd
    directory = (working_directory or ".").strip()
    return cmd if directory == "." else f"cd {directory} && {cmd}"


def missing_ci_steps(ci_cmds: list[str], overlay_cmds: list[str]) -> list[str]:
    """The CI commands no ticket_checks cmd matches."""
    return [cmd for cmd in ci_cmds if cmd not in overlay_cmds]


def ci_ticket_cmds(ci: dict, exempt: frozenset[str] = CI_EXEMPT_STEPS) -> list[str]:
    """The normalised run steps of the gated jobs in CI's order: a matrix job once per row, exempt names and
    `uv sync` setup left out."""
    cmds: list[str] = []
    for job in gated_jobs(ci).values():
        rows = job.get("strategy", {}).get("matrix", {}).get("include") or [{}]
        for row in rows:
            for step in job["steps"]:
                run = step.get("run")
                if run is None or step.get("name") in exempt or str(run).startswith("uv sync"):
                    continue
                directory = str(step.get("working-directory", "."))
                for key, value in row.items():
                    directory = directory.replace("${{ matrix." + key + " }}", str(value))
                cmds.append(normalised_ci_cmd(str(run), directory, dict(step.get("env") or {})))
    return cmds


def test_normalised_ci_cmd_rewrites_a_step_into_a_root_command():
    base = "uv run python .github/check_unwired.py --base \"origin/${{ github.base_ref || 'main' }}\""
    assert normalised_ci_cmd(base, None, {}) == "uv run python .github/check_unwired.py --base origin/main"
    assert normalised_ci_cmd("uv run pytest -q", "src/tools", {}) == "cd src/tools && uv run pytest -q"
    assert normalised_ci_cmd("uv run pytest -q", ".", {}) == "uv run pytest -q"
    assert normalised_ci_cmd("uv run types", None, {"COX_TYPES_REQUIRED": "1"}) == "COX_TYPES_REQUIRED=1 uv run types"
    assert normalised_ci_cmd("uv run pytest -q", "src/graphs", {"COX_EXTRAS_GUARD": "unit"}) == (
        "cd src/graphs && COX_EXTRAS_GUARD=unit uv run pytest -q")
    secret = {"COXSWAIN_CLEAN_DENY": "${{ secrets.COXSWAIN_CLEAN_DENY }}"}
    assert normalised_ci_cmd("python .github/check_clean.py .", None, secret) == CLEAN_LINE


def test_missing_ci_steps_names_a_ci_step_the_list_lacks():
    assert missing_ci_steps(["a", "b"], ["a"]) == ["b"]
    assert missing_ci_steps(["a", "b"], ["b", "a", "c"]) == []
    assert missing_ci_steps([], []) == []


def test_ci_ticket_cmds_expands_a_matrix_and_skips_exempt_steps_and_setup():
    ci = {"jobs": {"test": {"needs": ["unit"]}, "unit": {
        "strategy": {"matrix": {"include": [{"dir": "."}, {"dir": "src/x"}]}},
        "steps": [{"uses": "actions/checkout@v4"}, {"run": "uv sync --group dev"},
                  {"name": "smoke", "run": "uv run pytest smoke"},
                  {"run": "uv run pytest -q", "working-directory": "${{ matrix.dir }}"}]}}}
    assert ci_ticket_cmds(ci) == ["uv run pytest -q", "cd src/x && uv run pytest -q"]
    assert ci_ticket_cmds(ci, frozenset()) == [
        "uv run pytest smoke", "uv run pytest -q", "uv run pytest smoke", "cd src/x && uv run pytest -q"]


def test_the_ticket_gate_runs_every_ci_check_step():
    """A run step of the gated jobs, other than the three exemptions, with no ticket_checks cmd fails here."""
    ci = ci_workflow()
    steps = {step.get("name") for job in gated_jobs(ci).values() for step in job["steps"]}
    assert steps >= CI_EXEMPT_STEPS  # a renamed step cannot slip out of the exemptions unseen
    listed = overlay()["landing_areas"]["ticket_checks"]
    names = [entry["name"] for entry in listed]
    assert len(names) == len(set(names))
    wanted = ci_ticket_cmds(ci)
    assert wanted != []
    assert missing_ci_steps(wanted, [entry["cmd"] for entry in listed]) == []


def test_the_ticket_gate_diffs_against_origin_main_and_scans_main():
    cmds = [entry["cmd"] for entry in overlay()["landing_areas"]["ticket_checks"]]
    assert f"uv run {UNWIRED_LINE} --base origin/main" in cmds
    assert f"uv run {UNWIRED_LINE} --all" in cmds


def test_the_typed_core_is_strict():
    """H2's strict set: the core, the epic driver, the store modules and every chair and lander module, none excluded."""
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["pyright"]
    assert config["typeCheckingMode"] == "basic"
    strict = {
        "src/cartridges/core",
        "src/graphs/harness/epic*.py",
        "src/graphs/harness/store*.py",
        "src/tools/agent_tools/chair*.py",
        "src/tools/agent_tools/lander*.py",
    }
    assert strict <= set(config["strict"])
    excluded = set(config.get("exclude", []))
    typed = ("src/cartridges/core", "src/graphs/harness/epic", "src/graphs/harness/store", "src/tools/agent_tools/chair",
             "src/tools/agent_tools/lander")  # fmt: skip
    assert not any(path.startswith(typed) for path in excluded)
    # the executor's dispatch is checked exhaustive over ActionKind only while its module is checked
    assert not excluded & {"src/tools/agent_tools/chair_types.py", "src/tools/agent_tools/chair_exec.py"}


# H2's ratchet: the modules not yet at pyright's basic level when the check went in. The exclude list may only lose
# entries; a module leaves it in the change that makes it pass, and this baseline loses the line with it.
EXCLUDE_BASELINE = frozenset({
    "src/graphs/graphs/delivery/decompose_order.py",
    "src/graphs/graphs/delivery/initiative_decompose.py",
    "src/graphs/graphs/delivery/lifecycle_propose.py",
    "src/graphs/graphs/delivery/phase_validate.py",
    "src/graphs/graphs/delivery/rescue_review.py",
    "src/graphs/graphs/ops/triage_propose.py",
    "src/graphs/graphs/ops/triage_quarantine.py",
    "src/graphs/harness/check_scope.py",
    "src/graphs/harness/checks.py",
    "src/graphs/harness/cli.py",
    "src/graphs/harness/cos.py",
    "src/graphs/harness/escalate.py",
    "src/graphs/harness/landing_ops.py",
    "src/graphs/harness/landing_store.py",
    "src/graphs/harness/surface_heal.py",
    "src/graphs/harness/system_one_eval.py",
    "src/graphs/harness/ticket_claims.py",
    "src/graphs/harness/usage.py",
    "src/graphs/runner/anthropic_runner.py",
    "src/graphs/runner/claude_code_runner.py",
    "src/graphs/runner/decision_log.py",
    "src/graphs/runner/openai_compatible_runner.py",
    "src/graphs/runner/protocol.py",
    "src/graphs/runner/shadow_tier_runner.py",
    "src/graphs/runner/system_one.py",
    "src/tools/agent_tools/analytics_snapshot.py",
    "src/tools/agent_tools/chair.py",
    "src/tools/agent_tools/cleanup.py",
    "src/tools/agent_tools/cli.py",
    "src/tools/agent_tools/console_screen.py",
    "src/tools/agent_tools/courier.py",
    "src/tools/agent_tools/dash_detail_initiative.py",
    "src/tools/agent_tools/dash_detail_release.py",
    "src/tools/agent_tools/dash_detail_run.py",
    "src/tools/agent_tools/dash_detail_spend.py",
    "src/tools/agent_tools/dash_feed.py",
    "src/tools/agent_tools/dash_feed_tasks.py",
    "src/tools/agent_tools/dash_live_turns_session.py",
    "src/tools/agent_tools/draft_state.py",
    "src/tools/agent_tools/editor_model.py",
    "src/tools/agent_tools/forge_auto.py",
    "src/tools/agent_tools/forge_forgejo.py",
    "src/tools/agent_tools/forge_github.py",
    "src/tools/agent_tools/home_layout.py",
    "src/tools/agent_tools/home_model.py",
    "src/tools/agent_tools/lake_sync.py",
    "src/tools/agent_tools/lake_traces.py",
    "src/tools/agent_tools/land.py",
    "src/tools/agent_tools/land_batch_effects.py",
    "src/tools/agent_tools/land_batch_settings.py",
    "src/tools/agent_tools/land_limit.py",
    "src/tools/agent_tools/land_repo_lease.py",
    "src/tools/agent_tools/lane_checkout_sync.py",
    "src/tools/agent_tools/leader_chat.py",
    "src/tools/agent_tools/mcp_http.py",
    "src/tools/agent_tools/mcp_ports.py",
    "src/tools/agent_tools/mcp_protocol.py",
    "src/tools/agent_tools/operator_sessions.py",
    "src/tools/agent_tools/pacing.py",
    "src/tools/agent_tools/partial_land.py",
    "src/tools/agent_tools/queue_export.py",
    "src/tools/agent_tools/readme_commands.py",
    "src/tools/agent_tools/remote_launch.py",
    "src/tools/agent_tools/route.py",
    "src/tools/agent_tools/route_drift.py",
    "src/tools/agent_tools/route_edit.py",
    "src/tools/agent_tools/route_sync.py",
    "src/tools/agent_tools/route_sync_gh.py",
    "src/tools/agent_tools/run_logs.py",
    "src/tools/agent_tools/run_store.py",
    "src/tools/agent_tools/runs_stranded.py",
    "src/tools/agent_tools/runs_top.py",
    "src/tools/agent_tools/schema.py",
    "src/tools/agent_tools/settings_hosts.py",
    "src/tools/agent_tools/settings_housekeeping.py",
    "src/tools/agent_tools/settings_plan.py",
    "src/tools/agent_tools/setup_migrate.py",
    "src/tools/agent_tools/stale_draft.py",
    "src/tools/agent_tools/stats_chair.py",
    "src/tools/agent_tools/stats_derive.py",
    "src/tools/agent_tools/stats_gates.py",
    "src/tools/agent_tools/stats_ingest.py",
    "src/tools/agent_tools/stats_models_cmd.py",
    "src/tools/agent_tools/stats_query.py",
    "src/tools/agent_tools/stats_tiers_cmd.py",
    "src/tools/agent_tools/steward_draft.py",
    "src/tools/agent_tools/store_connect.py",
    "src/tools/agent_tools/store_dialect.py",
})


# H9 (docs/hardening.md): a module split out of an excluded one takes its place on the list, and only that: each part
# named here may be excluded because the code it holds was excluded before the move, never as a net new entry. The old
# module stays on the exclude list only while it still holds code that fails; it stays in the baseline above as the
# record of where its parts' exclusion came from, and a key that is not in the baseline allows nothing.
SPLIT_FROM: dict[str, frozenset[str]] = {
    "src/graphs/harness/cli.py": frozenset({
        "src/graphs/harness/cli_launch.py",
        "src/graphs/harness/cli_run_graph.py",
    }),
    "src/tools/agent_tools/cli.py": frozenset({
        "src/tools/agent_tools/cli_board.py",
        "src/tools/agent_tools/cli_chair.py",
        "src/tools/agent_tools/cli_chair_service.py",
        "src/tools/agent_tools/cli_doctor.py",
        "src/tools/agent_tools/cli_host.py",
        "src/tools/agent_tools/cli_install.py",
        "src/tools/agent_tools/cli_lake.py",
        "src/tools/agent_tools/cli_land.py",
        "src/tools/agent_tools/cli_land_steps.py",
        "src/tools/agent_tools/cli_leader.py",
        "src/tools/agent_tools/cli_migrate.py",
        "src/tools/agent_tools/cli_route.py",
        "src/tools/agent_tools/cli_route_launch.py",
        "src/tools/agent_tools/cli_route_sync.py",
        "src/tools/agent_tools/cli_runs.py",
        "src/tools/agent_tools/cli_runs_fetch.py",
        "src/tools/agent_tools/cli_setup_store.py",
        "src/tools/agent_tools/cli_stats.py",
        "src/tools/agent_tools/cli_usage.py",
        "src/tools/agent_tools/cli_views.py",
    }),
    "src/tools/agent_tools/dash_feed.py": frozenset({
        "src/tools/agent_tools/dash_feed_build.py",
        "src/tools/agent_tools/dash_feed_sections.py",
    }),
    "src/tools/agent_tools/route.py": frozenset({
        "src/tools/agent_tools/route_lint.py",
        "src/tools/agent_tools/route_plan.py",
    }),
}


def allowed_excludes(baseline: frozenset[str], split_from: dict[str, frozenset[str]]) -> frozenset[str]:
    """Pure. The baseline, plus each part of a module that is itself in the baseline; a split of any other module adds
    nothing, so a part cannot enter the list through a module that was never excluded."""
    return baseline.union(*(parts for old, parts in split_from.items() if old in baseline))


def test_allowed_excludes_admits_only_the_parts_of_a_baseline_module():
    split = {"old.py": frozenset({"old_a.py"}), "checked.py": frozenset({"checked_a.py"})}
    assert allowed_excludes(frozenset({"old.py", "other.py"}), split) == {"old.py", "other.py", "old_a.py"}
    assert allowed_excludes(frozenset(), split) == frozenset()


def test_every_split_comes_from_a_baseline_module():
    assert sorted(set(SPLIT_FROM) - EXCLUDE_BASELINE) == []


def test_the_exclude_list_only_shrinks():
    excluded = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["pyright"].get("exclude", [])
    allowed = allowed_excludes(EXCLUDE_BASELINE, SPLIT_FROM)
    assert set(excluded) <= allowed, sorted(set(excluded) - allowed)
    assert [path for path in excluded if not (ROOT / path).is_file()] == []  # a moved or deleted module leaves the list
