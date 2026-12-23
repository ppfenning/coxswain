"""The chair's lane cap as a cartridge states it. Pure: cartridge YAML text in, plain data out."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence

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


def as_number(value: object, *, text: bool = False) -> float | None:
    """A finite int or float as a float; with `text`, a numeric string too. None for a bool, NaN, Infinity or the rest."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif text and isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            return None
    else:
        return None
    return number if math.isfinite(number) else None


def parse_fraction(value: object, *, text: bool = False) -> float | None:
    """A number with 0 < value <= 1, a fraction of a window; None otherwise."""
    number = as_number(value, text=text)
    return number if number is not None and 0 < number <= 1 else None


def parse_cost(value: object, *, text: bool = False) -> float | None:
    """A number of dollars, zero or more; None otherwise."""
    number = as_number(value, text=text)
    return number if number is not None and number >= 0 else None


def parse_numbers(value: object) -> tuple[float, ...] | None:
    """A list of numbers; None for anything else, a bare number or string included."""
    numbers = [as_number(n) for n in value] if is_list(value) else None
    return None if numbers is None or None in numbers else tuple(n for n in numbers if n is not None)


def parse_names(value: object) -> tuple[str, ...] | None:
    """A non-empty list of strings, as a ladder is; None for anything else, a bare string included."""
    if not is_list(value) or not value:
        return None
    names = tuple(n for n in value if isinstance(n, str))
    return names if len(names) == len(value) else None


def _pair(value: object) -> tuple[float, float] | None:
    if not is_list(value) or len(value) != 2:
        return None
    first, second = as_number(value[0]), as_number(value[1])
    return None if first is None or second is None else (first, second)


def parse_lanes(value: object) -> tuple[tuple[float, float], ...] | None:
    """A list of two-number pairs, so `[]` is `()`: no throttling. None for anything else."""
    pairs = [_pair(p) for p in value] if is_list(value) else None
    return None if pairs is None or None in pairs else tuple(p for p in pairs if p is not None)


_PARSERS: dict[str, Callable[[object], object]] = {
    "weekly_hard_stop_fraction": parse_fraction,
    "weekly_target_fraction": parse_fraction,
    "hard_stop_fraction": lambda v: parse_fraction(v, text=True),
    "min_headroom_usd": lambda v: parse_cost(v, text=True),
    "pace_thresholds": parse_numbers,
    "tier_ladder": parse_names,
    "effort_ladder": parse_names,
    "weekly_pace_lanes": parse_lanes,
}


def valid_pacing_value(key: str, value: object) -> bool:
    """False when `key` is a pacing key `Policy` reads and `value` is not one it can use; any other key is valid."""
    return key not in _PARSERS or _PARSERS[key](value) is not None


def valid_weekly_stop(value: object) -> bool:
    """A finite number, not a bool, with 0 < value <= 1: a fraction of the weekly window."""
    return parse_fraction(value) is not None


def _same(key: str, declared: object, in_effect: object) -> bool:
    if key == WEEKLY_STOP_KEY:
        return valid_weekly_stop(declared) and valid_weekly_stop(in_effect) and as_number(declared) == as_number(in_effect)
    return declared == in_effect


def drift(declared: Mapping[str, object], in_effect: Mapping[str, object]) -> list[str]:
    """The keys `declared` sets that `in_effect` lacks or holds a different value for, the weekly stop first. The weekly
    stop compares as a parsed fraction, and a declared one that fails validation always counts."""
    keys = [key for key, value in declared.items() if key not in in_effect or not _same(key, value, in_effect[key])]
    return sorted(keys, key=lambda key: (key != WEEKLY_STOP_KEY, key))


def merge_pacing(
    declared: Mapping[str, object], file: Mapping[str, object],
) -> tuple[dict[str, object], str, list[str]]:
    """The pacing mapping, where the weekly stop in effect came from, and one entry for each value, cartridge layer
    first, that `valid_pacing_value` refuses (a null counts): `<layer> value <v> ignored` for the weekly stop,
    `<key>: <layer> value <v> ignored` for another key.
    Cartridge keys win over the file, but a value that is not valid is dropped from its layer, so it never shadows
    a valid one below it. The source is `cartridge`, else `file`, else `default` when no layer holds a valid stop."""
    layers = (("cartridge", declared), ("file", file))
    ignored = [
        f"{name} value {v!r} ignored" if k == WEEKLY_STOP_KEY else f"{k}: {name} value {v!r} ignored"
        for name, layer in layers for k, v in layer.items() if not valid_pacing_value(k, v)
    ]
    kept = [{k: v for k, v in layer.items() if valid_pacing_value(k, v)} for _, layer in layers]
    source = next((name for (name, _), layer in zip(layers, kept) if WEEKLY_STOP_KEY in layer), "default")
    return {**kept[1], **kept[0]}, source, ignored


def pacing_notes(declared: Mapping[str, object], file: Mapping[str, object], enforced: float) -> list[str]:
    """Why the pacing policy in effect is not what the cartridge declares: a declared weekly stop outside (0, 1]
    (`enforced` is the stop the verdict enforces when the file holds no valid one), a file weekly stop outside (0, 1],
    a file value the cartridge overrides, a weekly stop only the file holds, and any other declared key whose value
    `valid_pacing_value` refuses."""
    bad = {k for k, v in declared.items() if not valid_pacing_value(k, v)}
    unread = WEEKLY_STOP_KEY in bad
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
        for k in drift(declared, file) if k in file and k not in bad and not (bad_file and k == WEEKLY_STOP_KEY)
    ]
    other_notes = [
        f"{k} {declared[k]!r} in the cartridge is not a value the policy reads, so the verdict ignores it"
        for k in sorted(bad - {WEEKLY_STOP_KEY})
    ]
    file_only_note = [
        f"{WEEKLY_STOP_KEY} {file[WEEKLY_STOP_KEY]!r} comes from policy.pacing.json alone, the cartridge does not declare it",
    ] if WEEKLY_STOP_KEY in file and WEEKLY_STOP_KEY not in declared and not bad_file else []
    return [*unread_note, *bad_file_note, *other_notes, *ignored_notes, *file_only_note]


def extends_of(text: str | None) -> list[str]:
    """The cartridge names its `extends` key lists, in order; a lone string is one name, anything else none."""
    parents = _load(text).get("extends")
    if isinstance(parents, str):
        return [parents]
    return [p for p in parents if isinstance(p, str)] if is_list(parents) else []
