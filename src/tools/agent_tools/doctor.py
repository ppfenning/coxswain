"""Pure core for `agent-tools setup doctor`: judges gathered Facts, never
gathers them. No file reads, no subprocess, no clock — the CLI edge (next
phase) builds a Facts mapping and hands it to `checks`."""

from __future__ import annotations

import json
import os
import posixpath
import re
from collections.abc import Callable, Mapping, Sequence

from agent_tools import records, route, schema, setup_install, store_dialect
from agent_tools.home import Locations
from agent_tools.setup_migrate import cartridge_link_target
from agent_tools.setup_migrate_hosts import ObservedHost, is_migrated
from agent_tools.store_probe import OBJECT_STORE, POSTGRES, ProbeResult

__all__ = ["artifacts_rows", "cartridge_snapshot_row", "checks", "editable_source", "exit_code", "extras_row", "freshness_rows", "home_rows", "lander_unit_row", "lane_host_paths_row", "parquet_line", "render", "running_install_row", "store_rows", "unit_path_entries", "worker_role_rows"]

_MISSING = object()
_SKIPPED = "skipped: no profile"
_NOT_CHECKED = "not checked"
_NEXT_STEP = "next: run `cox setup` to write a profile, or `cox install` to fetch every component"


def _skip(check: str) -> dict:
    return {"check": check, "ok": False, "detail": _SKIPPED}


def _not_checked(check: str) -> dict:
    return {"check": check, "ok": False, "detail": _NOT_CHECKED}


def _git_row(facts: Mapping) -> dict:
    version = facts.get("git_version", _MISSING)
    if version is _MISSING:
        return _not_checked("git")
    if isinstance(version, str) and version:
        return {"check": "git", "ok": True, "detail": version}
    return {"check": "git", "ok": False,
            "detail": "missing: install git (coxswain needs git; gh is needed only for the github forge)"}


def _forge_row(facts: Mapping) -> dict:
    name = facts.get("forge", _MISSING)
    if name is _MISSING:
        return _not_checked("forge")
    if name == "local":
        return {"check": "forge", "ok": True, "detail": "local: plain git, no pull-request host"}
    if name == "github":
        auth = facts.get("gh_auth", _MISSING)
        if auth is _MISSING:
            return _not_checked("forge")
        if auth is True:
            return {"check": "forge", "ok": True, "detail": "github: gh authenticated"}
        return {"check": "forge", "ok": False,
                "detail": "github: gh missing or not logged in (run `gh auth login`), or set forge: local in the profile"}
    if name == "auto":
        auth = facts.get("gh_auth", _MISSING)
        if auth is _MISSING:
            return _not_checked("forge")
        if auth is True:
            return {"check": "forge", "ok": True, "detail": "auto: github-origin repos through gh (authenticated), the rest local"}
        return {"check": "forge", "ok": False,
                "detail": "auto: gh missing or not logged in, so github-origin repos cannot land (run `gh auth login`)"}
    found = facts.get("forge_found", _MISSING)
    if found is _MISSING:
        return _not_checked("forge")
    if found is True:
        return {"check": "forge", "ok": True, "detail": f"{name}: installed"}
    return {"check": "forge", "ok": False, "detail": f"no forge named {name} installed"}


def _profile_row(facts: Mapping) -> tuple[dict, bool, dict | None]:
    """Returns the row, whether the profile itself failed (as opposed to
    simply not having been checked, which is what triggers the cascade), and
    the parsed profile (or None) so later rows can check against what the
    profile actually configures rather than only what got gathered."""
    path = facts.get("profile_path", "<profile>")
    text = facts.get("profile_text", _MISSING)
    if text is _MISSING:
        return _not_checked("profile"), False, None
    if text is None:
        return {"check": "profile", "ok": False, "detail": f"missing: {path}"}, True, None
    try:
        parsed = route.parse_profile(text)
    except route.ProfileError as err:
        return {"check": "profile", "ok": False, "detail": str(err)}, True, None
    return {"check": "profile", "ok": True, "detail": path}, False, parsed


def _unknown_key_rows(text: str | None, parsed: dict | None) -> list[dict]:
    """One passing row flagged `warn` per unknown top-level key. None when the profile did not parse."""
    if parsed is None or text is None:
        return []
    return [
        {"check": "profile", "ok": True, "warn": True, "detail": f"unknown key {key} at line {lineno}"}
        for key, lineno in route.unknown_keys(text)
    ]


def _expected_paths(parsed: Mapping) -> set[str]:
    """The path strings the profile configures: the same keys `paths_exist`
    is meant to carry, per Facts. Used to catch a path the profile names
    that the edge never gathered, not just one it gathered and found missing.

    Contract the edge must honour: `paths_exist` is keyed by the exact string
    the profile carries (e.g. a literal `~/foo`), not a normalised or
    expanded form. `cli.py`'s existing `Path(...).expanduser()` convention
    must not be used to build these keys, or an installed machine whose
    profile uses `~` will show every one of its own paths as "not checked"
    here."""
    singles = (parsed.get(k) for k in ("cartridges_dir", "provider_profile", "harness_dir", "workspace_dir", "umbrella_dir"))
    roots = parsed.get("skills_roots") or []
    return {p for p in (*singles, *roots) if p}


def _paths_rows(facts: Mapping, cascade: bool, parsed: dict | None) -> list[dict]:
    """One row per configured path that is missing or never gathered; a
    single ok row naming the count when every configured path is present."""
    if cascade:
        return [_skip("profile paths")]
    paths = facts.get("paths_exist", _MISSING)
    if paths is _MISSING:
        return [_not_checked("profile paths")]
    if not paths:
        return [{"check": "profile paths", "ok": False, "detail": "no paths were configured to check"}]
    missing = sorted(p for p, exists in paths.items() if not exists)
    if missing:
        return [{"check": "profile paths", "ok": False, "detail": f"missing: {p}"} for p in missing]
    if parsed is not None:
        ungathered = sorted(_expected_paths(parsed) - set(paths))
        if ungathered:
            return [{"check": "profile paths", "ok": False, "detail": f"not checked: {p}"} for p in ungathered]
    return [{"check": "profile paths", "ok": True, "detail": f"{len(paths)} paths present"}]


def _flag_row(check: str, facts: Mapping, key: str, cascade: bool, missing_detail: str) -> dict:
    if cascade:
        return _skip(check)
    val = facts.get(key, _MISSING)
    if val is _MISSING:
        return _not_checked(check)
    return {"check": check, "ok": bool(val), "detail": "ok" if val else missing_detail}


