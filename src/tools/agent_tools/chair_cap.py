"""The chair's lane cap as a cartridge states it. Pure: cartridge YAML text in, plain data out."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import TypeGuard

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


def is_number(value: object) -> TypeGuard[int | float]:
    """A finite int or float; a bool, NaN or Infinity is not one."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def valid_weekly_stop(value: object) -> TypeGuard[int | float]:
    """A finite number, not a bool, with 0 < value <= 1: a fraction of the weekly window."""
    return is_number(value) and 0 < value <= 1


def _same(key: str, declared: object, in_effect: object) -> bool:
    if key == WEEKLY_STOP_KEY:
        return valid_weekly_stop(declared) and valid_weekly_stop(in_effect) and float(declared) == float(in_effect)
    return declared == in_effect


def drift(declared: Mapping[str, object], in_effect: Mapping[str, object]) -> list[str]:
    """The keys `declared` sets that `in_effect` lacks or holds a different value for, the weekly stop first. The weekly
    stop compares as a parsed fraction, and a declared one that fails validation always counts."""
    keys = [key for key, value in declared.items() if key not in in_effect or not _same(key, value, in_effect[key])]
    return sorted(keys, key=lambda key: (key != WEEKLY_STOP_KEY, key))


def merge_pacing(
    declared: Mapping[str, object], file: Mapping[str, object],
) -> tuple[dict[str, object], str, list[str]]:
    """The pacing mapping, where the weekly stop in effect came from, and one `<layer> value <v> ignored` entry for each
    layer, cartridge first, whose weekly stop is present but not valid (a null counts as present).
    Cartridge keys win over the file, but a weekly stop that is not valid is dropped from its layer, so it never shadows
    a valid one below it. The source is `cartridge`, else `file`, else `default` when no layer holds a valid stop."""
    key = WEEKLY_STOP_KEY
    layers = (("cartridge", declared), ("file", file))
    ignored = [f"{name} value {layer[key]!r} ignored" for name, layer in layers if key in layer and not valid_weekly_stop(layer[key])]
    valid = [(name, layer[key]) for name, layer in layers if valid_weekly_stop(layer.get(key))]
    source, stop = (valid[0][0], {key: valid[0][1]}) if valid else ("default", {})
    return {**{k: v for k, v in {**file, **declared}.items() if k != key}, **stop}, source, ignored


def pacing_notes(declared: Mapping[str, object], file: Mapping[str, object], enforced: float) -> list[str]:
    """Why the pacing policy in effect is not what the cartridge declares: a declared weekly stop outside (0, 1]
    (`enforced` is the stop the verdict enforces when the file holds no valid one), a file weekly stop outside (0, 1],
    a file value the cartridge overrides, and a weekly stop only the file holds."""
    unread = WEEKLY_STOP_KEY in declared and not valid_weekly_stop(declared[WEEKLY_STOP_KEY])
    bad_file = WEEKLY_STOP_KEY in file and not valid_weekly_stop(file[WEEKLY_STOP_KEY])
    instead = (
        f"the file's {file[WEEKLY_STOP_KEY]!r} and not the default" if valid_weekly_stop(file.get(WEEKLY_STOP_KEY))
        else repr(enforced)
    )
    unread_note = [
        f"{WEEKLY_STOP_KEY} {declared[WEEKLY_STOP_KEY]!r} in the cartridge is not a fraction in (0, 1], "
        f"so the verdict enforces {instead}",
    ] if unread else []
    bad_file_note = [
        f"{WEEKLY_STOP_KEY} {file[WEEKLY_STOP_KEY]!r} in policy.pacing.json is not a fraction in (0, 1], "
        f"so the verdict enforces {enforced!r}",
    ] if bad_file else []
    ignored_notes = [
        f"{k}: cartridge {declared[k]!r} wins over policy.pacing.json {file[k]!r}"
        for k in drift(declared, file) if k in file and not ((unread or bad_file) and k == WEEKLY_STOP_KEY)
    ]
    file_only_note = [
        f"{WEEKLY_STOP_KEY} {file[WEEKLY_STOP_KEY]!r} comes from policy.pacing.json alone, the cartridge does not declare it",
    ] if WEEKLY_STOP_KEY in file and WEEKLY_STOP_KEY not in declared and not bad_file else []
    return [*unread_note, *bad_file_note, *ignored_notes, *file_only_note]


def extends_of(text: str | None) -> list[str]:
    """The cartridge names its `extends` key lists, in order; a lone string is one name, anything else none."""
    parents = _load(text).get("extends")
    if isinstance(parents, str):
        return [parents]
    return [p for p in parents if isinstance(p, str)] if is_list(parents) else []
