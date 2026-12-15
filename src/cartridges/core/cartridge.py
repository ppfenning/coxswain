"""Cartridge loader and validator: resolve base + team into one merged config.

CONTRACT (implement against this; see docs/CLEAN-ROOM.md — write it fresh)

    load(team, cartridges_dir) -> dict

Merge semantics:

1.  A team cartridge declares `extends: <parent>`. Resolve the chain to the
    root, then deep-merge parent-under-child. Child wins on scalar conflicts.
2.  Within EACH layer of that chain, `<layer>/cartridge.d/*.yaml` fragments
    (sorted by filename) fold over that layer, after the layer has already
    been merged into the chain — so `base`'s fragments fold before `base`
    joins `local`, and a team's fragments fold last. Each fragment is
    checked against the ACCUMULATED authority at that point: the parent
    chain, then the layer's own `cartridge.yaml`, then every fragment
    folded before it — not against the layer alone, so a fragment adding a
    kind the layer's `cartridge.yaml` never mentioned is still checked
    against whatever the parent chain declared for it. A refusal names the
    fragment file, never the team.
3.  `context` lists CONCATENATE, base-first. A team pack refines a base
    principle; it does not replace it. Order is the reading order.
4.  Resolved `context` entries are ABSOLUTE paths. Graph scripts have no
    filesystem access — they pass paths to agent nodes, which read them.
5.  Emit `cartridge_dir` and `cartridge_sha` on the resolved dict. The sha
    covers the merged config AND every context pack's content AND every
    fragment's content: changing a charter, or a fragment, changes the
    hash, which resets autonomy streaks.
6.  `crew` is the canonical key for the seats mapping. `cast` is accepted as
    a deprecated alias for one release: a layer using it resolves exactly as
    `crew` would, and is named in the resolved dict's `deprecations` list.
    The resolved dict carries both `crew` and `cast` with the same value.
    Seats are named by function; a seat's old person name (`core.seats`) is
    likewise a deprecated alias for one release, resolved to the function
    name and named in `deprecations`, and a retired seat's binding is dropped
    with a deprecation saying where its work went.

Validation — refuse to resolve, loudly, when:

-   a REQUIRED role from the base is unbound
-   a team TIGHTENS nothing but LOOSENS a risk or ramp the base declared
-   a bound skill name does not resolve to exactly one skill body
-   a context path does not exist
-   a write kind names an apply_arm role that is not bound
-   a layer declares both `cast` and `crew` for the seats mapping
-   a layer binds both a seat's old name and its function name

Fail at load, never at run. A graph that discovers a missing binding halfway
through a production sweep has already done half the damage.

CLI: `python -m core.cartridge --team <name> --json` prints the resolved
cartridge, which is what a shell injects into a graph's `args.cartridge`.
There is deliberately no inline fallback anywhere in a graph — a fallback means
the seam never gets exercised and quietly rots.

IMPLEMENTATION NOTES (decisions the contract left open)

`skill_index` is a REQUIRED keyword argument, not an optional one. The contract
says resolution must refuse when a bound name does not resolve to exactly one
body; a default of `None` would make that check quietly skippable, which is the
precise failure mode this substrate exists to prevent. Build one with
`core.skills.index_from_roots`, or hand tests a plain dict.

`cartridge_sha` hashes the merged config with `context` EXCLUDED, then hashes
each context pack's bytes in resolved order, then each fragment's bytes in the
order they were folded. Context paths are absolute, so including them in the
hashed payload would make the sha depend on where the repo happens to be
checked out — every machine would compute a different hash and no autonomy
streak would ever survive moving a directory. Content is what matters, and
content is what is hashed.

A fragment's `context` entries resolve relative to the TEAM directory (the one
holding `cartridge.yaml`), not to `cartridge.d/` itself — a fragment is
additional declaration for that layer, not a nested cartridge with its own
base path. A fragment's `extends` key, if it has one, is silently ignored:
`_chain` resolves inheritance from each layer's `cartridge.yaml` before any
fragment is read, so by the time a fragment is folded in, the chain is
already fixed.

`_fold_fragments` is the one place fragments are folded and checked against an
authority; `load` only reads files (the layer's `cartridge.yaml` and its
`cartridge.d/*.yaml`) and calls it once per layer, so an illegal loosening is
reported exactly once no matter how many fragments led to it. An empty or
comment-only fragment file parses to `None`; it folds as `{}`, exactly as if
the file were absent, rather than being refused.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from functools import reduce
from pathlib import Path
from typing import TypeGuard, cast

import yaml

from core.init import init_plan, render_plan
from core.jsontypes import is_dict, is_list, is_mapping
from core.landing import valid_branch
from core.seats import rename_seats

__all__ = ["CartridgeError", "load"]

# A team may move a value toward the strict end of these orderings, never back.
RISK_ORDER: Mapping[str, int] = {"low": 0, "medium": 1, "high": 2}
RAMP_ORDER: Mapping[str, int] = {"eligible": 0, "deferred": 1, "gated": 2, "never": 3}
GATE_ORDER: Mapping[str, int] = {"ticket": 0, "phase": 1, "epic": 2, "full": 3}
COST_LEVEL_ORDER: Mapping[str, int] = {"strict": 0, "moderate": 1, "liberal": 2}
INTAKE_PULL_VALUES: tuple[str, ...] = ("off", "on", "explicit")

# apply_arm usually names a role, but three values are literal sinks rather than
# agent roles: the shell applies it itself, it goes out as a pull request, or
# the harness's workstore arm writes the ticket in code (graphs `harness.gate`).
NON_ROLE_APPLY_ARMS = frozenset({"shell", "pr", "workstore"})

# Emitted by load(), so excluded from the payload that load() hashes. `cast`
# and `deprecations` are excluded too: `cast` mirrors `crew` exactly, and
# `deprecations` records which spelling a layer used, neither of which is
# content a team declared.
DERIVED_KEYS = frozenset({"cartridge_dir", "cartridge_sha", "cast", "deprecations", "overlay_sha"})

OVERLAY_ALLOWED_KEYS = frozenset({"context", "policy", "landing_areas", "description"})

# The flat `--team` parser's `--cartridges-dir` default and `init`'s template
# source both resolve to the package's own `cartridges/`, never the shell's
# cwd; one constant is how the two parsers are kept in agreement.
_DEFAULT_CARTRIDGES_DIR = Path(__file__).resolve().parent.parent / "cartridges"


class CartridgeError(Exception):
    """A cartridge could not be resolved, or resolved into something invalid."""


def _read_yaml(path: Path, *, empty_ok: bool = False) -> dict[str, object]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise CartridgeError(f"{path}: cannot read cartridge: {exc}") from exc
    if data is None and empty_ok:
        return {}
    if not is_dict(data):
        raise CartridgeError(f"{path}: expected a mapping at the top level, got {type(data).__name__}")
    return data


def _normalize_crew(raw: Mapping[str, object], label: str) -> tuple[dict[str, object], list[str], list[str]]:
    """`cast` is a deprecated alias for `crew`, treated exactly as `crew` for
    merging and validation, and a seat's old person name is a deprecated alias
    for its function name (`core.seats`). `label` is the layer or fragment
    name a problem or deprecation names, matching the labels `layers()` uses.
    Returns (normalized, deprecations, problems). A conflict is returned as a
    problem string rather than raised, so `_resolve` reports it alongside
    every other problem the chain has, in one pass.
    """
    if "cast" in raw and "crew" in raw:
        problem = f"{label}: declares both 'cast' and 'crew'; 'cast' is a deprecated alias for 'crew'"
        return dict(raw), [], [problem]
    normalized = dict(raw)
    deprecations: list[str] = []
    if "cast" in normalized:
        normalized["crew"] = normalized.pop("cast")
        deprecations.append(f"{label}: rename cast to crew")
    crew = normalized.get("crew")
    if not is_mapping(crew):
        return normalized, deprecations, []
    renamed, seat_deprecations, problems = rename_seats(crew, label)
    normalized["crew"] = renamed
    return normalized, [*deprecations, *seat_deprecations], problems


# The cartridges this checkout ships (base, local, example-team, ...). A workspace's cartridges_dir holds its own
# team cartridge; one it does not hold is read from here, so a workspace never tracks a symlink into one machine's
# install (2026-10-23: a workspace refreshed from another machine broke every run on this one).
SHIPPED_DIR = Path(__file__).resolve().parent.parent / "cartridges"


def cartridge_dir(name: str, cartridges_dir: Path, shipped_dir: Path = SHIPPED_DIR) -> Path:
    """`cartridges_dir/<name>` when it holds a cartridge.yaml, else the shipped `<name>` when that does, else
    `cartridges_dir/<name>` (so a missing cartridge is reported where the workspace expected it)."""
    own = cartridges_dir / name
    if (own / "cartridge.yaml").is_file():
        return own
    shipped = shipped_dir / name
    return shipped if (shipped / "cartridge.yaml").is_file() else own


def _chain(team: str, cartridges_dir: Path) -> list[tuple[str, Path, dict[str, object]]]:
    """Resolve the `extends` chain, returned base-first (root ... team)."""
    seen: list[str] = []
    chain: list[tuple[str, Path, dict[str, object]]] = []
    name: object = team
    while name is not None:
        if not isinstance(name, str):
            raise CartridgeError(f"'extends' must name a cartridge, got {name!r}")
        if name in seen:
            raise CartridgeError("cartridge inheritance cycle: " + " -> ".join([*seen, name]))
        seen.append(name)
        directory = cartridge_dir(name, cartridges_dir)
        manifest = directory / "cartridge.yaml"
        if not manifest.is_file():
            raise CartridgeError(f"no cartridge for '{name}': expected {manifest} (or a shipped one in {SHIPPED_DIR})")
        raw = _read_yaml(manifest)
        chain.append((name, directory, raw))
        name = raw.get("extends")
    chain.reverse()
    return chain


def _fragments(directory: Path) -> list[tuple[Path, dict[str, object]]]:
    """Read `<directory>/cartridge.d/*.yaml`, sorted by filename.

    A directory with no `cartridge.d/` yields no fragments — a team that has
    never split anything out resolves exactly as it did before fragments
    existed. An empty or comment-only fragment reads as `{}`, as if absent.
    A fragment's `context` entries resolve against `directory` itself (the
    team directory), not against `cartridge.d/`.
    """
    frag_dir = directory / "cartridge.d"
    if not frag_dir.is_dir():
        return []
    fragments: list[tuple[Path, dict[str, object]]] = []
    for path in sorted(frag_dir.glob("*.yaml")):
        raw = _read_yaml(path, empty_ok=True)
        frag = dict(raw)
        frag["context"] = _absolutise_context(raw, directory)
        fragments.append((path, frag))
    return fragments


def _absolutise_context(raw: Mapping[str, object], directory: Path) -> list[str]:
    """Context paths are relative to the cartridge that declared them."""
    entries = raw.get("context", [])
    if not isinstance(entries, Sequence) or isinstance(entries, (str, bytes)):
        raise CartridgeError(f"{directory}: 'context' must be a list, got {type(entries).__name__}")
    return [str((directory / str(entry)).resolve()) for entry in cast("Sequence[object]", entries)]


def _merge(
    parent: Mapping[str, object], child: Mapping[str, object], *, top_level: bool = True
) -> dict[str, object]:
    """Deep-merge child over parent. Top-level `context` concatenates; other lists replace.

    Only a layer's own `context` is a list of pack paths. A nested `context`,
    such as a seat's string under `crew`, replaces like any other value.

    A list that is not `context` is a value, not a tree — a team that names its
    board sections means those sections, not the base's plus its own.

    `policy.pacing` is neither a risk nor a ramp, so it merges like any other
    mapping here: a team layer may set or override its fields without the
    tighten-only restriction `_loosenings` enforces on write_kinds.
    `policy.tracker` is the same: neither a risk nor a ramp, so a team layer
    may set it freely.
    """
    merged = dict(parent)
    for key, value in child.items():
        if top_level and key == "context":
            merged[key] = [*cast("Sequence[object]", parent.get(key, [])), *cast("Sequence[object]", value)]
        elif is_mapping(value) and is_mapping(parent_value := parent.get(key)):
            merged[key] = _merge(parent_value, value, top_level=False)
        else:
            merged[key] = value
    return merged


def _loosenings(parent_kinds: Mapping[str, object], child_kinds: Mapping[str, object], child: str) -> list[str]:
    """A team may tighten a risk or ramp. It may never loosen one."""
    problems: list[str] = []
    for kind, spec in child_kinds.items():
        base = parent_kinds.get(kind)
        if not is_mapping(spec) or not is_mapping(base):
            continue
        for field, order in (("risk", RISK_ORDER), ("ramp", RAMP_ORDER)):
            if field not in spec or field not in base:
                continue
            new, old = cast("str", spec[field]), cast("str", base[field])
            if new not in order:
                problems.append(f"'{child}' sets {kind}.{field} to unknown value '{new}'")
            elif old in order and order[new] < order[old]:
                problems.append(
                    f"'{child}' loosens {kind}.{field} from '{old}' to '{new}'; "
                    "a team may tighten what the base declared, never loosen it"
                )
    return problems


def gate_loosening(parent: str, child: str, label: str) -> str | None:
    """Tighten-only: `child` may move `policy.gate` toward `ticket`, never toward `full`."""
    if child not in GATE_ORDER:
        return f"'{label}' sets policy.gate to unknown value '{child}'; must be one of {', '.join(GATE_ORDER)}"
    if parent in GATE_ORDER and GATE_ORDER[child] > GATE_ORDER[parent]:
        return (
            f"'{label}' loosens policy.gate from '{parent}' to '{child}'; "
            "a team may tighten what the base declared, never loosen it"
        )
    return None


def cost_level_loosening(parent: str, child: str, label: str) -> str | None:
    """Tighten-only: `child` may move `policy.cost.level` toward `strict`, never toward `liberal`."""
    if child not in COST_LEVEL_ORDER:
        return f"'{label}' sets policy.cost.level to unknown value '{child}'; must be one of {', '.join(COST_LEVEL_ORDER)}"
    if parent in COST_LEVEL_ORDER and COST_LEVEL_ORDER[child] > COST_LEVEL_ORDER[parent]:
        return (
            f"'{label}' loosens policy.cost.level from '{parent}' to '{child}'; "
            "a team may tighten what the base declared, never loosen it"
        )
    return None


def _is_plain_list(value: object) -> TypeGuard[Sequence[object]]:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes))


def _as_mapping(value: object) -> Mapping[str, object]:
    return value if is_mapping(value) else {}


# `landing_areas.checks` is the build/lint/test list a project layer may
# declare; an overlay's list REPLACES the base cartridge's list for that
# tree, because a project that runs `bash -n` does not also want `pytest`.
# That is the opposite of the repo-root `.agent-checks` file, which ADDS
# extra checks and is untouched by this key.
# `landing_areas.level_checks` and `ticket_checks` are additive lists of the same shape, for the level and ticket gates; absent stays absent.
# `landing_areas.land_checks` is a `ci` or `local` selector, not a list; absent means local.
# `landing_areas.land_at` is `ticket`, `level` or `task`, the granularity landing happens at; absent means ticket.
# `landing_areas.phase_prs` is `merge` or `stacked`, how a phase of an epic lands; absent means merge.
# `landing_areas.target_branch` is the default branch an initiative lands into; absent means the repository's default chain.
# `landing_areas.base_by_kind` maps a lowercase kind word to the branch an initiative of that kind lands into, for example `{hotfix: main}`.
# `landing_areas.integration_checks` is an additive list of the same shape, run against the packages a change touched; a `cmd` may hold the literal placeholder `{packages}`; absent stays absent.
# `landing_areas.test_database` names a lane's test database (`env`, `template`) and optionally how to remove it (`drop`); absent means no per-lane test database.
# `test_database.schema` is a repository-relative path (no leading slash, no `..` segment); `test_database.create` holds `{name}`, may hold `{schema}`, and requires `schema`.
_OVERLAY_NESTED_ALLOWED = {
    "policy": frozenset({"review_tier", "cost"}),
    "landing_areas": frozenset(
        {
            "checks",
            "level_checks",
            "ticket_checks",
            "integration_checks",
            "land_checks",
            "land_at",
            "phase_prs",
            "target_branch",
            "base_by_kind",
            "test_database",
        }
    ),
}

# Which allowed nested subkeys hold a list of entries rather than a mapping;
# `landing_areas.checks` is the one exception to the mapping shape the loop
# in `overlay_errors` otherwise assumes.
_OVERLAY_LIST_SUBKEYS = frozenset({"checks", "level_checks", "ticket_checks", "integration_checks"})


def _checks_problems(checks: object, key: str = "checks") -> list[str]:
    """A `checks`-shaped list named `key`: non-empty, each entry a mapping with `name` and `cmd`, names unique."""
    if not _is_plain_list(checks):
        return [f"project layer overlay refuses landing_areas.{key}: must be a list, got {type(checks).__name__}"]
    if not checks:
        return [f"project layer overlay refuses landing_areas.{key}: list must not be empty"]
    problems: list[str] = []
    seen: list[str] = []
    for entry in checks:
        if not is_mapping(entry) or "name" not in entry or "cmd" not in entry:
            problems.append(f"project layer overlay refuses {key} entry {entry!r}: missing 'name' or 'cmd'")
            continue
        if not all(isinstance(entry.get(k), str) and cast("str", entry[k]).strip() for k in ("name", "cmd")):
            problems.append(f"project layer overlay refuses {key} entry {entry!r}: 'name' and 'cmd' must be non-empty strings")
            continue
        if entry["name"] in seen:
            problems.append(f"project layer overlay refuses {key} entry '{entry['name']}': duplicate name")
        seen.append(cast("str", entry["name"]))
    return problems


def _land_checks_problems(value: object) -> list[str]:
    """`land_checks` must be the string `ci` or `local`."""
    if isinstance(value, str) and value in ("ci", "local"):
        return []
    return [f"project layer overlay refuses landing_areas.land_checks: must be 'ci' or 'local', got {value!r}"]


def _land_at_problems(value: object) -> list[str]:
    """`land_at` must be `initiative` or `task`; the alias `ticket` and the retired `level` are still read."""
    from core.landing import ACCEPTED_LAND_AT  # lazy: keeps the import edge one way

    if isinstance(value, str) and value in ACCEPTED_LAND_AT:
        return []
    allowed = ", ".join(repr(v) for v in ACCEPTED_LAND_AT)
    return [f"project layer overlay refuses landing_areas.land_at: must be one of {allowed}, got {value!r}"]


def _phase_prs_problems(value: object) -> list[str]:
    """`phase_prs` must be `merge` or `stacked`."""
    from core.landing import PHASE_PRS_VALUES  # lazy: keeps the import edge one way

    if isinstance(value, str) and value in PHASE_PRS_VALUES:
        return []
    allowed = ", ".join(repr(v) for v in PHASE_PRS_VALUES)
    return [f"project layer overlay refuses landing_areas.phase_prs: must be one of {allowed}, got {value!r}"]


def _target_branch_problems(value: object) -> list[str]:
    """`target_branch` must be a bare branch name under git's ref-name rules."""
    try:
        valid_branch(value, "overlay")
    except ValueError:
        return [f"project layer overlay refuses landing_areas.target_branch: must be a valid branch name, got {value!r}"]
    return []


