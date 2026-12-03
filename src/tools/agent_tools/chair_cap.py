"""The chair's lane cap as a cartridge states it. Pure: cartridge YAML text in, plain data out."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import yaml

from core.jsontypes import is_dict, is_list, is_mapping


def _load(text: str | None) -> dict[str, object]:
    try:
        data: object = yaml.safe_load(text) if text is not None else None
    except yaml.YAMLError:
        return {}
    return data if is_dict(data) else {}


LOCAL_LANES = ("any", "decompose")


def _dispatch_key(text: str | None, key: str) -> object:
    policy = _load(text).get("policy")
    dispatch = policy.get("dispatch") if is_mapping(policy) else None
    return dispatch.get(key) if is_mapping(dispatch) else None


def cap_from_cartridge(text: str | None) -> int | None:
    """`policy.dispatch.max_in_flight` as a positive int; None when absent, malformed, a bool or below one."""
    value = _dispatch_key(text, "max_in_flight")
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def lane_prereqs_from_cartridge(text: str | None) -> bool | None:
    """`policy.dispatch.lane_prereqs`, the lane-host prerequisite gate: a bool (YAML reads `on` and `off` as one);
    None when absent or any other value."""
    value = _dispatch_key(text, "lane_prereqs")
    return value if isinstance(value, bool) else None


def local_lanes_from_cartridge(text: str | None) -> str | None:
    """`policy.dispatch.local_lanes` when it is one of LOCAL_LANES; None when absent or any other value."""
    value = _dispatch_key(text, "local_lanes")
    return value if isinstance(value, str) and value in LOCAL_LANES else None


def cartridge_pacing(text: str | None) -> dict[str, object] | None:
    """The mapping under `policy.pacing`; None when absent, not a mapping, or the text is malformed."""
    policy = _load(text).get("policy")
    pacing = policy.get("pacing") if is_mapping(policy) else None
    return dict(pacing) if is_mapping(pacing) else None


WEEKLY_STOP_KEY = "weekly_hard_stop_fraction"


def cartridge_only_pacing(
    team: Mapping[str, object] | None, parents: Sequence[Mapping[str, object] | None],
) -> dict[str, object]:
    """The cartridge layers alone, no file: the team over its parents, an earlier parent over a later one."""
    cartridges = [m for m in (team, *parents) if m is not None]
    return {key: value for layer in reversed(cartridges) for key, value in layer.items()}


def drift(declared: Mapping[str, object], in_effect: Mapping[str, object]) -> list[str]:
    """The keys `declared` sets that `in_effect` lacks or holds a different value for, the weekly stop first."""
    keys = [key for key, value in declared.items() if key not in in_effect or in_effect[key] != value]
    return sorted(keys, key=lambda key: (key != WEEKLY_STOP_KEY, key))


def merge_pacing(
    team: Mapping[str, object] | None, parents: Sequence[Mapping[str, object] | None], file: Mapping[str, object],
) -> tuple[dict[str, object], str]:
    """One pacing mapping and where the weekly stop came from. Cartridge keys win field by field, the team over its
    parents (earlier parent over later); the file only fills keys no cartridge declares. Source is `cartridge` when any
    cartridge declares `weekly_hard_stop_fraction`, `file` when only the file does, else `default`."""
    declared = cartridge_only_pacing(team, parents)
    merged = {**file, **declared}
    if WEEKLY_STOP_KEY in declared:
        return merged, "cartridge"
    if WEEKLY_STOP_KEY in file:
        return merged, "file"
    return merged, "default"


def extends_of(text: str | None) -> list[str]:
    """The cartridge names its `extends` key lists, in order; a lone string is one name, anything else none."""
    parents = _load(text).get("extends")
    if isinstance(parents, str):
        return [parents]
    return [p for p in parents if isinstance(p, str)] if is_list(parents) else []
