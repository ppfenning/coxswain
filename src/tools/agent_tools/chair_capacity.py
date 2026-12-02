"""Edge: the chair loop's lane cap, read the one way for every caller.

`cox chair run`, `cox console` and the `cox dash` feed all ask `chair_max_in_flight`, so the feed shows the
capacity the loop enforces. The wrong belief was that the pacing policy's `max_in_flight` is that cap: the
team cartridge's `policy.dispatch.max_in_flight` wins over it, and the pacing file is only a fallback.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path

from agent_tools import chair_cap
from core.jsontypes import is_mapping

# The graphs dispatch loop's default (`_DEFAULT_MAX_IN_FLIGHT` in harness/cos.py), used when no cartridge or policy file names a cap.
DEFAULT_MAX_IN_FLIGHT = 3


def _read_text_or_none(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


# The checkout's shipped cartridges, the same fallback the cartridge loader uses for a name cartridges_dir lacks.
_SHIPPED_DIR = Path(__file__).resolve().parents[2] / "cartridges" / "cartridges"


def _cartridge_text(cartridges_dir: Path, name: str, shipped_dir: Path = _SHIPPED_DIR) -> str | None:
    own = _read_text_or_none(cartridges_dir / name / "cartridge.yaml")
    return own if own is not None else _read_text_or_none(shipped_dir / name / "cartridge.yaml")


def _first_along_extends[T](cartridges_dir: Path, team: str, read: Callable[[str | None], T | None]) -> T | None:
    """The first non-None `read` along the team cartridge and its `extends` chain, read from `cartridges_dir`, or
    from the shipped cartridges for a name it lacks."""
    pending, seen = [team], set[str]()
    while pending:
        name = pending.pop(0)
        if name in seen:
            continue
        seen.add(name)
        text = _cartridge_text(cartridges_dir, name)
        value = read(text)
        if value is not None:
            return value
        pending.extend(chair_cap.extends_of(text))
    return None


def _cartridge_cap(cartridges_dir: Path, team: str) -> int | None:
    """The first `policy.dispatch.max_in_flight` along the team cartridge and its `extends` chain."""
    return _first_along_extends(cartridges_dir, team, chair_cap.cap_from_cartridge)


def chair_local_lanes(profile: Mapping[str, object]) -> str:
    """`policy.dispatch.local_lanes` along the team cartridge and its `extends` chain, else "any"."""
    cartridges_dir, team = profile.get("cartridges_dir"), profile.get("team")
    if not (cartridges_dir and isinstance(cartridges_dir, str | Path) and isinstance(team, str) and team):
        return "any"
    found = _first_along_extends(Path(cartridges_dir).expanduser(), team, chair_cap.local_lanes_from_cartridge)
    return found if found is not None else "any"


def chair_lane_prereqs(profile: Mapping[str, object]) -> bool:
    """Edge. `policy.dispatch.lane_prereqs` along the team cartridge and its `extends` chain, else True: placement
    skips a host that fails its lane prerequisites unless a cartridge turns the gate off."""
    cartridges_dir, team = profile.get("cartridges_dir"), profile.get("team")
    if not (cartridges_dir and isinstance(cartridges_dir, str | Path) and isinstance(team, str) and team):
        return True
    found = _first_along_extends(Path(cartridges_dir).expanduser(), team, chair_cap.lane_prereqs_from_cartridge)
    return found if found is not None else True


def pacing_file(runs_dir: Path) -> dict[str, object]:
    """Edge. `<runs_dir>/policy.pacing.json` as a mapping; {} when absent, unreadable, malformed or not a mapping."""
    text = _read_text_or_none(Path(runs_dir) / "policy.pacing.json")
    try:
        raw: object = json.loads(text) if text is not None else {}
    except json.JSONDecodeError:
        return {}
    return dict(raw) if is_mapping(raw) else {}


def _pacing_along_extends(cartridges_dir: Path, team: str) -> list[dict[str, object] | None]:
    """`policy.pacing` of the team cartridge, then of each `extends` ancestor breadth-first, each name once."""
    pending, seen, found = [team], set[str](), list[dict[str, object] | None]()
    while pending:
        name = pending.pop(0)
        if name in seen:
            continue
        seen.add(name)
        text = _cartridge_text(cartridges_dir, name)
        found.append(chair_cap.cartridge_pacing(text))
        pending.extend(chair_cap.extends_of(text))
    return found


def _pacing_chain(profile: Mapping[str, object]) -> list[dict[str, object] | None]:
    """Edge. The team cartridge's `policy.pacing` then its ancestors'; [None] when the profile names no cartridge."""
    cartridges_dir, team = profile.get("cartridges_dir"), profile.get("team")
    if cartridges_dir and isinstance(cartridges_dir, str | Path) and isinstance(team, str) and team:
        return _pacing_along_extends(Path(cartridges_dir).expanduser(), team)
    return [None]


def chair_pacing(runs_dir: Path, profile: Mapping[str, object]) -> tuple[dict[str, object], str]:
    """Edge. The pacing mapping merged from the team cartridge, its `extends` chain and `<runs_dir>/policy.pacing.json`
    (cartridge keys win), with the source of the weekly stop. A profile naming no cartridges dir or team is file-only."""
    chain = _pacing_chain(profile)
    return chair_cap.merge_pacing(chain[0], chain[1:], pacing_file(runs_dir))


def cartridge_pacing_only(profile: Mapping[str, object]) -> dict[str, object]:
    """Edge. What the team cartridge and its `extends` chain declare under `policy.pacing`, with no file; {} if none."""
    chain = _pacing_chain(profile)
    return chair_cap.cartridge_only_pacing(chain[0], chain[1:])


def chair_max_in_flight(runs_dir: Path, profile: Mapping[str, object]) -> int:
    """The lane cap: the team cartridge's `policy.dispatch.max_in_flight`, else its `extends` chain's, else `<runs_dir>/policy.pacing.json`'s, else 3."""
    cartridges_dir, team = profile.get("cartridges_dir"), profile.get("team")
    from_cartridge = (
        _cartridge_cap(Path(cartridges_dir).expanduser(), team)
        if cartridges_dir and isinstance(cartridges_dir, str | Path) and isinstance(team, str) and team
        else None
    )
    if from_cartridge is not None:
        return from_cartridge
    text = _read_text_or_none(Path(runs_dir) / "policy.pacing.json")
    try:
        raw: object = json.loads(text) if text is not None else {}
    except json.JSONDecodeError:
        raw = {}
    value = raw.get("max_in_flight") if is_mapping(raw) else None
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else DEFAULT_MAX_IN_FLIGHT
