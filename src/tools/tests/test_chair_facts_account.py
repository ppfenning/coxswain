import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from test_run_store import chair_actions_table

from agent_tools import cli_chair, lane_hosts, pacing
from agent_tools.chair_facts import dispatch_facts, gather_facts
from agent_tools.chair_facts_read import account_entries, fleet_hard_stop
from agent_tools.chair_plan_fill import host_free_slots
from tests.test_chair_facts import NOW, _deps

STOP = pacing.AccountStop("weekly_percent", 93.0)


def _verdict(key: str, used: float, stopped: bool) -> pacing.AccountVerdict:
    figure = pacing.AccountFigure(key, "weekly_percent", used, NOW)
    return pacing.AccountVerdict(stopped, figure, STOP, f"{key}: {used}")


A_STOPPED = _verdict("claude:a", 95.0, True)
B_ROOM = _verdict("claude:b", 40.0, False)


def _facts(accounts: list[dict] | None, host_accounts: dict[str, str | None]) -> dict:
    hosts = [
        {"name": name, "live_runs": 1, "capacity": 3, **({"account": host_accounts[name]} if host_accounts.get(name) else {})}
        for name in ("host-a", "host-b")
    ]
    facts: dict = {"dispatch": {"max_in_flight": 3, "live_runs": 0, "hosts": hosts}}
    if accounts is not None:
        facts["limits"] = {"accounts": accounts}
    return facts


def _free(slots: list) -> dict[str, int]:
    return {name: free for name, _weight, _caps, free, _live in slots}


def test_account_entries_are_sorted_and_carry_unit_figure_stop_and_stopped():
    entries = account_entries({"claude:b": B_ROOM, "claude:a": A_STOPPED})
    assert entries == [
        {"key": "claude:a", "unit": "weekly_percent", "figure": 95.0, "stop": 93.0, "stopped": True},
        {"key": "claude:b", "unit": "weekly_percent", "figure": 40.0, "stop": 93.0, "stopped": False},
    ]


def test_an_unmeasured_account_has_no_figure_and_is_not_stopped():
    unmeasured = pacing.AccountVerdict(False, None, STOP, "claude:c: unmeasured")
    assert account_entries({"claude:c": unmeasured}) == [
        {"key": "claude:c", "unit": "weekly_percent", "figure": None, "stop": 93.0, "stopped": False}
    ]


def test_dispatch_facts_carry_each_hosts_account_and_none_without_a_mapping():
    docket = {"max_in_flight": 3, "busy_lanes": 0}
    carried = dispatch_facts(docket, ["host-a", "host-b"], {}, accounts={"host-a": "claude:a", "host-b": None})
    assert [h.get("account", "absent") for h in carried["hosts"]] == ["claude:a", "absent"]
    plain = dispatch_facts(docket, ["host-a", "host-b"], {})
    assert all("account" not in h for h in plain["hosts"])


def test_a_stopped_account_gives_its_host_no_free_lanes_and_the_other_host_its_full_lanes():
    entries = account_entries({"claude:a": A_STOPPED, "claude:b": B_ROOM})
    slots = host_free_slots(_facts(entries, {"host-a": "claude:a", "host-b": "claude:b"}))
    assert _free(slots) == {"host-a": 0, "host-b": 2}


def test_a_host_with_no_account_or_no_accounts_list_plans_as_before():
    entries = account_entries({"claude:a": A_STOPPED})
    assert _free(host_free_slots(_facts(entries, {"host-a": None, "host-b": None}))) == {"host-a": 2, "host-b": 2}
    assert _free(host_free_slots(_facts(None, {"host-a": "claude:a", "host-b": "claude:b"}))) == {"host-a": 2, "host-b": 2}
    assert _free(host_free_slots(_facts(None, {}))) == {"host-a": 2, "host-b": 2}


def test_fleet_hard_stop_needs_every_account_stopped_once_there_are_two():
    both = account_entries({"claude:a": A_STOPPED, "claude:b": _verdict("claude:b", 99.0, True)})
    one = account_entries({"claude:a": A_STOPPED, "claude:b": B_ROOM})
    assert fleet_hard_stop(both, False, False) is True
    assert fleet_hard_stop(one, True, False) is False
    assert fleet_hard_stop(one, False, True) is True


def test_one_account_or_none_keeps_the_weekly_meaning():
    single = account_entries({"claude:a": A_STOPPED})
    assert fleet_hard_stop(single, False, False) is False
    assert fleet_hard_stop(single, True, False) is True
    assert fleet_hard_stop([], True, False) is True
    assert fleet_hard_stop([], False, False) is False


def _gathered(standings: dict[str, pacing.AccountVerdict]) -> dict:
    return gather_facts(replace(_deps(), account_standing=lambda now: standings), NOW)["limits"]


def test_limits_hard_stop_is_false_while_any_account_has_room_and_true_when_all_are_stopped():
    room = _gathered({"claude:a": A_STOPPED, "claude:b": B_ROOM})
    assert room["hard_stop"] is False
    assert [a["key"] for a in room["accounts"]] == ["claude:a", "claude:b"]
    assert _gathered({"claude:a": A_STOPPED, "claude:b": _verdict("claude:b", 99.0, True)})["hard_stop"] is True


def test_a_fleet_with_one_account_plans_exactly_as_before():
    before = gather_facts(_deps(), NOW)
    after = gather_facts(replace(_deps(), account_standing=lambda now: {"claude:a": B_ROOM}), NOW)
    assert "accounts" not in before["limits"]
    assert {k: v for k, v in after["limits"].items() if k != "accounts"} == before["limits"]
    assert {k: v for k, v in after.items() if k != "limits"} == {k: v for k, v in before.items() if k != "limits"}


def test_host_accounts_name_each_dispatch_host_and_the_local_machine_uses_the_profiles_account():
    profile = [lane_hosts.LaneHost("host-a", "ssh-a", "/w", "claude:a")]
    by_host = cli_chair._host_accounts(["host-a", "host-c"], profile, "host-b", "claude:b")
    assert by_host == {"host-a": "claude:a", "host-c": None}
    assert cli_chair._accounts_in_use(by_host, "claude:b") == ("claude:a", "claude:b")
    assert cli_chair._host_accounts(["host-a"], lane_hosts.LaneHostError("bad"), "host-b", None) == {"host-a": None}


def _meter_doc(account: str, weekly_pct: float) -> dict:
    observed = datetime.now(UTC) - timedelta(minutes=1)
    weekly = {"used_percentage": weekly_pct, "resets_at": int((observed + timedelta(days=3)).timestamp())}
    return {"account": account, "five_hour": None, "seven_day": weekly, "observed_at": observed.isoformat()}


def test_account_standings_read_the_newest_meter_row_per_account_from_the_store(tmp_path: Path):
    doc = _meter_doc("claude:a", 95.0)
    chair_actions_table(tmp_path, {"kind": "meter", "ts": doc["observed_at"], "action_json": json.dumps(doc)})
    policy = pacing.Policy((), ("deep",), ("high",), 0.0)
    standings = cli_chair._account_standings(tmp_path, ("claude:a", "claude:b"), policy, datetime.now(UTC))
    assert standings["claude:a"].stopped
    assert not standings["claude:b"].stopped
    assert standings["claude:b"].figure is None