def _harness_venv_row(facts: Mapping, cascade: bool) -> dict:
    """Names the interpreter `install_root.harness_python` chose (`harness_python`): the checkout's one venv on a
    migrated host, the harness checkout's own on an unmigrated one."""
    row = _flag_row("harness venv", facts, "harness_python_exists", cascade, "venv missing")
    path = facts.get("harness_python")
    return {**row, "detail": f"{row['detail']}: {path}"} if path and row["detail"] in ("ok", "venv missing") else row


def _none_ok_row(check: str, facts: Mapping, key: str, cascade: bool) -> dict:
    if cascade:
        return _skip(check)
    val = facts.get(key, _MISSING)
    if val is _MISSING:
        return _not_checked(check)
    if val is None:
        return {"check": check, "ok": True, "detail": "ok"}
    return {"check": check, "ok": False, "detail": str(val)}


def _deprecation_rows(facts: Mapping, cascade: bool) -> list[dict]:
    """One passing `cartridge` row flagged `warn` per deprecation the resolved cartridge names; none when it names none."""
    resolved = None if cascade else facts.get("resolved")
    found = resolved.get("deprecations") if isinstance(resolved, Mapping) else None
    return [{"check": "cartridge", "ok": True, "warn": True, "detail": str(d)} for d in found or ()]


def _overlay_row(facts: Mapping, cascade: bool) -> dict:
    if cascade:
        return _skip("project overlay")
    errors = facts.get("overlay_errors", _MISSING)
    if errors is _MISSING:
        return _not_checked("project overlay")
    if errors is None:
        return {"check": "project overlay", "ok": True, "detail": "no project overlay"}
    if not errors:
        return {"check": "project overlay", "ok": True, "detail": "ok"}
    return {"check": "project overlay", "ok": False, "detail": str(errors[0])}


def _skills_row(facts: Mapping, cascade: bool, parsed: dict | None) -> dict:
    if cascade:
        return _skip("skills")
    counts = facts.get("skill_roots_indexed", _MISSING)
    if counts is _MISSING:
        return _not_checked("skills")
    if not counts:
        return {"check": "skills", "ok": False, "detail": "no skill roots were configured to check"}
    empty = sorted(root for root, n in counts.items() if not n)
    if empty:
        return {"check": "skills", "ok": False, "detail": "0 skills: " + ", ".join(empty)}
    if parsed is not None:
        ungathered = sorted(set(parsed.get("skills_roots") or []) - set(counts))
        if ungathered:
            return {"check": "skills", "ok": False, "detail": "not indexed: " + ", ".join(ungathered)}
    return {"check": "skills", "ok": True, "detail": f"{len(counts)} roots indexed"}


def _provider_row(facts: Mapping, cascade: bool) -> dict:
    if cascade:
        return _skip("provider")
    on_path = facts.get("provider_on_path", _MISSING)
    if on_path is _MISSING:
        return _not_checked("provider")
    # `command` distinguishes three gathered states: an explicit None means
    # the edge tried to read `command:` from the provider profile and could
    # not; `_MISSING` means that fact simply was not gathered, which is not
    # the same claim and must not be reported as "unreadable".
    command = facts.get("provider_command", _MISSING)
    if command is None:
        return {"check": "provider", "ok": False, "detail": "provider command unreadable from provider profile"}
    display_command = command if command is not _MISSING else "<command>"
    if on_path is None:
        return {"check": "provider", "ok": False, "detail": f"provider on PATH unknown: {display_command}"}
    if not on_path:
        return {"check": "provider", "ok": False, "detail": f"not on PATH: {display_command}"}
    if facts.get("provider_routes_error"):
        return {"check": "provider", "ok": False, "detail": facts["provider_routes_error"]}
    routed = facts.get("provider_routed_on_path") or {}
    missing = [other for other, present in routed.items() if not present]
    if missing:
        return {"check": "provider", "ok": False, "detail": f"not on PATH: {', '.join(missing)}"}
    version = facts.get("provider_version") or display_command
    return {"check": "provider", "ok": True, "detail": f"{version}; also on PATH: {', '.join(routed)}" if routed else version}


def _claude_token_row(facts: Mapping) -> dict:
    token = facts.get("claude_token", _MISSING)
    if token is _MISSING:
        # Passes on purpose: doctor stays green until the wiring task gathers the fact.
        return {"check": "claude token", "ok": True, "detail": _NOT_CHECKED}
    path, mode = token["path"], token["mode"]
    if token.get("source"):
        return {"check": "claude token", "ok": True, "detail": f"token from {token['source']} in the environment"}
    if not token["present"]:
        return {"check": "claude token", "ok": False, "detail": f"no token file at {path}; run cox setup token"}
    if token["empty"]:
        return {"check": "claude token", "ok": False, "detail": f"token file at {path} is empty; run cox setup token"}
    if mode is not None and mode & 0o077:
        return {"check": "claude token", "ok": False,
                "detail": f"token file at {path} has mode {mode & 0o777:o}; it must be 600"}
    return {"check": "claude token", "ok": True, "detail": f"token file at {path}"}


def _proxy_row(facts: Mapping) -> dict:
    """The provider proxy as this host's last beat stored it. No record means no proxy is configured: the row passes,
    since the doctor never probes. A record that is unreachable, not enrolled, or holds an invalid account login fails.
    Every detail ends "as of last beat": it is the stored record, which can be older than the proxy's state now."""
    record = facts.get("proxy")
    if not isinstance(record, Mapping):
        return {"check": "proxy", "ok": True, "detail": "skipped: no proxy configured"}
    stored = " (as of last beat)"
    if not record.get("reachable"):
        error = record.get("error")
        return {"check": "proxy", "ok": False, "detail": (f"proxy unreachable: {error}" if error else "proxy unreachable") + stored}
    if not record.get("enrolled"):
        return {"check": "proxy", "ok": False, "detail": "host not enrolled with the proxy" + stored}
    accounts = [a for a in record.get("accounts") or [] if isinstance(a, Mapping)]
    invalid = [f"{a.get('id')}: {a.get('reason') or 'no reason given'}" for a in accounts if a.get("login_valid") is not True]
    if invalid:
        return {"check": "proxy", "ok": False, "detail": "invalid login: " + "; ".join(invalid) + stored}
    return {"check": "proxy", "ok": True, "detail": f"reachable, enrolled, {len(accounts)} accounts valid{stored}"}


_TOOLS_PLUGIN_GROUPS = ("sources", "forges", "trackers")
_HARNESS_PLUGIN_GROUPS = ("system_one", "runners")


def _plugin_parts(found: Mapping | None, groups: tuple) -> list[str]:
    """One `group: a, b` part per group: `none` when empty, `not checked` when
    the whole fact is absent. Keys in `found` carry the `coxswain.` prefix."""
    return [
        f"{g}: not checked" if found is None
        else f"{g}: " + (", ".join(found.get(f"coxswain.{g}") or ()) or "none")
        for g in groups
    ]


