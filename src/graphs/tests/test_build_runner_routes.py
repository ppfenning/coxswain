"""build_runner's `role_providers`: a routed role runs on its own profile's runner, every other on the default's."""

from __future__ import annotations

import json
import socket

import pytest

from harness.runners import build_runner

SCHEMA = {"type": "object"}


def _scripted(tmp_path, name: str, answers: dict, **extra) -> str:
    """A `runner: scripted` profile `<name>.yaml` replaying `answers`, with `extra` keys."""
    canned = tmp_path / f"{name}.json"
    canned.write_text(json.dumps(answers), encoding="utf-8")
    body = "".join(f"{key}: {json.dumps(value)}\n" for key, value in extra.items())
    path = tmp_path / f"{name}.yaml"
    path.write_text(f"runner: scripted\nscripted: {canned}\ntiers: {{}}\n{body}", encoding="utf-8")
    return str(path)


def test_a_routed_review_role_runs_on_its_profile_and_a_builder_on_the_default(tmp_path) -> None:
    _scripted(tmp_path, "reviewers", {"review_phase": {"verdict": "approve"}})
    default = _scripted(tmp_path, "main", {"build": {"patch": ""}, "review_phase": {"verdict": "wrong runner"}},
                        role_providers={"review_phase": "reviewers.yaml"})
    runner = build_runner(scripted=None, provider_profile=default)

    assert dict(runner.run(role="review_phase", schema=SCHEMA, prompt="p")) == {"verdict": "approve"}
    assert dict(runner.run(role="build", schema=SCHEMA, prompt="p")) == {"patch": ""}
    assert [c["role"] for c in runner.calls] == ["build", "review_phase"]


def test_the_five_review_roles_route_and_the_write_roles_keep_the_default(tmp_path) -> None:
    """The initiative review runs the phase review graph, so `review_phase` is its role."""
    review_roles = ["review_phase", "review_adversary", "review_charter", "validate_phase", "validate_chunk"]
    _scripted(tmp_path, "reviewers", {role: {"from": "reviewers"} for role in review_roles})
    default = _scripted(tmp_path, "main", {role: {"from": "default"} for role in ["build", "decompose", "plan"]},
                        role_providers=dict.fromkeys(review_roles, "reviewers.yaml"))
    runner = build_runner(scripted=None, provider_profile=default)

    answers = {role: dict(runner.run(role=role, schema=SCHEMA, prompt="p")) for role in [*review_roles, "build", "decompose", "plan"]}
    assert answers == {**{role: {"from": "reviewers"} for role in review_roles},
                       **{role: {"from": "default"} for role in ["build", "decompose", "plan"]}}


def test_a_role_providers_block_that_names_no_file_refuses(tmp_path) -> None:
    with pytest.raises(ValueError, match="role_providers"):
        build_runner(scripted=None, provider_profile=_scripted(tmp_path, "main", {}, role_providers={"build": ""}))


def test_a_role_routed_to_a_profile_that_cannot_be_loaded_refuses_and_does_not_fall_back(tmp_path) -> None:
    main = _scripted(tmp_path, "main", {"build": {"patch": ""}}, role_providers={"review_phase": "absent.yaml"})
    with pytest.raises(ValueError, match="review_phase"):
        build_runner(scripted=None, provider_profile=main)


def test_this_hosts_override_moves_one_role_and_another_hosts_does_not(tmp_path) -> None:
    host = socket.gethostname()
    _scripted(tmp_path, "reviewers", {"review_phase": {"from": "reviewers"}, "review_charter": {"from": "reviewers"}})
    _scripted(tmp_path, "builders", {"review_charter": {"from": "builders"}})
    main = _scripted(tmp_path, "main", {"review_phase": {"from": "default"}, "review_charter": {"from": "default"}},
                     role_providers={"review_phase": "reviewers.yaml", "review_charter": "reviewers.yaml"},
                     host_providers={host: {"review_charter": "builders.yaml"}, "host-b": {"review_phase": "builders.yaml"}})
    runner = build_runner(scripted=None, provider_profile=main)

    assert dict(runner.run(role="review_charter", schema=SCHEMA, prompt="p")) == {"from": "builders"}
    assert dict(runner.run(role="review_phase", schema=SCHEMA, prompt="p")) == {"from": "reviewers"}