_TEST_DATABASE_KEYS = frozenset({"env", "template", "drop", "schema", "create"})
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _test_database_problems(value: object) -> list[str]:
    """`test_database` is {env, template, drop?, schema?, create?}: `template` holds one `{lane}` with a non-empty suffix, `drop` and `create` hold `{name}`, `create` needs a repo-relative `schema`."""
    prefix = "project layer overlay refuses landing_areas.test_database"
    if not is_mapping(value):
        return [f"{prefix}: must be a mapping, got {type(value).__name__}"]
    problems = [f"{prefix}: unknown key '{key}'" for key in value if key not in _TEST_DATABASE_KEYS]
    env, template, drop = value.get("env"), value.get("template"), value.get("drop")
    if not isinstance(env, str) or not _ENV_NAME.fullmatch(env):
        problems.append(f"{prefix}: env must be a valid environment variable name, got {env!r}")
    if not isinstance(template, str) or template.count("{lane}") != 1:
        problems.append(f"{prefix}: template must be a string with exactly one '{{lane}}', got {template!r}")
    elif not template.partition("{lane}")[2]:
        problems.append(f"{prefix}: template must have text after '{{lane}}', got {template!r}")
    if "drop" in value and (not isinstance(drop, str) or "{name}" not in drop):
        problems.append(f"{prefix}: drop must be a string containing '{{name}}', got {drop!r}")
    schema, create = value.get("schema"), value.get("create")
    if "schema" in value and (
        not isinstance(schema, str)
        or not schema.strip()
        or schema.startswith("/")
        or ".." in schema.split("/")
    ):
        problems.append(
            f"{prefix}: schema must be a non-empty path relative to the repository, "
            f"with no leading '/' and no '..' segment, got {schema!r}"
        )
    if "create" in value and (not isinstance(create, str) or "{name}" not in create):
        problems.append(f"{prefix}: create must be a string containing '{{name}}', got {create!r}")
    if "create" in value and "schema" not in value:
        problems.append(f"{prefix}: create requires schema")
    return problems