def _plugins_row(facts: Mapping) -> dict:
    """Informs, never judges: always ok, and never skipped by a profile failure."""
    parts = [
        *_plugin_parts(facts.get("plugins_tools"), _TOOLS_PLUGIN_GROUPS),
        *_plugin_parts(facts.get("plugins_harness"), _HARNESS_PLUGIN_GROUPS),
    ]
    return {"check": "plugins", "ok": True, "detail": "; ".join(parts)}


_NO_POSTGRES = (
    "no Postgres store is configured, and the local sqlite store is retired; run cox setup store --store shared "
    "(then cox setup store switch shared to carry an old local store over)"
)


def _store_row(facts: Mapping, cascade: bool) -> dict:
    if cascade:
        return _skip("store")
    store = facts.get("store", _MISSING)
    if store is _MISSING:
        return _not_checked("store")
    if store.get("kind") == "sqlite" and os.environ.get("COXSWAIN_STORE_DOUBLE") != "sqlite":  # the suites' stand-in is a store
        # The one store is Postgres. A machine with no store yet, or an old local one, is awaiting setup: a warning.
        return {"check": "store", "ok": True, "warn": True, "detail": _NO_POSTGRES}
    if store.get("reachable"):
        return {"check": "store", "ok": True, "detail": f"{store.get('kind')}, {store.get('runs')} runs"}
    if store.get("fresh"):
        return {"check": "store", "ok": True, "detail": f"{store.get('kind')}, no runs yet (the first run creates it)"}
    return {"check": "store", "ok": False, "detail": store.get("error") or "the store did not answer"}


def _workspace_row(facts: Mapping, cascade: bool) -> dict:
    if cascade:
        return _skip("workspace")
    dirs = facts.get("workspace_dirs", _MISSING)
    if dirs is _MISSING:
        return _not_checked("workspace")
    if not dirs:
        return {"check": "workspace", "ok": False, "detail": "no workspace dirs were configured to check"}
    missing = sorted(d for d, exists in dirs.items() if not exists)
    if missing:
        return {"check": "workspace", "ok": False, "detail": "missing: " + ", ".join(missing)}
    return {"check": "workspace", "ok": True, "detail": f"{len(dirs)} dirs present"}


def _schema_row(facts: Mapping, cascade: bool) -> dict:
    if cascade:
        return _skip("schema")
    state, detail = schema.status(facts.get("schema_versions", {}))
    return {"check": "schema", "ok": state == "ok", "detail": detail}


def _cast_row(facts: Mapping, cascade: bool) -> dict:
    """A `cast_seats` fact absent from `facts` passes rather than fails,
    unlike every row above it: the edge that gathers it is not yet wired,
    and every real invocation today omits it."""
    if cascade:
        return _skip("cast")
    seats = facts.get("cast_seats", _MISSING)
    if seats is _MISSING:
        return {"check": "cast", "ok": True, "detail": "not gathered"}
    if not seats:
        return {"check": "cast", "ok": True, "detail": "0 seats"}
    missing = sorted(seat for seat, s in seats.items() if s.get("enabled", True) and not s.get("installed"))
    if missing:
        return {"check": "cast", "ok": False, "detail": "missing: " + ", ".join(missing)}
    present = sorted(seat for seat, s in seats.items() if not s.get("enabled", True) and s.get("installed"))
    if present:
        return {"check": "cast", "ok": False, "detail": "present: " + ", ".join(present)}
    return {"check": "cast", "ok": True, "detail": f"{len(seats)} seats"}


_UNIT_PATH_LINE = "Environment=PATH="
_UNIT_TOOLS = ("cox", "claude", "uv", "pytest")


def unit_path_entries(path: str) -> list[str]:
    """The `:`-split entries of an effective PATH value."""
    return path.split(":")


def _unit_path_row(facts: Mapping) -> dict:
    """Independent of the profile, so it never cascades. `chair_unit_text` says whether the unit is installed;
    `chair_unit_path` is the `chair_unit.PathObservation` (or None) across the unit and its drop-ins.
    systemd does not expand `~`, so a non-absolute entry fails."""
    text = facts.get("chair_unit_text", _MISSING)
    if text is _MISSING:
        return {"check": "chair unit PATH", "ok": True, "detail": "not gathered"}
    if text is None:
        return {"check": "chair unit PATH", "ok": True, "detail": "not installed"}
    observed = facts.get("chair_unit_path")
    if observed is None:
        return {"check": "chair unit PATH", "ok": False,
                "detail": f"no {_UNIT_PATH_LINE} line in the unit or any drop-in (both checked)"}
    entries = unit_path_entries(observed.path)
    origin = f" (from {observed.source})"
    relative = [entry for entry in entries if not entry.startswith("/")]
    if relative:
        return {"check": "chair unit PATH", "ok": False,
                "detail": "not an absolute entry (systemd does not expand `~`): "
                + ", ".join(repr(e) for e in relative) + origin}
    tools = facts.get("chair_unit_tools") or {}
    missing = [name for name in _UNIT_TOOLS if not any(name in tools.get(entry, ()) for entry in entries)]
    if missing:
        return {"check": "chair unit PATH", "ok": False,
                "detail": "not found on the unit PATH: " + ", ".join(missing) + origin}
    return {"check": "chair unit PATH", "ok": True, "detail": f"{len(entries)} entries{origin}"}


_LANDER_UNIT = "lander unit"
_LANDER_UNIT_FILES = {"linux": "coxswain-lander.service", "darwin": "coxswain-lander.plist"}


def lander_unit_row(facts: Mapping) -> dict:
    """Advisory check for the lander's service file on the configured platform. Independent of the profile, so it never
    cascades, and passes as `"not gathered"` when `facts` omits `"lander_unit"`. Fails only when the other platform's
    file exists alone and does nothing here."""
    info = facts.get("lander_unit", _MISSING)
    if info is _MISSING or not isinstance(info, Mapping):
        return {"check": _LANDER_UNIT, "ok": True, "detail": "not gathered"}
    platform = "darwin" if info.get("platform") == "darwin" else "linux"
    other = "linux" if platform == "darwin" else "darwin"
    own_file, other_file = _LANDER_UNIT_FILES[platform], _LANDER_UNIT_FILES[other]
    if info.get("own_exists"):
        return {"check": _LANDER_UNIT, "ok": True, "detail": f"{own_file} installed"}
    if info.get("other_exists"):
        return {
            "check": _LANDER_UNIT,
            "ok": False,
            "detail": f"{other_file} does nothing on {platform}; run cox lander service --install",
        }
    return {"check": _LANDER_UNIT, "ok": True, "detail": "not installed"}


