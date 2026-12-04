"""The edge upgrade channel's pure core: the setting, the newest green commit, the move verdict, the rollback guard,
the record `cox versions` shows, and the timer unit text."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_tools import forge_github, route, upgrade_edge, upgrade_plan
from agent_tools.settings_model import setting_for
from agent_tools.settings_plan import Plan, PlanError, plan_set

A, B, C, D = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)


def test_the_channel_is_stable_unless_the_profile_says_edge():
    assert upgrade_edge.DEFAULT_CHANNEL == "stable"
    assert upgrade_edge.channel({}) == "stable"
    assert upgrade_edge.channel({"upgrade_channel": "edge"}) == "edge"


def test_the_profile_keeps_upgrade_channel_lower_case_and_refuses_any_other_value(capsys):
    assert route.parse_profile("upgrade_channel: Edge\n")["upgrade_channel"] == "edge"
    assert route.parse_profile("upgrade_channel: 'stable'\n")["upgrade_channel"] == "stable"
    assert capsys.readouterr().err == ""
    with pytest.raises(route.ProfileError, match="upgrade_channel is one of stable, edge"):
        route.parse_profile("upgrade_channel: nightly\n")


def test_cox_settings_set_writes_the_channel_and_refuses_an_unknown_one():
    setting = setting_for("profile", "upgrade_channel")
    assert setting is not None and setting.source_file == "profile.yaml"
    plan = plan_set("profile", "upgrade_channel", "edge", "team: acme\n")
    assert isinstance(plan, Plan) and plan.new_text == "team: acme\nupgrade_channel: edge\n"
    assert isinstance(plan_set("profile", "upgrade_channel", "nightly", "team: acme\n"), PlanError)


def test_ci_runs_argv_asks_gh_for_the_push_runs_of_one_workflow_on_main():
    assert forge_github.ci_runs_argv("example-org/example-repo", "ci.yml", "main") == [
        "gh", "run", "list", "--repo", "example-org/example-repo", "--workflow", "ci.yml", "--branch", "main",
        "--event", "push", "--json", "headSha,status,conclusion", "--limit", "50",
    ]


def test_green_shas_are_the_completed_successful_runs_only():
    runs = [
        {"headSha": A, "status": "in_progress", "conclusion": ""},
        {"headSha": B, "status": "completed", "conclusion": "failure"},
        {"headSha": C, "status": "completed", "conclusion": "success"},
        {"headSha": D, "status": "completed", "conclusion": "cancelled"},
    ]
    assert forge_github.parse_green_shas(json.dumps(runs)) == (C,)
    assert forge_github.parse_green_shas("not json") == ()
    assert forge_github.parse_green_shas('{"headSha": "x"}') == ()


def test_newest_green_is_the_newest_first_parent_commit_whose_ci_passed_never_the_tip_blindly():
    history = [A, B, C, D]  # newest first, as `git rev-list --first-parent origin/main` prints it
    assert upgrade_edge.newest_green(history, {C, D}) == C
    assert upgrade_edge.newest_green(history, {"e" * 40}) is None
    assert upgrade_edge.newest_green(history, set()) is None


def test_the_verdict_moves_forward_only_and_holds_a_commit_that_was_rolled_back():
    history = [A, B, C, D]
    assert upgrade_edge.decide(B, B, history, None) == upgrade_edge.UNCHANGED
    assert upgrade_edge.decide(C, B, history, None) == upgrade_edge.MOVE
    assert upgrade_edge.decide(A, B, history, None) == upgrade_edge.AHEAD
    assert upgrade_edge.decide("f" * 40, B, history, None) == upgrade_edge.MOVE  # a release commit off main's first parents
    rolled_back = upgrade_edge.record("2026-11-13T00:00:00Z", C, B, upgrade_edge.ROLLED_BACK, "doctor failed")
    assert upgrade_edge.decide(C, B, history, rolled_back) == upgrade_edge.HELD
    assert upgrade_edge.decide(C, A, history, rolled_back) == upgrade_edge.MOVE  # a newer green commit is tried


def test_added_migrations_are_the_store_ddl_modules_only_the_newer_listing_has():
    before = ["src/graphs/harness/store_ddl_0001.py", "src/graphs/harness/store_ddl_0002.py", "src/graphs/harness/cli.py"]
    after = [*before, "src/graphs/harness/store_ddl_0003.py", "src/graphs/harness/store_ddl_0004.py"]
    assert upgrade_edge.added_migrations(before, after) == ("0003", "0004")
    assert upgrade_edge.added_migrations(after, before) == ()


def test_a_rollback_is_refused_only_when_restarted_units_may_have_migrated_the_store():
    assert upgrade_edge.may_roll_back((), restarted=True, additive=(), tolerant=True)
    assert upgrade_edge.may_roll_back(("0003",), restarted=False, additive=(), tolerant=True)
    assert not upgrade_edge.may_roll_back(("0003",), restarted=True, additive=(), tolerant=True)


def test_a_rollback_past_additive_migrations_is_allowed_when_the_previous_commit_carries_the_rule():
    assert upgrade_edge.may_roll_back(("0003", "0004"), restarted=True, additive={"0003", "0004"}, tolerant=True)
    assert not upgrade_edge.may_roll_back(("0003", "0004"), restarted=True, additive={"0003"}, tolerant=True)
    # A previous commit without the rule refuses every newer store, additive or not.
    assert not upgrade_edge.may_roll_back(("0003",), restarted=True, additive={"0003"}, tolerant=False)


def test_the_blocking_migrations_are_the_non_additive_ones_or_all_of_them_without_the_rule():
    assert upgrade_edge.blocking_migrations(("0003", "0004", "0005"), {"0004"}, tolerant=True) == ("0003", "0005")
    assert upgrade_edge.blocking_migrations(("0003", "0004"), {"0003", "0004"}, tolerant=False) == ("0003", "0004")
    assert upgrade_edge.blocking_migrations((), (), tolerant=False) == ()


def test_a_migration_is_additive_only_when_it_sets_additive_to_the_literal_true_at_module_level():
    assert upgrade_edge.declares_additive('VERSION = 20\nDESCRIPTION = "x"\nADDITIVE = True\n')
    assert upgrade_edge.declares_additive("ADDITIVE: bool = True\n")
    assert not upgrade_edge.declares_additive("VERSION = 20\n")
    assert not upgrade_edge.declares_additive("ADDITIVE = 1\n")
    assert not upgrade_edge.declares_additive('ADDITIVE = "True"\n')
    assert not upgrade_edge.declares_additive("def f():\n    ADDITIVE = True\n")
    assert not upgrade_edge.declares_additive("ADDITIVE = (\n")


@pytest.mark.parametrize("source", [
    pytest.param("ADDITIVE: bool = True\nADDITIVE = False\n", id="annotated-then-rebound"),
    pytest.param("ADDITIVE = True\nADDITIVE = False\n", id="rebound"),
    pytest.param("ADDITIVE = False\nADDITIVE = True\n", id="bound-twice"),
    pytest.param("ADDITIVE, X = False, 1\n", id="tuple"),
    pytest.param("ADDITIVE = True\nADDITIVE, X = False, 1\n", id="true-then-tuple"),
    pytest.param("if 1:\n    ADDITIVE = True\n", id="inside-if"),
    pytest.param("ADDITIVE = True\nif 1:\n    ADDITIVE = False\n", id="true-then-if-rebind"),
    pytest.param("ADDITIVE = True\nfor ADDITIVE in (False,):\n    pass\n", id="loop-target"),
    pytest.param("ADDITIVE = True\ndel ADDITIVE\n", id="deleted"),
    pytest.param("ADDITIVE = True\nfrom x import ADDITIVE\n", id="import"),
    pytest.param("ADDITIVE = True\nfrom x import *\n", id="star-import"),
    pytest.param("ADDITIVE = X = True\n", id="chained"),
    pytest.param("ADDITIVE = True\ndef f():\n    global ADDITIVE\n    ADDITIVE = False\n", id="global"),
])
def test_any_other_binding_of_additive_means_the_module_is_not_additive(source):
    assert not upgrade_edge.declares_additive(source)


def test_the_rule_is_carried_by_a_store_migrate_source_that_defines_accepts():
    assert upgrade_edge.tolerates_additive("def accepts(current, expected, newer):\n    return True\n")
    assert not upgrade_edge.tolerates_additive("def check_version(conn):\n    pass\n")
    assert not upgrade_edge.tolerates_additive("def (\n")


def test_this_trees_store_migrate_carries_the_rule_the_edge_upgrade_looks_for():
    source = (Path(__file__).resolve().parents[2] / "graphs" / "harness" / "store_migrate.py").read_text()
    assert upgrade_edge.tolerates_additive(source)
    assert upgrade_edge.MIGRATE_MODULE == "src/graphs/harness/store_migrate.py"
    assert upgrade_edge.migration_path("0020") == "src/graphs/harness/store_ddl_0020.py"


def test_the_record_line_names_the_outcome_the_previous_and_the_chosen_commit():
    rec = upgrade_edge.record("2026-11-13T00:00:00Z", C, B, upgrade_edge.ROLLED_BACK, "cox setup doctor exited 1")
    assert rec == {"at": "2026-11-13T00:00:00Z", "previous": C, "chosen": B, "outcome": "rolled_back",
                   "detail": "cox setup doctor exited 1"}
    line = upgrade_edge.record_line(rec)
    assert line.startswith("edge upgrade 2026-11-13T00:00:00Z: rolled_back")
    assert C[:12] in line and B[:12] in line and "cox setup doctor exited 1" in line


def test_the_service_runs_the_scheduled_upgrade_against_the_pinned_profile_and_the_timer_repeats():
    service = upgrade_edge.service_text("/opt/bin/cox", "/cfg/profile.yaml", "/opt/bin:/usr/bin", "/cfg/garage.env")
    lines = service.splitlines()
    assert "Type=oneshot" in lines
    assert "ExecStart=/opt/bin/cox upgrade --scheduled --profile /cfg/profile.yaml" in lines
    assert "Environment=PATH=/opt/bin:/usr/bin" in lines and "EnvironmentFile=-/cfg/garage.env" in lines
    assert "EnvironmentFile" not in upgrade_edge.service_text("/opt/bin/cox", "/cfg/p.yaml", "/usr/bin", None)
    timer = upgrade_edge.timer_text(30).splitlines()
    assert "OnUnitActiveSec=30min" in timer and f"Unit={upgrade_edge.SERVICE_NAME}" in timer
    assert "WantedBy=timers.target" in timer


def test_upgrade_to_takes_a_commit_as_given_and_a_version_as_its_release_tag():
    assert upgrade_plan.target_ref(B) == B
    assert upgrade_plan.target_ref("ABCDEF1") == "abcdef1"
    assert upgrade_plan.target_ref("2026.11.8") == "v2026.11.8"
    assert upgrade_plan.target_ref("v0.47.0") == "v0.47.0"


QUEUE_KINDS = ("housekeeping", "watch", "quarantine", "decompose", "launch")
SYSTEMD_LISTING = [
    "coxswain-chair.service", "coxswain-chair@.service", "coxswain-lander.service", "coxswain-phase-worker.service",
    *(f"coxswain-chair@{kind}.service" for kind in QUEUE_KINDS),
    "coxswain-upgrade.service", "coxswain-upgrade.timer",
    "coxswain-chair-watchdog.service", "coxswain-chair-watchdog.timer", "other.service", "default.target.wants",
]
LAUNCHD_LISTING = [
    "coxswain-chair.plist", "coxswain-lander.plist", "coxswain-phase-worker.plist",
    *(f"coxswain-chair-{kind}.plist" for kind in QUEUE_KINDS),
    "coxswain-upgrade.plist", "coxswain-chair-watchdog.plist", "com.example.other.plist",
]


def test_the_edge_units_on_linux_are_every_coxswain_service_but_the_upgrade_the_watchdog_and_the_template():
    assert upgrade_edge.edge_unit_names("linux", SYSTEMD_LISTING) == [
        "coxswain-chair.service", "coxswain-chair@decompose.service", "coxswain-chair@housekeeping.service",
        "coxswain-chair@launch.service", "coxswain-chair@quarantine.service", "coxswain-chair@watch.service",
        "coxswain-lander.service", "coxswain-phase-worker.service",
    ]


def test_the_edge_units_on_macos_are_every_coxswain_plist_but_the_upgrade_and_the_watchdog():
    assert upgrade_edge.edge_unit_names("darwin", LAUNCHD_LISTING) == [
        "coxswain-chair-decompose.plist", "coxswain-chair-housekeeping.plist", "coxswain-chair-launch.plist",
        "coxswain-chair-quarantine.plist", "coxswain-chair-watch.plist", "coxswain-chair.plist",
        "coxswain-lander.plist", "coxswain-phase-worker.plist",
    ]
    assert upgrade_edge.edge_unit_names("darwin", SYSTEMD_LISTING) == []
    assert upgrade_edge.edge_unit_names("linux", []) == []


def test_linux_restarts_every_unit_with_one_try_restart_and_macos_kickstarts_each_agent_with_kill():
    assert upgrade_edge.restart_argvs("linux", ["coxswain-chair.service", "coxswain-lander.service"], 501) == [
        ["systemctl", "--user", "try-restart", "coxswain-chair.service", "coxswain-lander.service"]]
    assert upgrade_edge.restart_argvs("darwin", ["coxswain-chair.plist", "coxswain-chair-launch.plist"], 501) == [
        ["launchctl", "kickstart", "-k", "gui/501/coxswain-chair"],
        ["launchctl", "kickstart", "-k", "gui/501/coxswain-chair-launch"]]
    assert upgrade_edge.restart_argvs("linux", [], 501) == upgrade_edge.restart_argvs("darwin", [], 501) == []


def test_the_state_commands_are_is_active_on_linux_and_launchctl_print_for_each_agent_on_macos():
    assert upgrade_edge.state_argvs("linux", ["coxswain-chair.service", "coxswain-lander.service"], 501) == [
        ["systemctl", "--user", "is-active", "coxswain-chair.service", "coxswain-lander.service"]]
    assert upgrade_edge.state_argvs("darwin", ["coxswain-lander.plist"], 501) == [
        ["launchctl", "print", "gui/501/coxswain-lander"]]
    assert upgrade_edge.state_argvs("darwin", [], 501) == []


def test_an_agent_is_active_only_when_launchctl_found_it_and_it_reports_running():
    running = "gui/501/coxswain-lander = {\n\tstate = running\n\tpid = 412\n}\n"
    assert upgrade_edge.launchd_state(0, running) == "active"
    assert upgrade_edge.launchd_state(0, running.replace("running", "waiting")) == "inactive"
    assert upgrade_edge.launchd_state(113, "Could not find service") == "inactive"