def _cost_overlay_problems(cost: object) -> list[str]:
    """Only `level` is overlayable under `policy.cost`; `bounds` is a base/team concern, never a project one."""
    if not is_mapping(cost):
        return [f"overlay key 'policy.cost' must be a mapping, got {type(cost).__name__}"]
    return [f"project layer overlay refuses key 'policy.cost.{sub}'" for sub in cost if sub != "level"]


def overlay_errors(overlay: Mapping[str, object]) -> list[str]:
    """Refused top-level keys, refused nested keys, and malformed values, named for `CartridgeError`."""
    problems = [f"project layer overlay refuses key '{key}'" for key in overlay if key not in OVERLAY_ALLOWED_KEYS]
    context = overlay.get("context")
    if context is not None and not _is_plain_list(context):
        problems.append(f"overlay key 'context' must be a list, got {type(context).__name__}")
    for key, allowed_subkeys in _OVERLAY_NESTED_ALLOWED.items():
        value = overlay.get(key)
        if value is None:
            continue
        if not is_mapping(value):
            problems.append(f"overlay key '{key}' must be a mapping, got {type(value).__name__}")
            continue
        problems += [f"project layer overlay refuses key '{key}.{sub}'" for sub in value if sub not in allowed_subkeys]
        for allowed_subkey in allowed_subkeys:
            sub_value = value.get(allowed_subkey)
            if sub_value is None:
                continue
            if allowed_subkey in _OVERLAY_LIST_SUBKEYS:
                problems += _checks_problems(sub_value, allowed_subkey)
            elif allowed_subkey == "land_checks":
                problems += _land_checks_problems(sub_value)
            elif allowed_subkey == "land_at":
                problems += _land_at_problems(sub_value)
            elif allowed_subkey == "phase_prs":
                problems += _phase_prs_problems(sub_value)
            elif allowed_subkey == "target_branch":
                problems += _target_branch_problems(sub_value)
            elif allowed_subkey == "base_by_kind":
                from core.landing import base_by_kind_problems  # lazy: keeps the import edge one way

                problems += [f"project layer overlay refuses {problem}" for problem in base_by_kind_problems(sub_value)]
            elif allowed_subkey == "test_database":
                problems += _test_database_problems(sub_value)
            elif allowed_subkey == "cost":
                problems += _cost_overlay_problems(sub_value)
            elif not is_mapping(sub_value):
                problems.append(f"overlay key '{key}.{allowed_subkey}' must be a mapping, got {type(sub_value).__name__}")
    return problems