def checks(facts: Mapping) -> list[dict]:
    """Judge a Facts mapping. Returns rows `{"check", "ok", "detail"}` in a
    fixed check order: git, forge, profile, profile paths, harness venv, core
    importable, cartridge (and one warn row per cartridge deprecation), project overlay, skills, provider, claude token,
    proxy, plugins, store, workspace, schema, cast, chair unit PATH, lander unit. A fact that was never gathered fails as
    "not checked", except `cast`, `claude token`, `proxy`, `chair unit PATH` and `lander unit`, which pass when
    ungathered; a profile that fails to parse fails every row after it as "skipped: no profile"; an empty collection
    where paths, skill roots or workspace dirs belong fails naming that nothing was configured to check, rather than
    passing vacuously."""
    profile_row, cascade, parsed = _profile_row(facts)
    return [
        _git_row(facts),
        _forge_row(facts),
        profile_row,
        *_unknown_key_rows(facts.get("profile_text"), parsed),
        *_paths_rows(facts, cascade, parsed),
        _harness_venv_row(facts, cascade),
        _none_ok_row("core importable", facts, "core_import", cascade),
        _none_ok_row("cartridge", facts, "cartridge_load", cascade),
        *_deprecation_rows(facts, cascade),
        _overlay_row(facts, cascade),
        _skills_row(facts, cascade, parsed),
        _provider_row(facts, cascade),
        _claude_token_row(facts),
        _proxy_row(facts),
        _plugins_row(facts),
        _store_row(facts, cascade),
        _workspace_row(facts, cascade),
        _schema_row(facts, cascade),
        _cast_row(facts, cascade),
        _unit_path_row(facts),
        lander_unit_row(facts),
    ]


_FRESHNESS_CHECK = "model freshness"
_FRESHNESS_SKIPPED = "skipped: cartridges core too old for the model freshness check"


def _warn_row(detail: str) -> dict:
    return {"check": _FRESHNESS_CHECK, "ok": True, "warn": True, "detail": detail}


def freshness_rows(
    profile: Mapping,
    catalog: Mapping,
    vendor_ids: list[str] | None,
    freshness_fn: Callable[..., list[str]] | None,
) -> list[dict]:
    """Warning rows keep `ok` True so `exit_code` ignores them; a None `freshness_fn` gives one skip row."""
    if freshness_fn is None:
        return [_warn_row(_FRESHNESS_SKIPPED)]
    lines = freshness_fn(profile, catalog) if vendor_ids is None else freshness_fn(profile, catalog, vendor_ids)
    return [_warn_row(line) for line in lines]


_MARKETPLACE = setup_install.MARKETPLACE


def _home_root_row(locations: Locations, root_exists: bool, root_writable: bool) -> dict:
    root = locations.home
    if not root_exists:
        return {"check": "home root", "ok": False, "detail": f"{root} does not exist; run `cox setup install` to create it"}
    if not root_writable:
        return {"check": "home root", "ok": False, "detail": f"{root} exists but is not writable by this user"}
    return {"check": "home root", "ok": True, "detail": f"{root} exists and is writable"}


_NO_CLAUDE = "not checked: claude is not on PATH"
_NOT_MIGRATED = "not migrated: run cox setup migrate"


def _unmigrated_row(row: dict) -> dict:
    """On a machine not yet migrated a failing home row is expected, so it warns instead: a release that adds the home
    must not fail the doctor of every install made before it."""
    return row if row["ok"] else _home_warn_row(row["check"], f"{_NOT_MIGRATED}; {row['detail']}")


def _home_warn_row(check: str, detail: str) -> dict:
    """Not checked is not failed: `ok` stays True so `exit_code` ignores the row."""
    return {"check": check, "ok": True, "warn": True, "detail": detail}


RUNNING_INSTALL = "running install"


def editable_source(direct_url_text: str | None) -> str | None:
    """The checkout an editable install points at, from its dist-info `direct_url.json` text (PEP 610), without
    file://; None for a missing or unreadable record, or an install that is not editable."""
    try:
        record = json.loads(direct_url_text or "")
    except ValueError:
        return None
    if not isinstance(record, dict) or not (record.get("dir_info") or {}).get("editable"):
        return None
    url = record.get("url")
    return url.removeprefix("file://") if isinstance(url, str) else None


def running_install_row(checkout: str, interpreter: str, source: str | None) -> dict:
    """Whether the interpreter running `cox` imports coxswain from the install checkout. Advisory: a person may run the
    doctor from a development venv, so this never rolls an upgrade back; `install bins` is the required row for the
    venv and the tool the units run. One editable install pointing at another checkout is what made a lane's child
    interpreters import that checkout's `harness` (docs/hardening.md H1)."""
    if source is None:
        return {"check": RUNNING_INSTALL, "ok": True, "detail": f"{interpreter}: not an editable install"}
    if posixpath.normpath(source) == posixpath.normpath(checkout):
        return {"check": RUNNING_INSTALL, "ok": True, "detail": f"{interpreter}: editable from the install checkout"}
    return _home_warn_row(
        RUNNING_INSTALL,
        f"{interpreter} imports coxswain editable from {source}, outside the install checkout {checkout}: anything run"
        " with it imports that checkout's code; reinstall it from the install checkout (`cox setup install`)",
    )


EXTRAS = "extras"
# The module each extra `cox` needs brings, by extra (`setup_install.TOOL_EXTRAS`).
EXTRA_MODULES = (("postgres", "psycopg"), ("parquet", "pyarrow"))


def extras_row(interpreter: str, missing: Sequence[str]) -> dict:
    """Whether the interpreter running `cox` has the extras it needs: the store's driver and the Parquet reader.
    Advisory, so it never rolls an upgrade back by itself; a store it cannot open already fails the `store` row. It
    names each missing extra and the one command that installs them."""
    if not missing:
        return {"check": EXTRAS, "ok": True, "detail": f"{interpreter}: {', '.join(e for e, _ in EXTRA_MODULES)}"}
    return _home_warn_row(
        EXTRAS,
        f"{interpreter} lacks the {', '.join(missing)} extra(s): `cox` cannot open the store or read Parquet traces"
        " without them; run `cox setup install`, which installs the tool with them",
    )


_DASH_BUILD = "dash build"


def dash_build_row(dev_install: bool, dash_present: bool, toolchain_found: bool) -> dict:
    """A missing toolchain warns, never fails: `ok` stays True so `exit_code` ignores the row."""
    if not dev_install or not dash_present:
        return {"check": _DASH_BUILD, "ok": True, "detail": "nothing to build"}
    if toolchain_found:
        return {"check": _DASH_BUILD, "ok": True, "detail": "Rust toolchain found"}
    return _home_warn_row(
        _DASH_BUILD,
        "Rust toolchain is missing; towpath cannot be built from the checkout; the release binary stays in use",
    )


