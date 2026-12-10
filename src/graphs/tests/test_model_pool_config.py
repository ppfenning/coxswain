"""The `model_pool` profile block parses to a PoolConfig or a one-line refusal, and a bad block refuses the build."""

import json
import textwrap

import pytest

from harness.runners import build_runner
from runner import ScriptedRunner
from runner.model_pool import PoolConfig, parse_model_pool_block
from runner.system_one import ConfigError

CLASSES = {"code": ["model-a-1", "model-b-1"], "plan": ["model-c-1"]}
CRITERIA = {"model-a-1": "fast on small edits", "model-b-1": "better on large refactors"}


def _block(**over):
    return {"decider": "jev", "mode": "shadow", "model": "label-1", "pools": ["code"], "criteria": CRITERIA} | over


def _profile(block=None, classes=CLASSES):
    return {"classes": classes} | ({} if block is None else {"model_pool": block})


def _error(profile) -> str:
    result = parse_model_pool_block(profile)
    assert isinstance(result, ConfigError)
    return result.error


def test_a_valid_two_model_pool_parses_to_a_config():
    config = parse_model_pool_block(_profile(_block(key_env="JEV_KEY", timeout_s=2)))
    assert isinstance(config, PoolConfig)
    assert (config.decider, config.mode, config.model, config.key_env) == ("jev", "shadow", "label-1", "JEV_KEY")
    assert (config.pools, config.timeout_s) == (("code",), 2.0)
    assert dict(config.criteria) == CRITERIA


def test_timeout_defaults_to_five_seconds_and_key_env_to_none():
    config = parse_model_pool_block(_profile(_block()))
    assert (config.timeout_s, config.key_env) == (5.0, None)


@pytest.mark.parametrize("block", [None, _block(mode="off"), _block(mode=False), {"decider": "jev"}])
def test_an_absent_block_or_mode_off_is_none(block):
    assert parse_model_pool_block(_profile(block)) is None


def test_a_mode_other_than_off_or_shadow_is_refused():
    assert (
        _error(_profile(_block(mode="live"))) == "mode must be off or shadow, got 'live'; live selection is not offered"
    )
    assert "got 'on'" in _error(_profile(_block(mode=True)))


def test_a_non_positive_or_non_numeric_timeout_is_refused():
    for bad in (0, -1, "5", True):
        assert _error(_profile(_block(timeout_s=bad))).startswith("timeout_s must be a positive number")


def test_a_pool_class_the_classes_block_does_not_list_is_refused():
    assert _error(_profile(_block(pools=["deep"]))) == (
        "pools names class 'deep', which the profile's classes block does not list"
    )


def test_a_pool_class_with_fewer_than_two_models_is_refused():
    assert _error(_profile(_block(pools=["plan"]))) == "pools class 'plan' lists 1 model(s); a pool needs at least two"


def test_a_pooled_model_with_no_criterion_is_refused():
    criteria = {"model-a-1": "fast on small edits"}
    assert _error(_profile(_block(criteria=criteria))) == (
        "criteria has no criterion for pooled model 'model-b-1' in class 'code'"
    )


def test_a_malformed_block_is_refused_with_its_own_message():
    assert _error(_profile(["shadow"])) == "block must be a mapping"
    assert _error(_profile(_block(decider=""))).startswith("decider must be a non-empty string")
    assert _error(_profile(_block(model=None))).startswith("model must be a non-empty string")
    assert _error(_profile(_block(pools=[]))).startswith("pools must be a non-empty list")
    assert _error(_profile(_block(criteria=["x"]))) == "criteria must map a model id to a one-line criterion"


def _write(tmp_path, block: str) -> str:
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps({}), encoding="utf-8")
    body = f"tiers: {{}}\nrunner: scripted\nscripted: {answers}\nclasses:\n  code: [model-a-1, model-b-1]\n"
    path = tmp_path / "provider.yaml"
    path.write_text(body + textwrap.dedent(block), encoding="utf-8")
    return str(path)


def test_build_runner_refuses_a_malformed_block_and_builds_without_one(tmp_path):
    bad = _write(
        tmp_path, "model_pool:\n  decider: jev\n  mode: shadow\n  model: label-1\n  pools: [code]\n  criteria: {}\n"
    )
    with pytest.raises(ValueError, match=r"^model_pool: criteria has no criterion"):
        build_runner(scripted=None, provider_profile=bad)
    none = _write(tmp_path, "")
    assert isinstance(build_runner(scripted=None, provider_profile=none), ScriptedRunner)
    off = _write(tmp_path, "model_pool:\n  mode: off\n")
    assert isinstance(build_runner(scripted=None, provider_profile=off), ScriptedRunner)