def _overlay_review_tier(overlay: Mapping[str, object]) -> Mapping[str, object]:
    return _as_mapping(_as_mapping(overlay.get("policy")).get("review_tier"))


def _overlay_cost_level(overlay: Mapping[str, object]) -> str | None:
    return cast("str | None", _as_mapping(_as_mapping(overlay.get("policy")).get("cost")).get("level"))


# Lists whose membership review_tier's tighten-only rule bounds in opposite
# directions: more tier2 surfaces is more scrutiny (tighter); more tier0
# patterns routes more work to the weakest review (looser).
_REVIEW_TIER_GROW_ONLY = frozenset({"tier2_surfaces"})
_REVIEW_TIER_SHRINK_ONLY = frozenset({"tier0_patterns"})


def _review_tier_problems(base: Mapping[str, object], overlay: Mapping[str, object]) -> list[str]:
    """Every tighten-only violation in `overlay` against `base`'s `review_tier`."""
    problems: list[str] = []
    for key, new in overlay.items():
        old = base.get(key)
        if key in _REVIEW_TIER_GROW_ONLY or key in _REVIEW_TIER_SHRINK_ONLY:
            if not _is_plain_list(new):
                problems.append(f"overlay sets {key} to {type(new).__name__}, not a list")
            elif _is_plain_list(old):
                grows = key in _REVIEW_TIER_GROW_ONLY
                changed = [v for v in old if v not in new] if grows else [v for v in new if v not in old]
                if changed:
                    verb, allowed = ("drops", "add") if grows else ("adds", "remove")
                    problems.append(f"overlay {verb} {key} {changed}; a project layer may only {allowed} entries")
        elif isinstance(new, bool) or not isinstance(new, (int, float)):
            problems.append(f"overlay sets review_tier.{key} to {type(new).__name__}, not a number")
        elif isinstance(old, (int, float)) and not isinstance(old, bool) and new > old:
            problems.append(
                f"overlay raises review_tier.{key} from {old} to {new}; a project layer may only lower a threshold"
            )
    return problems