_WORKER_UNIT = "worker unit"


def this_host_row(rows: list[dict], hostname: str) -> dict | None:
    """This machine's hosts row, or None. A row matches by its exact name first, else by name ignoring case and any
    domain (`host-a` and `host-a.local`). Two or more such rows with none exact are ambiguous, so none is chosen."""
    short = hostname.split(".")[0].lower()
    named = [r for r in rows if str(r.get("name")).split(".")[0].lower() == short]
    exact = [r for r in named if str(r.get("name")) == hostname]
    return exact[0] if exact else (named[0] if len(named) == 1 else None)


def this_host_inputs(rows: list[dict], hostname: str) -> tuple[bool, int]:
    """(active, capacity) of this machine's hosts row; (False, 0) when none, a null or non-numeric capacity is 0.
    The row is `this_host_row`'s, so an ambiguous match gives (False, 0)."""
    mine = this_host_row(rows, hostname)
    if mine is None:
        return False, 0
    try:
        capacity = int(mine["capacity"]) if mine.get("capacity") is not None else 0
    except (TypeError, ValueError):
        capacity = 0
    return mine.get("state") == "active", capacity


def worker_unit_row(hosts_row_active: bool, capacity: int, unit_present: bool) -> dict:
    """Warns only for an active hosts row with capacity and no worker unit; `ok` stays True so `exit_code` ignores it."""
    if not hosts_row_active or capacity <= 0:
        return {"check": _WORKER_UNIT, "ok": True, "detail": "no active hosts row with capacity"}
    if unit_present:
        return {"check": _WORKER_UNIT, "ok": True, "detail": "worker unit installed"}
    return _home_warn_row(
        _WORKER_UNIT,
        "no worker unit is installed, so nothing claims queued phases here after a logout, reboot or crash; "
        "run cox worker service --install",
    )


_STEWARD = "steward"


def steward_row(asked_for: bool) -> dict:
    """Informational: `ok` is True in both states, so `exit_code` ignores the row. The steward never runs."""
    if asked_for:
        return {"check": _STEWARD, "ok": True, "detail": "retired; chair.steward is set and ignored (the lander lands: cox lander run)"}
    return {"check": _STEWARD, "ok": True, "detail": "retired; the lander merges phases and lands initiatives (cox lander run)"}


def _marketplace_registered_row(listing: Mapping[str, str] | None) -> dict:
    """`listing` maps marketplace name to source text from `claude plugin marketplace list`; None when claude is absent."""
    if listing is None:
        return _home_warn_row("marketplace registered", _NO_CLAUDE)
    if _MARKETPLACE in listing:
        return {"check": "marketplace registered", "ok": True, "detail": f"{_MARKETPLACE} is listed"}
    # The plugins step of `cox setup install` is optional and provider-specific (`--plugins`), so an install without it
    # is not broken: the row warns. A marketplace registered at the wrong path still fails, on "marketplace location".
    return _home_warn_row(
        "marketplace registered", f"{_MARKETPLACE} is not in the claude marketplace list; run `cox setup install --plugins`")


def _marketplace_location_row(locations: Locations, listing: Mapping[str, str] | None, in_project: bool) -> dict:
    """Text compare against the checkout's `src/cartridges` under the resolved installs folder; no link is followed."""
    if listing is None:
        return _home_warn_row("marketplace location", _NO_CLAUDE)
    source = listing.get(_MARKETPLACE)
    if source is None:
        return _home_warn_row("marketplace location", f"no {_MARKETPLACE} entry to compare with the home")
    expected = setup_install.layout(locations.installs).cartridges
    if source == expected:
        return {"check": "marketplace location", "ok": True, "detail": f"{source} equals the checkout under the home"}
    where = "inside a user project folder" if in_project else "not the checkout under the home"
    return {"check": "marketplace location", "ok": False, "detail": f"{source} is {where}; expected {expected}"}


def _legacy_layout_row(legacy_path: str | None) -> dict:
    """A warn row keeps `ok` True so `exit_code` ignores it; `legacy_path` is a component checkout still in use."""
    if legacy_path is None:
        return {"check": "old layout", "ok": True, "detail": "no old-layout checkout found"}
    return {"check": "old layout", "ok": True, "warn": True,
            "detail": f"old layout still present at {legacy_path}; run `cox setup migrate` to retire it"}


def _expand_tilde(path: str, user_home: str) -> str:
    return user_home + path[1:] if path == "~" or path.startswith("~/") else path


def _home_paths_row(
    locations: Locations,
    skills_roots: Sequence[str],
    provider_profile: str,
    harness_dir: str,
    user_home: str,
    workspace_dir: str = "",
) -> dict:
    """Every path, tilde expanded against `user_home`, must sit under `<home>/`; text compare only.
    The provider profile may also sit under `workspace_dir`, which is never moved; empty adds nothing."""
    prefix = f"{locations.home}/"
    profile_prefixes = (prefix, *([f"{_expand_tilde(workspace_dir, user_home)}/"] if workspace_dir else []))
    offender = next(
        (
            p
            for p, allowed in (
                *((s, (prefix,)) for s in skills_roots),
                (provider_profile, profile_prefixes),
                (harness_dir, (prefix,)),
            )
            if not _expand_tilde(p, user_home).startswith(allowed)
        ),
        None,
    )
    if offender is None:
        return {
            "check": "home paths",
            "ok": True,
            "detail": f"skills roots, provider profile and harness dir sit under {locations.home}",
        }
    return {"check": "home paths", "ok": False, "detail": f"{offender} is not under {locations.home}"}


def _home_recorded_row(locations: Locations, home_record: str | None) -> dict:
    if home_record == locations.home:
        return {"check": "home recorded", "ok": True, "detail": f"home record equals {locations.home}"}
    seen = "absent" if home_record is None else home_record
    return {"check": "home recorded", "ok": False, "detail": f"home record is {seen}; expected {locations.home}"}


def _cartridge_links_row(locations: Locations, links: Mapping[str, str]) -> dict:
    """Text compare of each base and local link target with `cartridge_link_target`; no link is followed."""
    if not links:
        # The cartridge loader reads base and local from the checkout's own src/cartridges/cartridges when the
        # cartridges_dir lacks them (2026.10.2), so a workspace needs no links at all.
        return {
            "check": "cartridge links",
            "ok": True,
            "detail": "no base or local links; the checkout's shipped base and local are read",
        }
    stale = [
        f"{path} -> {target}; expected {expected}"
        for path, target in sorted(links.items())
        if target
        not in (
            (expected := cartridge_link_target(path, locations)),
            posixpath.join(setup_install.layout(locations.installs).cartridges, "cartridges", posixpath.basename(path)),
        )
    ]
    if stale:
        return {"check": "cartridge links", "ok": False, "detail": "; ".join(stale)}
    return {
        "check": "cartridge links",
        "ok": True,
        "detail": f"{len(links)} links reach their subfolder of the checkout under the home",
    }


