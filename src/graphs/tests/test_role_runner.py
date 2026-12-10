"""The role and host provider resolver, with literal inputs."""

from __future__ import annotations

import pytest

from harness.role_runner import RoleRunner, fallback_note, host_role_maps, routed_providers
from harness.store_migrate import open_store
from harness.store_read import calls as store_calls
from harness.store_write import Store
from runner.antigravity_runner import MAX_PROMPT_BYTES, AntigravityRunner, prompt_fits
from runner.protocol import RunnerError

BASE = {"review_charter": "gemini.yaml", "validate_phase": "gemini.yaml"}
HOSTS = {"host-a": {"review_charter": "claude.yaml", "build": "other.yaml"}}


def test_routed_providers_lists_every_role_a_map_names_for_the_host() -> None:
    assert routed_providers(BASE, HOSTS, "host-a") == {
        "review_charter": "claude.yaml", "validate_phase": "gemini.yaml", "build": "other.yaml"}
    assert routed_providers(BASE, HOSTS, "host-b") == BASE


def test_the_maps_read_from_a_profile_and_an_absent_key_is_an_empty_map() -> None:
    assert host_role_maps({"role_providers": BASE, "host_providers": HOSTS}) == (BASE, HOSTS)
    assert host_role_maps({}) == ({}, {})


def test_a_malformed_block_is_a_message() -> None:
    assert "role_providers" in str(host_role_maps({"role_providers": {"build": ""}}))
    assert "host_providers" in str(host_role_maps({"host_providers": {"host-a": "x"}}))
    assert "host_providers" in str(host_role_maps({"host_providers": {"host-a": {"build": ""}}}))


class _Echo:
    def __init__(self, name: str) -> None:
        self.name, self.calls = name, []

    def run(self, *, role: str, **kwargs: object) -> str:
        self.calls.append({"role": role})
        return self.name


def test_the_role_runner_sends_each_call_to_its_roles_runner() -> None:
    default, gemini = _Echo("default"), _Echo("gemini")
    runner = RoleRunner(default, {"review_charter": gemini})
    assert [runner.run(role="review_charter"), runner.run(role="build")] == ["gemini", "default"]
    assert [c["role"] for c in runner.calls] == ["build", "review_charter"]


def test_the_size_check_admits_the_limit_and_refuses_one_byte_more() -> None:
    assert prompt_fits("x" * 10, 10) is True
    assert prompt_fits("x" * 11, 10) is False
    assert prompt_fits("é" * 5, 10) is True
    assert prompt_fits("é" * 5 + "x", 10) is False
    assert fallback_note("antigravity", "x" * 10, 10) is None
    assert fallback_note("antigravity", "x" * 11, None) is None
    assert fallback_note("antigravity", "x" * 11, 10) == {
        "from": "antigravity", "reason": "prompt_over_limit", "prompt_bytes": 11, "limit_bytes": 10}


AGY_PROFILE = {
    "runner": "antigravity_cli_runner",
    "command": "agy-not-installed-here",
    "tiers": {"cheap": "m-cheap", "standard": "m-standard", "deep": "m-deep"},
    "tools": {"review_charter": ["Read", "Grep", "Glob"]},
}


class _Recorder:
    """A default runner that writes one row per call to its store, the way the real runners do."""

    def __init__(self, store: object) -> None:
        self.store, self.calls = store, []

    def run(self, *, role: str, prompt: str, **kwargs: object) -> str:
        call = {"id": f"c-{len(self.calls)}", "role": role, "provider": "claude-code", "model": "m", "ok": True}
        self.calls.append(call)
        self.store.record_call(call, None, run_id="r1", seq=len(self.calls))
        return "default"


def test_an_oversized_review_prompt_runs_on_the_default_and_its_row_says_it_fell_back(tmp_path) -> None:
    conn = open_store("sqlite:///:memory:", "2026-12-10T00:00:00Z")
    try:
        default = _Recorder(Store(conn))
        runner = RoleRunner(default, {"review_charter": AntigravityRunner(AGY_PROFILE, cwd=tmp_path)})
        assert runner.run(role="review_charter", schema={}, prompt="x" * (MAX_PROMPT_BYTES + 1)) == "default"
        assert runner.run(role="build", schema={}, prompt="small") == "default"
        with pytest.raises(RunnerError, match="agy-not-installed-here"):
            runner.run(role="review_charter", schema={}, prompt="x" * MAX_PROMPT_BYTES)
        fell, plain = store_calls(conn, "r1")
    finally:
        conn.close()
    assert fell["provider"] == "claude-code"
    assert fell["detail_json"]["fallback"] == {
        "from": "antigravity", "reason": "prompt_over_limit",
        "prompt_bytes": MAX_PROMPT_BYTES + 1, "limit_bytes": MAX_PROMPT_BYTES,
    }
    assert "fallback" not in (plain["detail_json"] or {})