def apply_overlay(
    resolved: Mapping[str, object], overlay: Mapping[str, object] | None, overlay_dir: Path | str | None = None
) -> dict[str, object]:
    """Merge the project layer's whitelisted keys over `resolved`, unchecked; `overlay=None` returns it unchanged."""
    if overlay is None:
        return dict(resolved)
    merged = dict(resolved)
    if overlay.get("context") is not None:
        entries: list[object] = (
            [str((Path(overlay_dir) / str(entry)).resolve()) for entry in cast("Iterable[object]", overlay["context"])]
            if overlay_dir is not None
            else list(cast("Iterable[object]", overlay["context"]))
        )
        merged["context"] = [*cast("Sequence[object]", resolved.get("context", [])), *entries]
    if "description" in overlay:
        merged["description"] = overlay["description"]
    landing_areas = _as_mapping(overlay.get("landing_areas"))
    overlay_landing = {
        key: landing_areas[key]
        for key in (
            "checks",
            "level_checks",
            "ticket_checks",
            "integration_checks",
            "land_checks",
            "land_at",
            "phase_prs",
            "target_branch",
            "base_by_kind",
            "test_database",
        )
        if landing_areas.get(key) is not None
    }
    if overlay_landing:
        merged["landing_areas"] = {**_as_mapping(resolved.get("landing_areas")), **overlay_landing}
    review_tier = _overlay_review_tier(overlay)
    if review_tier:
        base_policy = _as_mapping(resolved.get("policy"))
        base_review_tier = _as_mapping(base_policy.get("review_tier"))
        merged["policy"] = {**base_policy, "review_tier": {**base_review_tier, **review_tier}}
    cost_level = _overlay_cost_level(overlay)
    if cost_level is not None:
        base_policy = _as_mapping(merged.get("policy"))
        base_cost = _as_mapping(base_policy.get("cost"))
        merged["policy"] = {**base_policy, "cost": {**base_cost, "level": cost_level}}
    return merged


def test_database_setting(cartridge: Mapping[str, object]) -> Mapping[str, object] | None:
    """The `landing_areas.test_database` mapping of a resolved cartridge, or None when absent."""
    return cast("Mapping[str, object] | None", _as_mapping(cartridge.get("landing_areas")).get("test_database"))


def integration_checks_setting(cartridge: Mapping[str, object]) -> list[object]:
    """The `landing_areas.integration_checks` list of a resolved cartridge, or an empty list when absent."""
    return list(cast("Iterable[object]", _as_mapping(cartridge.get("landing_areas")).get("integration_checks") or []))


def _merge_overlay(
    team: str,
    merged: Mapping[str, object],
    overlay: Mapping[str, object],
    overlay_dir: Path | str | None,
    skill_index: Mapping[str, Sequence[object]],
) -> dict[str, object]:
    """`merged` with `overlay` applied, raising CartridgeError listing EVERY overlay problem found."""
    review_tier = _overlay_review_tier(overlay)
    base_review_tier = _as_mapping(_as_mapping(merged.get("policy")).get("review_tier"))
    cost_level = _overlay_cost_level(overlay)
    base_cost_level = cast("str | None", _as_mapping(_as_mapping(merged.get("policy")).get("cost")).get("level"))
    cost_problem = (
        cost_level_loosening(base_cost_level, cost_level, team)
        if cost_level is not None and base_cost_level is not None
        else None
    )
    problems = [
        *overlay_errors(overlay),
        *_review_tier_problems(base_review_tier, review_tier),
        *([cost_problem] if cost_problem else []),
    ]
    if problems:
        raise CartridgeError(
            f"cartridge '{team}' overlay failed to resolve ({len(problems)} problem(s)):\n  - "
            + "\n  - ".join(problems)
        )
    overlaid = apply_overlay(merged, overlay, overlay_dir)
    validation = _validate(overlaid, skill_index)
    if validation:
        raise CartridgeError(
            f"cartridge '{team}' overlay failed to resolve ({len(validation)} problem(s)):\n  - "
            + "\n  - ".join(validation)
        )
    return overlaid


