"""The `model_pool` block of a provider profile: which capability classes hold a pool of models.

Pure. The parse takes the loaded profile and returns plain data. Nothing here calls a decider or chooses
a model: a class list still means first entry preferred, and `shadow` is the only mode on offer, so a
code-writing role can only ever run its first entry.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from runner.system_one import ConfigError

MODES = ("off", "shadow")
DEFAULT_TIMEOUT_S = 5.0


@dataclass(frozen=True)
class PoolConfig:
    decider: str
    mode: str
    model: str
    key_env: str | None
    timeout_s: float
    pools: tuple[str, ...]
    criteria: Mapping[str, str]


def _mode(raw: object) -> object:
    """YAML 1.1 loads an unquoted `off` as False and `on` as True, so a bool reads as that word."""
    return ("on" if raw else "off") if isinstance(raw, bool) else raw


def _text_error(block: Mapping[str, Any], key: str) -> str | None:
    value = block.get(key)
    return None if isinstance(value, str) and value else f"{key} must be a non-empty string, got {value!r}"


def _timeout(raw: object) -> float | ConfigError:
    if isinstance(raw, bool) or not isinstance(raw, int | float) or raw <= 0:
        return ConfigError(f"timeout_s must be a positive number, got {raw!r}")
    return float(raw)


def _pool_error(name: str, classes: Mapping[str, Any], criteria: Mapping[str, Any]) -> str | None:
    models = classes.get(name)
    if not isinstance(models, list):
        return f"pools names class {name!r}, which the profile's classes block does not list"
    if len(models) < 2:
        return f"pools class {name!r} lists {len(models)} model(s); a pool needs at least two"
    missing = [str(m) for m in models if not isinstance(criteria.get(str(m)), str) or not criteria[str(m)].strip()]
    if missing:
        return f"criteria has no criterion for pooled model {missing[0]!r} in class {name!r}"
    return None


def parse_model_pool_block(profile: Mapping[str, Any]) -> PoolConfig | ConfigError | None:
    """None when `model_pool` is absent or off, a PoolConfig when valid, a ConfigError with a one-line message otherwise."""
    block = profile.get("model_pool")
    if block is None:
        return None
    if not isinstance(block, Mapping):
        return ConfigError("block must be a mapping")
    mode = _mode(block.get("mode", "off"))
    if mode == "off":
        return None
    if mode not in MODES:
        return ConfigError(f"mode must be off or shadow, got {mode!r}; live selection is not offered")
    text_errors = [e for e in (_text_error(block, "decider"), _text_error(block, "model")) if e]
    if text_errors:
        return ConfigError(text_errors[0])
    key_env = block.get("key_env")
    if key_env is not None and not (isinstance(key_env, str) and key_env):
        return ConfigError(f"key_env must be a non-empty string when set, got {key_env!r}")
    timeout = _timeout(block.get("timeout_s", DEFAULT_TIMEOUT_S))
    if isinstance(timeout, ConfigError):
        return timeout
    pools = block.get("pools")
    if not isinstance(pools, list) or not pools or not all(isinstance(p, str) and p for p in pools):
        return ConfigError(f"pools must be a non-empty list of class names, got {pools!r}")
    criteria = block.get("criteria")
    if not isinstance(criteria, Mapping):
        return ConfigError("criteria must map a model id to a one-line criterion")
    classes = profile.get("classes") or {}
    if not isinstance(classes, Mapping):
        return ConfigError("the profile's classes block must map a capability class to a list of models")
    errors = [e for e in (_pool_error(name, classes, criteria) for name in pools) if e]
    if errors:
        return ConfigError(errors[0])
    return PoolConfig(
        decider=block["decider"],
        mode=str(mode),
        model=block["model"],
        key_env=key_env,
        timeout_s=timeout,
        pools=tuple(pools),
        criteria=MappingProxyType({str(k): str(v) for k, v in criteria.items()}),
    )
