"""Launchd agent restart and probe helpers for edge upgrades: literal inputs, no monkeypatches."""

from __future__ import annotations

from agent_tools import chair_service, lander_cli, upgrade_edge


def test_launchd_agents_list_chair_then_lander_when_present():
    both = [chair_service.CHAIR_PLIST_NAME, lander_cli.LANDER_PLIST_NAME, "other.plist"]
    assert upgrade_edge.launchd_agents(both) == ["coxswain-chair", "coxswain-lander"]
    assert upgrade_edge.launchd_agents([lander_cli.LANDER_PLIST_NAME]) == ["coxswain-lander"]
    assert upgrade_edge.launchd_agents([chair_service.CHAIR_PLIST_NAME]) == ["coxswain-chair"]
    assert upgrade_edge.launchd_agents(["unrelated.plist"]) == []


def test_launchd_argv_builders_target_gui_uid_domain():
    assert upgrade_edge.launchd_print_argv(501, "coxswain-lander") == ["launchctl", "print", "gui/501/coxswain-lander"]
    assert upgrade_edge.launchd_kickstart_argv(501, "coxswain-chair") == [
        "launchctl", "kickstart", "-k", "gui/501/coxswain-chair",
    ]


def test_launchd_unit_state_and_service_manager_selection():
    assert upgrade_edge.launchd_unit_state(0) == "active"
    assert upgrade_edge.launchd_unit_state(113) == "inactive"
    assert upgrade_edge.launchd_unit_state(3) == "inactive"
    assert upgrade_edge.launchd_unit_state(124) == ""
    assert upgrade_edge.launchd_unit_state(127) == ""
    assert upgrade_edge.service_manager("darwin") == "launchd"
    assert upgrade_edge.service_manager("linux") == "systemd"
    assert upgrade_edge.service_manager("freebsd") == "systemd"
    assert upgrade_edge.LANDER_PLIST_NAME == lander_cli.LANDER_PLIST_NAME
    assert upgrade_edge.LANDER_PLIST_LABEL == lander_cli.PLIST_LABEL