def _fold_fragments(
    layer: Mapping[str, object],
    fragments: Sequence[tuple[str, Mapping[str, object]]],
    authority: Mapping[str, object],
) -> tuple[dict[str, object], list[str]]:
    """Fold `fragments` (sorted-filename order, already read) over `layer`.

    Each fragment is checked against the ACCUMULATED authority: `authority`
    as given (the parent chain merged with this layer's own `cartridge.yaml`),
    then every fragment folded before it. A fragment that loosens a risk or
    ramp field against that accumulated authority is a problem string naming
    the fragment's own label, never the team. Pure: takes already-read dicts,
    returns the folded layer and the problems found; nothing here reads a
    file or rebinds a running total from outside.
    """

    def step(
        acc: tuple[dict[str, object], dict[str, object], list[str]],
        fragment: tuple[str, Mapping[str, object]],
    ) -> tuple[dict[str, object], dict[str, object], list[str]]:
        folded, current_authority, problems = acc
        label, frag = fragment
        frag_kinds = frag.get("write_kinds")
        authority_kinds = current_authority.get("write_kinds")
        frag_policy = _as_mapping(frag.get("policy"))
        authority_gate = _as_mapping(current_authority.get("policy")).get("gate")
        gate_problem = (
            gate_loosening(cast("str", authority_gate), cast("str", frag_policy["gate"]), label)
            if "gate" in frag_policy and authority_gate is not None
            else None
        )
        found = [
            *(
                _loosenings(authority_kinds, frag_kinds, label)
                if is_mapping(frag_kinds) and is_mapping(authority_kinds)
                else []
            ),
            *([gate_problem] if gate_problem else []),
        ]
        next_folded = _merge(folded, frag)
        return next_folded, next_folded, [*problems, *found]

    folded, _, problems = reduce(step, fragments, (dict(layer), dict(authority), []))
    return folded, problems


def _walk(
    chain: Sequence[tuple[str, Path, dict[str, object]]],
) -> tuple[list[tuple[str, dict[str, object]]], list[str], list[Path], list[str]]:
    """Walk `chain` base-first, snapshotting the resolved-so-far cartridge.

    One entry per layer right after its `cartridge.yaml` merges, labelled by
    that layer's name; one entry per fragment right after it folds, labelled
    `<layer>/cartridge.d/<file>.yaml`. Each fragment folds through
    `_fold_fragments` one at a time so a snapshot can be taken between
    fragments, checked against everything folded before it — the same
    accumulated authority `_fold_fragments` computes when given the whole
    list at once. `load` and `layers` share this walk; neither re-derives it.

    Every layer's and fragment's raw dict is normalized through
    `_normalize_crew` before it merges or folds, so `cast` and `crew` are
    interchangeable for the rest of resolution, and so are a seat's old
    person name and its function name; each use of `cast` or of an old seat
    name appends to the returned deprecations, in the order layers and
    fragments fold. A layer or fragment declaring both `cast` and `crew`, or
    both a seat's old and new name, appends to the returned problems instead
    of raising, alongside every other problem.
    """
    entries: list[tuple[str, dict[str, object]]] = []
    merged: dict[str, object] = {}
    problems: list[str] = []
    deprecations: list[str] = []
    fragment_paths: list[Path] = []
    for name, directory, raw in chain:
        normalized_layer, layer_deprecations, layer_problems = _normalize_crew(raw, name)
        deprecations.extend(layer_deprecations)
        problems.extend(layer_problems)
        level = dict(normalized_layer)
        level["context"] = _absolutise_context(normalized_layer, directory)
        child_kinds = level.get("write_kinds")
        parent_kinds = merged.get("write_kinds")
        if is_mapping(child_kinds) and is_mapping(parent_kinds):
            problems.extend(_loosenings(parent_kinds, child_kinds, name))
        child_policy = _as_mapping(level.get("policy"))
        parent_gate = _as_mapping(merged.get("policy")).get("gate")
        if "gate" in child_policy and parent_gate is not None:
            gate_problem = gate_loosening(cast("str", parent_gate), cast("str", child_policy["gate"]), name)
            if gate_problem:
                problems.append(gate_problem)
        layer_authority = _merge(merged, level)
        entries.append((name, layer_authority))
        current = layer_authority
        for path, frag in _fragments(directory):
            fragment_paths.append(path)
            label = f"{name}/cartridge.d/{path.name}"
            normalized_frag, frag_deprecations, frag_problems = _normalize_crew(frag, label)
            deprecations.extend(frag_deprecations)
            problems.extend(frag_problems)
            current, frag_problems = _fold_fragments(current, [(label, normalized_frag)], current)
            problems.extend(frag_problems)
            entries.append((label, current))
        merged = current
    return entries, problems, fragment_paths, deprecations


def _overlay_text(overlay: Mapping[str, object]) -> str:
    return json.dumps(overlay, sort_keys=True, separators=(",", ":"), default=str)