# Both editable installs come from the one checkout: the venv's `coxswain` and the `coxswain` uv tool.
_INSTALL_BIN_SOURCES = ("venv", "tool receipt")


def install_bins_row(locations: Locations, sources: Mapping[str, str | None]) -> dict:
    """Each source must equal the checkout under `locations.installs`; None or an absent key is missing."""
    checkout = setup_install.layout(locations.installs).checkout
    expected = dict.fromkeys(_INSTALL_BIN_SOURCES, checkout)
    missing = [name for name in expected if sources.get(name) is None]
    stale = [
        f"{name} -> {sources[name]}; expected {path}"
        for name, path in expected.items()
        if sources.get(name) not in (None, path)
    ]
    problems = [*([f"missing {', '.join(missing)}"] if missing else []), *stale]
    if problems:
        return {"check": "install bins", "ok": False, "detail": "; ".join(problems)}
    return {"check": "install bins", "ok": True, "detail": f"the venv and the cox tool are editable from {checkout}"}


def home_rows(
    locations: Locations,
    listing: Mapping[str, str] | None,
    root_exists: bool,
    root_writable: bool,
    legacy_path: str | None,
    in_project: bool,
    cartridge_links: Mapping[str, str] | None = None,
    install_bins: Mapping[str, str | None] | None = None,
    *,
    home_record: str | None = None,
    skills_roots: Sequence[str] = (),
    provider_profile: str = "",
    harness_dir: str = "",
    user_home: str = "",
    workspace_dir: str = "",
) -> list[dict]:
    """Rows for the coxswain home: home root, marketplace registered, marketplace location, old layout,
    home paths, home recorded, cartridge links, and install bins when `install_bins` was gathered.
    `cartridge_links` maps link path to lexical target; its row is omitted when None unless the machine is unmigrated.
    `home_record` is the record text, None when absent: an unmigrated machine warns on old layout,
    home paths, home recorded and cartridge links. `user_home` expands a leading `~` in the path inputs.
    `workspace_dir` is the profile's workspace folder, where a provider profile may also sit.
    The edge gathers every input; nothing here reads the filesystem, environment or clock."""
    root = [
        _home_root_row(locations, root_exists, root_writable),
        _marketplace_registered_row(listing),
        _marketplace_location_row(locations, listing, in_project),
    ]
    bins = [] if install_bins is None else [install_bins_row(locations, install_bins)]
    if home_record is None:
        unmigrated = ("old layout", "home paths", "home recorded", "cartridge links")
        return [
            *(_unmigrated_row(row) for row in root),
            *(_home_warn_row(check, _NOT_MIGRATED) for check in unmigrated),
            *(_unmigrated_row(row) for row in bins),
        ]
    return [
        *root,
        _legacy_layout_row(legacy_path),
        _home_paths_row(locations, skills_roots, provider_profile, harness_dir, user_home, workspace_dir),
        _home_recorded_row(locations, home_record),
        *([] if cartridge_links is None else [_cartridge_links_row(locations, cartridge_links)]),
        *bins,
    ]


def _host_findings(host: ObservedHost) -> list[str]:
    return [
        *([f"{host.name} has no beat row"] if host.source == "fallback" else []),
        *(
            []
            if is_migrated(host)
            else [f"{host.name} reports checkouts outside the monorepo checkout; run cox setup migrate --apply on it"]
        ),
        *(
            [
                f"{host.name}: lane_hosts workspace_dir {host.profile_workspace_dir}, host reports "
                f"{host.workspace_dir}; run cox setup migrate --apply --hosts"
            ]
            if host.profile_workspace_dir and host.profile_workspace_dir != host.workspace_dir
            else []
        ),
    ]


def lane_host_paths_row(hosts: Sequence[ObservedHost]) -> dict:
    """Warn-only: a lane host off the monorepo checkout is advice, never a failure."""
    check = "lane host paths"
    if not hosts:
        return {"check": check, "ok": True, "detail": "no lane hosts"}
    findings = [f for host in hosts for f in _host_findings(host)]
    if findings:
        return {"check": check, "ok": True, "warn": True, "detail": "; ".join(findings)}
    return {"check": check, "ok": True, "detail": f"{len(hosts)} hosts on the monorepo checkout"}


def cartridge_snapshot_row(
    snapshots: Mapping[str, Mapping[str, str | None]], latest: str | None, chair: str | None = None,
) -> dict:
    """Warn-only: a host whose built cartridges (`on_disk`) or whose own workspace copy (`local`) are stale against the
    chair's last published `latest`. A host that has not built with a snapshot yet is not stale, and nor is a copy
    that matches the chair host's own (`chair`, by host name): the chair publishes its copy only when it queues a
    phase, so that copy is waiting for the next queue, and the row says so without warning. A host with no workspace
    copy recorded is not warned about its copy."""
    check = "lane host cartridges"
    if latest is None:
        return {"check": check, "ok": True, "detail": "the chair has published no cartridge snapshot to compare against"}
    pending = (snapshots.get(chair) or {}).get("local") if chair is not None else None
    built = [
        f"{name} holds cartridges {str(held['on_disk'])[:12]}, the chair's latest published are {latest[:12]}"
        for name, held in sorted(snapshots.items())
        if held.get("on_disk") not in (None, latest)
    ]
    own = [
        f"{name}'s own workspace cartridges are {str(held['local'])[:12]}, the chair's latest published are {latest[:12]}"
        for name, held in sorted(snapshots.items())
        if held.get("local") not in (None, latest, pending)
    ]
    notes = [f"{name} has not built with a snapshot yet" for name, held in sorted(snapshots.items()) if held.get("on_disk") is None]
    if pending not in (None, latest):
        notes.append(f"the chair's own cartridges ({str(pending)[:12]}) are not published yet: the next queued phase publishes them")
    findings = [*built, *own]
    if findings:
        return {"check": check, "ok": True, "warn": True, "detail": "; ".join([*findings, *notes])}
    return {"check": check, "ok": True, "detail": "; ".join([f"{len(snapshots)} hosts hold the chair's latest published cartridges", *notes])}


_STORE_CHECK = "shared store"


def _shared_row(ok: bool, detail: str, check: str = _STORE_CHECK, warn: bool = False) -> dict:
    row = {"check": check, "ok": ok, "detail": detail}
    return {**row, "warn": True} if warn else row


_HOST = re.compile(r"[A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\]")
_BUCKET = re.compile(r"[A-Za-z0-9._-]+")
_DSN_KEY = re.compile(r"(^|\s)(host|hostaddr|dbname|user|password|port|sslmode)=")
_REQUIRED_PROBES = (POSTGRES, OBJECT_STORE)


