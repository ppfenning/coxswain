"""The role and host provider resolver, with literal inputs."""

from __future__ import annotations

from harness.role_runner import RoleRunner, host_role_maps, routed_providers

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