def _cartridge_sha(
    merged: Mapping[str, object],
    context_paths: Sequence[str],
    fragment_paths: Sequence[Path] = (),
    overlay: Mapping[str, object] | None = None,
) -> str:
    payload = {k: v for k, v in merged.items() if k not in DERIVED_KEYS and k != "context"}
    digest = hashlib.sha256()
    digest.update(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8"))
    for path in context_paths:
        digest.update(b"\0")
        digest.update(Path(path).read_bytes())
    for path in fragment_paths:
        digest.update(b"\0")
        digest.update(Path(path).read_bytes())
    if overlay is not None:
        digest.update(b"\0")
        digest.update(_overlay_text(overlay).encode("utf-8"))
    return digest.hexdigest()


def _intake_problems(merged: Mapping[str, object]) -> list[str]:
    """Problems with `intake`: `pull` is off, on or explicit; explicit needs a non-blank string `pull_label`."""
    intake = merged.get("intake")
    # A list is the older `intake` shape: the sources a cartridge feeds the chair (local, example-team).
    # It replaces the base mapping when merged, so it carries no pull settings and `pull` reads as on.
    if intake is None or is_list(intake):
        return []
    if not is_mapping(intake):
        return [f"intake must be a mapping, got {type(intake).__name__}"]
    pull = intake.get("pull")
    label = intake.get("pull_label")
    allowed = ", ".join(INTAKE_PULL_VALUES)
    hint = "; quote it, YAML reads a bare on or off as a boolean" if isinstance(pull, bool) else ""
    pull_problem = (
        [f"intake.pull is set to unknown value '{pull}'; must be one of {allowed}{hint}"]
        if pull is not None and pull not in INTAKE_PULL_VALUES
        else []
    )
    if label is not None and not isinstance(label, str):
        label_problem = [f"intake.pull_label must be a string, got {type(label).__name__}"]
    elif pull == "explicit" and (label is None or not label.strip()):
        label_problem = ["intake.pull is 'explicit' but intake.pull_label is missing or blank; set a non-empty string"]
    else:
        label_problem = []
    return [*pull_problem, *label_problem]


def _validate(merged: Mapping[str, object], skill_index: Mapping[str, Sequence[object]]) -> list[str]:
    problems: list[str] = []
    skills = cast("object", merged.get("skills") or {})
    if not is_mapping(skills):
        return [f"'skills' must be a mapping, got {type(skills).__name__}"]

    roles = cast("object", merged.get("roles") or {})
    required = cast("Iterable[object]", roles.get("required", []) if is_mapping(roles) else [])
    for role in required:
        if role not in skills:
            problems.append(f"required role '{role}' is unbound; bind it under 'skills'")

    for role, name in skills.items():
        bodies = skill_index.get(cast("str", name), ())
        if len(bodies) == 1:
            continue
        if not bodies:
            problems.append(f"role '{role}' binds skill '{name}', which resolves to no skill body")
        else:
            found = ", ".join(str(b) for b in bodies)
            problems.append(f"role '{role}' binds skill '{name}', which resolves to {len(bodies)} bodies: {found}")

    # Seats bind Claude Code plugin skills (superpowers:*, example-skills:*, ...)
    # that live in the provider's plugin cache, not in the harness skill index;
    # they are not validated here. Only role bindings under `skills` are.
    for entry in cast("Iterable[str]", merged.get("context", [])):
        if not Path(entry).is_file():
            problems.append(f"context pack does not exist: {entry}")

    policy = _as_mapping(merged.get("policy"))
    if "gate" in policy and policy["gate"] not in GATE_ORDER:
        problems.append(f"policy.gate is set to unknown value '{policy['gate']}'; must be one of {', '.join(GATE_ORDER)}")

    cost = _as_mapping(merged.get("policy")).get("cost")
    if cost is not None:
        level = _as_mapping(cost).get("level")
        if level is not None and level not in COST_LEVEL_ORDER:
            problems.append(
                f"policy.cost.level is set to unknown value '{level}'; must be one of {', '.join(COST_LEVEL_ORDER)}"
            )
        bounds = _as_mapping(cost).get("bounds")
        if bounds is not None and not isinstance(bounds, str):
            problems.append(f"policy.cost.bounds must be null or a string, got {type(bounds).__name__}")

    problems.extend(_intake_problems(merged))

    write_kinds = cast("object", merged.get("write_kinds") or {})
    if is_mapping(write_kinds):
        for kind, spec in write_kinds.items():
            if not is_mapping(spec):
                continue
            arm = spec.get("apply_arm")
            if arm is None or arm in NON_ROLE_APPLY_ARMS or arm in skills:
                continue
            problems.append(f"write kind '{kind}' names apply_arm '{arm}', which is not a bound role")

    crew = merged.get("crew")
    if is_mapping(crew):
        for seat, entry in crew.items():
            if is_mapping(entry) and "enabled" in entry and not isinstance(entry["enabled"], bool):
                problems.append(f"seat '{seat}' sets enabled to {entry['enabled']!r}; enabled must be a bool")

    return problems


def _resolve(
    team: str,
    cartridges_dir: Path | str,
    *,
    skill_index: Mapping[str, Sequence[object]],
    overlay: Mapping[str, object] | None = None,
    overlay_dir: Path | str | None = None,
) -> list[tuple[str, dict[str, object]]]:
    """Resolve `team`'s full chain, then the project layer's `overlay`, and return every snapshot `_walk` recorded.

    Raises CartridgeError listing EVERY problem found, not just the first — a
    caller fixing bindings one error per run is a caller who stops reading
    them. The last entry carries `cartridge_dir`/`cartridge_sha`, the same
    values `load` has always returned; `load` and `layers` are both thin
    reads of this one resolution, never two.
    """
    cartridges_dir = Path(cartridges_dir).expanduser().resolve()
    chain = _chain(team, cartridges_dir)
    entries, problems, fragment_paths, deprecations = _walk(chain)
    merged = entries[-1][1]

    problems = [*problems, *_validate(merged, skill_index)]
    if problems:
        raise CartridgeError(
            f"cartridge '{team}' failed to resolve ({len(problems)} problem(s)):\n  - "
            + "\n  - ".join(problems)
        )

    overlaid = merged if overlay is None else _merge_overlay(team, merged, overlay, overlay_dir, skill_index)

    final = dict(overlaid)
    final["cartridge_dir"] = str(chain[-1][1].resolve())
    final["cartridge_sha"] = _cartridge_sha(final, cast("Sequence[str]", final.get("context", [])), fragment_paths, overlay)
    final["overlay_sha"] = (
        hashlib.sha256(_overlay_text(overlay).encode("utf-8")).hexdigest() if overlay is not None else None
    )
    final["deprecations"] = deprecations
    # `cast` is a deprecated alias for `crew`; mirrored here so readers still
    # on the old name keep working. Drop this line when `cast` is removed
    # next release. `_normalize_crew` renames a layer's seats key from `cast`
    # to `crew` before it enters the payload `cartridge_sha` hashes (merge
    # rule 5), so this release changes the sha, and resets the autonomy
    # streak, for every team whose cartridge declared `cast`.
    final["cast"] = final.get("crew", {})
    return [*entries[:-1], (entries[-1][0], final)]


def load(
    team: str,
    cartridges_dir: Path | str,
    *,
    skill_index: Mapping[str, Sequence[object]],
    overlay: Mapping[str, object] | None = None,
    overlay_dir: Path | str | None = None,
) -> dict[str, object]:
    """Resolve `team` against its inheritance chain and the project layer's overlay, and validate the result.

    Raises CartridgeError listing EVERY problem found, not just the first — a
    caller fixing bindings one error per run is a caller who stops reading them.
    """
    return _resolve(team, cartridges_dir, skill_index=skill_index, overlay=overlay, overlay_dir=overlay_dir)[-1][1]


def layers(
    team: str, cartridges_dir: Path | str, *, skill_index: Mapping[str, Sequence[object]]
) -> list[tuple[str, dict[str, object]]]:
    """Resolve `team` and return the resolved-so-far cartridge after each step.

    One entry per layer after its `cartridge.yaml` merges (labelled `base`,
    `local`, the team...), then one entry per fragment after it folds
    (labelled `<layer>/cartridge.d/<file>.yaml`). The last entry equals
    `load(team, cartridges_dir, skill_index=skill_index)` exactly. Raises the
    same `CartridgeError` `load` raises, on the same problems.
    """
    return _resolve(team, cartridges_dir, skill_index=skill_index)


def _main(argv: Sequence[str] | None = None) -> int:
    # `init` is a separate subcommand with its own parser (`_init_main`); every
    # other argv, including none, falls through unchanged to the flat parser below.
    resolved_argv = sys.argv[1:] if argv is None else argv
    if resolved_argv and resolved_argv[0] == "init":
        return _init_main(resolved_argv[1:])
    if list(resolved_argv[:2]) == ["providers", "refresh"]:
        from core import providers_refresh

        return providers_refresh.main(resolved_argv[2:])

    parser = argparse.ArgumentParser(prog="python -m core.cartridge", description=cast("str", __doc__).splitlines()[0])
    parser.add_argument("--team", required=True, help="team cartridge to resolve")
    parser.add_argument(
        "--cartridges-dir",
        default=_DEFAULT_CARTRIDGES_DIR,
        help="directory holding cartridge directories (default: ./cartridges)",
    )
    parser.add_argument(
        "--skills-root",
        action="append",
        default=[],
        metavar="PATH",
        help="plugin root to scan for skill bodies (repeatable)",
    )
    parser.add_argument(
        "--unverified-skills",
        action="store_true",
        help="resolve without checking that bound skills exist; prints a warning, never silent",
    )
    parser.add_argument("--json", action="store_true", help="print the resolved cartridge as JSON")
    args = parser.parse_args(resolved_argv)

    if not args.skills_root and not args.unverified_skills:
        parser.error("pass --skills-root at least once, or --unverified-skills to skip the check explicitly")

    from core.skills import index_from_roots

    index: Mapping[str, Sequence[object]] = index_from_roots(args.skills_root)
    if args.unverified_skills:
        print("warning: skill bindings NOT verified (--unverified-skills)", file=sys.stderr)

        class _Unverified(dict[str, Sequence[object]]):
            def get(self, key: str, default: object = None) -> list[str]:
                return [key]

        index = _Unverified()

    try:
        resolved = load(args.team, args.cartridges_dir, skill_index=index)
    except CartridgeError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(json.dumps(resolved, indent=2, sort_keys=True, default=str) if args.json else resolved["cartridge_sha"])
    return 0


def _example_team_template() -> Mapping[str, str]:
    """Read the package's bundled `cartridges/example-team/` into {relative path: text}."""
    root = _DEFAULT_CARTRIDGES_DIR / "example-team"
    return {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _apply_init_step(step: Mapping[str, str], *, force: bool) -> None:
    """Perform one `init_plan` step; refuse an unforceable conflict by path."""
    op = step["op"]
    if op == "mkdir":
        Path(step["path"]).mkdir(parents=True, exist_ok=True)
    elif op == "symlink":
        path, target = Path(step["path"]), Path(step["target"])
        if path.is_symlink():
            if path.resolve() == target.resolve():
                return
            if not force:
                raise ValueError(f"'{path}' already exists and does not point at '{target}'")
            path.unlink()
        elif path.exists():
            # `--force` replaces a symlink; it never replaces a real directory.
            raise ValueError(f"'{path}' already exists and is not a symlink")
        path.symlink_to(target, target_is_directory=True)
    elif op == "write":
        path = Path(step["path"])
        if path.exists() and not force:
            raise ValueError(f"'{path}' already exists")
        path.write_text(step["text"], encoding="utf-8")
    elif op == "print":
        print(step["text"])
    else:
        raise ValueError(f"unknown step op: {op!r}")


def _init_main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="cartridge init", description="Scaffold a new team cartridge.")
    parser.add_argument("team", help="team slug for the new cartridge")
    parser.add_argument(
        "--cartridges-dir",
        default=Path.cwd() / "cartridges",
        help="directory to create <team> under (default: ./cartridges in the current directory, not the package's)",
    )
    parser.add_argument("--extends", default="local", choices=("base", "local"), help="parent cartridge (default: local)")
    parser.add_argument("--dry-run", action="store_true", help="print the plan; write nothing")
    parser.add_argument("--force", action="store_true", help="replace an existing symlink, or overwrite an existing cartridge.yaml and lose its values and comments")
    args = parser.parse_args(argv)

    try:
        steps = init_plan(
            args.team,
            args.cartridges_dir,
            extends=args.extends,
            package_cartridges_dir=_DEFAULT_CARTRIDGES_DIR,
            template=_example_team_template(),
        )
        if args.dry_run:
            print(render_plan(steps))
            return 0
        # Apply every step that touches the disk first, then say where the
        # cartridge was written, then the profile lines — the README promises
        # that order, and a reader pastes the last two lines into a profile.
        for step in steps:
            if step["op"] != "print":
                _apply_init_step(step, force=args.force)
        print(f"wrote {Path(steps[0]['path']).resolve()}")
        for step in steps:
            if step["op"] == "print":
                _apply_init_step(step, force=args.force)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