def _authority(url: str) -> str:
    """Text after the last `@`, so a `/` inside a password cannot end the userinfo early, up to the path."""
    return re.split(r"[/?#]", url.partition("://")[2].rpartition("@")[2], maxsplit=1)[0]


def _host_of(url: str) -> str:
    """The bare host, or "" unless it is a plain hostname or IP literal."""
    authority = _authority(url)
    host = authority.partition("]")[0] + "]" if authority.startswith("[") else authority.partition(":")[0]
    return host if _HOST.fullmatch(host) else ""


def _traces_phrase(traces_url: str) -> str:
    if not traces_url.lower().startswith("s3://"):
        return "traces are local files"
    bucket = _authority(traces_url)
    return f"traces bucket {bucket if _BUCKET.fullmatch(bucket) else 'unnamed'}"


def _is_dsn(url: str) -> bool:
    return "://" not in url and _DSN_KEY.search(url) is not None


def store_rows(mode: str, store_url: str, traces_url: str, probe_results: list[ProbeResult]) -> list[dict]:
    """Rows for the chosen store. Warnings keep `ok` True. A row never holds a URL, user, password or key."""
    if _is_dsn(store_url):
        return [_shared_row(False, "the storage setting is a connection string, not a URL; use a postgres URL")]
    try:
        shared_url = store_dialect.is_postgres(store_url)
    except ValueError:
        return [_shared_row(False, "the storage URL could not be parsed; check its format")]
    if mode == "files":
        if shared_url:
            return [_shared_row(True, "the profile points at a shared store while the setting says files", warn=True)]
        return [_shared_row(True, "the setting says files, which is retired; run cox setup store --store shared", warn=True)]
    if mode == "shared":
        if not shared_url:
            return [_shared_row(True, "the setting says shared while the profile still points at local files", warn=True)]
        seen = {r.component for r in probe_results}
        problems = [_shared_row(False, r.detail, check=f"{_STORE_CHECK} {r.component}") for r in probe_results if not r.ok]
        unprobed = [_shared_row(False, _NOT_CHECKED, check=f"{_STORE_CHECK} {c}") for c in _REQUIRED_PROBES if c not in seen]
        if problems or unprobed:
            return problems + unprobed
        host = _host_of(store_url) or "unnamed"
        return [_shared_row(True, f"shared store reachable: postgres host {host}, {_traces_phrase(traces_url)}")]
    return [_shared_row(False, "the store setting is neither files nor shared; set it to one of those")]


ARTIFACTS_CHECK = "artifacts root"
_ARTIFACTS_FIX = "check artifacts_url and, for s3://, the object_store block and its key variables"


def _artifacts_place(url: str) -> str:
    if url.lower().startswith("s3://"):
        bucket = _authority(url)
        return f"s3 bucket {bucket if _BUCKET.fullmatch(bucket) else 'unnamed'}"
    return "local folder" if "://" not in url or url.lower().startswith("file://") else "plugin root"


def artifacts_rows(url: str | None, bad_url: str | None, failed: tuple[str, str] | None) -> list[dict]:
    """The "artifacts root" row, on a machine whose provider profile sets `artifacts_url`; none on any other. `bad_url`
    is why the URL was refused, and `failed` is `harness.artifacts.probe`'s `(stage, what)`: the write, the read back
    or the remove of a probe object that failed. A row names the bucket of an s3 root and never the rest of a URL."""
    if not url:
        return []
    if bad_url is not None:
        return [_shared_row(False, f"artifacts_url is refused: {bad_url}", check=ARTIFACTS_CHECK)]
    where = _artifacts_place(url)
    if failed is not None:
        stage, what = failed
        return [_shared_row(False, f"{where}: the probe object's {stage} failed ({what}); {_ARTIFACTS_FIX}",
                            check=ARTIFACTS_CHECK)]
    return [_shared_row(True, f"{where}: a probe object was written, read back and removed", check=ARTIFACTS_CHECK)]


NOTIFY_QUEUE_CHECK = "store notify queue"
# Migration 0021's triggers notify on every write to a watched table. A listener that never drains holds the server's
# notification queue back, and once it is full every writer to a watched table fails at commit (SQLSTATE 54000). Half
# full is far past anything a draining listener leaves (it takes every notification on each wake), so it fails here.
NOTIFY_QUEUE_LIMIT = 0.5


def notify_queue_rows(postgres: bool, usage: float | None, error: str | None, limit: float = NOTIFY_QUEUE_LIMIT) -> list[dict]:
    """The "store notify queue" row from `pg_notification_queue_usage()` (0 to 1): ok at or under `limit`, a failure
    above it, and a failure naming `error` when it could not be read. None on a store that is not Postgres."""
    if not postgres:
        return []
    if error is not None or usage is None:
        return [_shared_row(False, f"cannot read pg_notification_queue_usage(): {error or 'no answer'}", check=NOTIFY_QUEUE_CHECK)]
    detail = f"{usage:.1%} of the notification queue in use"
    if usage > limit:
        return [_shared_row(False, f"{detail}, over {limit:.0%}: a session is listening on cox_store without draining "
                                   "it, and a full queue fails every write to a watched table; find it in pg_stat_activity "
                                   "(state 'idle in transaction', or a LISTEN that never reads) and end it",
                            check=NOTIFY_QUEUE_CHECK)]
    return [_shared_row(True, detail, check=NOTIFY_QUEUE_CHECK)]


WORKER_ROLE_CHECK = "worker store role"


def worker_role_rows(role_set: bool, password_set: bool, postgres: bool, verdict: tuple[bool, str] | None,
                     error: str | None) -> list[dict]:
    """The "worker store role" row, on a machine whose units' env file names a worker role (`cox setup store
    worker-role`); none on any other. `verdict` is `store_roles.probe_verdict` of the probes run as that role, or
    `error` why they could not run. A row never holds the role's password or the store's URL."""
    if not role_set and not password_set:
        return []
    if not (role_set and password_set):
        return [_shared_row(False, "the units' env file names a worker role or its password, not both; run cox setup "
                                   "store worker-role again", check=WORKER_ROLE_CHECK)]
    if not postgres:
        return [_shared_row(False, "a worker role needs the shared Postgres store, and the profile names none",
                            check=WORKER_ROLE_CHECK)]
    if error is not None or verdict is None:
        return [_shared_row(False, f"cannot use the role: {error or 'no probe ran'}", check=WORKER_ROLE_CHECK)]
    return [_shared_row(verdict[0], verdict[1], check=WORKER_ROLE_CHECK)]


def exit_code(rows: list[dict]) -> int:
    """0 when every row is ok, else 1."""
    return 0 if all(row["ok"] for row in rows) else 1


UNITS_START_CHECK = "units start"

# Rows an upgrade needs: the profile and the workspace it names, the harness venv, the core import probe, the install
# bins the upgrade reinstalled, the unit PATH, the store and its schema (a pending migration is a required failure),
# and the units the upgrade restarted. `checks` labels the store "store"; `store_rows` labels a reachable or
# misconfigured one "shared store" and a failed or unprobed component "shared store <component>". `units_start_row`
# is added by the edge upgrade, which knows which units it restarted. Every other row (the token file, plugins, skills,
# the provider, freshness, logs) is advisory: it never rolls an upgrade back.
UPGRADE_REQUIRED_CHECKS = frozenset(
    {"profile", "workspace", "harness venv", "core importable", "install bins", "chair unit PATH", "store", "schema",
     _STORE_CHECK, UNITS_START_CHECK}
    | {f"{_STORE_CHECK} {component}" for component in _REQUIRED_PROBES}
)

# The required rows `checks` emits on every run, whatever the facts; doctor output missing one of them was not a whole
# doctor run (an older doctor, a truncated print), so it cannot pass an upgrade.
UPGRADE_EXPECTED_CHECKS = ("profile", "workspace", "harness venv", "core importable", "chair unit PATH", "store", "schema")


def unreadable_units(units: Sequence[str], states: Mapping[str, str]) -> list[str]:
    """The units `systemctl --user is-active` gave no state for; the edge refuses to move when there are any, since it
    could not tell afterwards whether the upgrade stopped them."""
    return [unit for unit in units if not states.get(unit)]


def units_start_row(units: Sequence[str], before: Mapping[str, str], after: Mapping[str, str]) -> dict:
    """Every unit that was `active` before the upgrade must be `active` after its restart; a unit that was not running
    is not judged, and a unit whose state before is unknown fails. `before` and `after` map a unit name to what
    `systemctl --user is-active` printed for it."""
    unknown = [f"{unit} had no state before the upgrade" for unit in unreadable_units(units, before)]
    judged = [unit for unit in units if before.get(unit) == "active"]
    down = [f"{unit} is {after.get(unit) or 'unknown'}" for unit in judged if after.get(unit) != "active"]
    if unknown or down:
        return {"check": UNITS_START_CHECK, "ok": False, "detail": "; ".join([*unknown, *down])}
    return {"check": UNITS_START_CHECK, "ok": True,
            "detail": f"{len(judged)} restarted unit(s) active" if judged else "no unit was running"}


def row_tier(row: dict) -> str:
    return "required" if row["check"] in UPGRADE_REQUIRED_CHECKS else "advisory"


def failing_required(rows: list[dict]) -> list[dict]:
    return [row for row in rows if row_tier(row) == "required" and not row["ok"]]


def failing_advisory(rows: list[dict]) -> list[dict]:
    return [row for row in rows if row_tier(row) == "advisory" and not row["ok"]]


def upgrade_verdict_lines(rows: list[dict]) -> tuple[str | None, str | None]:
    """(the failure that rolls an upgrade back, the warning that does not); either is None when there is nothing."""
    def names(failing: list[dict]) -> str:
        return "; ".join(f"{row['check']}: {row.get('detail', '')}".rstrip(": ") for row in failing)

    required, advisory = failing_required(rows), failing_advisory(rows)
    return (f"doctor required rows failed: {names(required)}" if required else None,
            f"warning: doctor advisory rows failed (not rolled back): {names(advisory)}" if advisory else None)


def rows_from_json(output: str) -> list[dict] | None:
    """The rows of `cox setup doctor --json` output, skipping anything printed before the JSON; None if unreadable."""
    start = output.find("{")
    if start < 0:
        return None
    try:
        data, _end = json.JSONDecoder().raw_decode(output[start:])
    except ValueError:
        return None
    rows = data.get("rows") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not all(isinstance(r, dict) and "check" in r and "ok" in r for r in rows):
        return None
    return rows


def edge_verdict(
    argv: Sequence[str], code: int, output: str,
    units: Sequence[str], before: Mapping[str, str], after: Mapping[str, str],
) -> tuple[str | None, str | None]:
    """What the edge upgrade does with the moved install's doctor: (the failure that rolls back, the warning that does
    not). Only the required tier and the units-start row can fail it. Doctor output with no rows to judge (a crash, a
    timeout), or missing a row of UPGRADE_EXPECTED_CHECKS, is a failure, since nothing shows the install works."""
    rows = rows_from_json(output)
    if rows is None:
        first = next((line.strip() for line in output.splitlines() if line.strip()), "")
        return f"{' '.join(argv)} exited {code} with no rows to judge" + (f": {first}" if first else ""), None
    present = {row["check"] for row in rows}
    missing = [{"check": check, "ok": False, "detail": "missing from the doctor output"}
               for check in UPGRADE_EXPECTED_CHECKS if check not in present]
    return upgrade_verdict_lines([*rows, *missing, units_start_row(units, before, after)])


_PARQUET_FIXES = {
    "pyarrow missing": "install the parquet extra",
    # Only reported after pyarrow imported, so installing the extra would change nothing.
    "root unreachable": "create the traces directory, or correct traces_url in the provider profile",
}


def parquet_line(readable: bool, reason: str, endpoint: str | None = None) -> str:
    """The one informational line for Parquet trace reads. Never a row, so it never affects `exit_code`.
    The fix is chosen by `reason`; an unknown reason is shown with no fix rather than a wrong one.
    An `endpoint`, the object_store block's, is named after the state."""
    via = f" via {endpoint}" if endpoint else ""
    if readable:
        return f"parquet traces: readable{via}"
    fix = _PARQUET_FIXES.get(reason)
    state = f"parquet traces: not readable ({reason}){via}"
    return f"{state}; fix: {fix}" if fix else state


def render(rows: list[dict]) -> str:
    """A text table plus a one-line summary of how many rows passed. A `warn` row passes and is counted apart."""
    display = [{"check": r["check"], "ok": "warn" if r.get("warn") else "ok" if r["ok"] else "FAIL", "detail": r["detail"]} for r in rows]
    n_warn = sum(1 for r in rows if r.get("warn"))
    n_ok = sum(1 for r in rows if r["ok"]) - n_warn
    n_fail = sum(1 for r in rows if not r["ok"])
    table = records.format_table(display, ["check", "ok", "detail"])
    warned = f", {n_warn} warning" if n_warn else ""
    summary = f"{table}\ndoctor: {n_ok} ok, {n_fail} failing{warned}"
    profile_missing = any(r["check"] == "profile" and not r["ok"] and r["detail"].startswith("missing:") for r in rows)
    return f"{summary}\n{_NEXT_STEP}" if profile_missing else summary
