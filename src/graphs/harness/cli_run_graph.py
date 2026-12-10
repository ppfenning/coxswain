"""The harness command line, running a graph: `_run_graph`, decompose settling and rescue."""

from __future__ import annotations

import argparse
import faulthandler
import hashlib
import json
import logging
import os
import shlex
import shutil
import signal
import sys
import tempfile
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO, cast

import yaml

import core
from core import ledger, workstore
from core.landing import initiative_branch_name, resolve_land_at
from core.manifest import append_ledger, build_manifest
from graphs._contract import ContractViolation, landing_for
from graphs.delivery.initiative_decompose import GRAPH_NAME as _DECOMPOSE_GRAPH_NAME
from graphs.delivery.initiative_decompose import (
    LintRefusal,
    approved_task_ids,
    decompose_closing,
    expected_task_files,
    first_problem_line,
    phase_dirs,
    unexecuted_item_create_reason,
    withdrawal,
)
from harness.artifacts import artifacts_root
from harness.autonomy import split_by_policy
from harness.branch_names import added_names_by_initiative
from harness.checks import all_passed, checks_evidence, run_checks
from harness.decompose_ports import DecomposePorts
from harness.escalate import escalate_self_modification
from harness.gate import apply_decisions, auto_apply, gate
from harness.lane_pytest_tmp import lane_scratch_dir, lane_tmp_env, run_scratch_root
from harness.lane_workers import stated_check_env, task_gate_workers
from harness.lanes import resolve_max_parallel
from harness.phase import run_phase
from harness.registry import GraphSpec
from harness.store_read import initiative_cost
from harness.store_write import Store
from harness.usage import summarize
from harness.worktree import apply_patch, create_worktree
from runner.protocol import RunnerError

if TYPE_CHECKING:
    from harness.epic import PoolSetting

logger = logging.getLogger(__name__)


DEFAULT_POOL_KEEP = 4


def _observe_trap_failures(
    result: dict[str, Any],
    *,
    graph_name: str,
    ts: str,
    cartridge: dict[str, Any],
    provider_profile: str,
    ledger_path: Path | str,
) -> int:
    """File a `failure` observation for every runbook entry whose trap did not hold.

    Verify is a detector, and detectors file observations. Today its verdict
    reaches a `doc_update` proposal and nothing else, so an entry demonstrated
    wrong IN USE keeps its streak until a human happens to refuse something —
    which is backwards: the run already established the fact, and standing
    should not wait on someone noticing. Rule 3 has always contemplated this
    shape ("a post-hoc detector fired"); this is the detector.

    Deliberately narrow:

    -   `is False` exactly. A missing or None `trap_held` is a graph that did
        not answer, not evidence the trap was wrong, and demoting on silence
        would make the detector punish incomplete runs.
    -   Unverified items observe nothing. An item deferred for capacity was
        never checked; it has no verdict to file.
    -   A subject_new gap — no runbook entry matched — observes nothing. There
        is no streak to demote, and inventing a subject for an entry that does
        not exist yet would create a track record out of its absence.

    Returns how many observations were filed. The row is a `failure` by
    construction (`append_observation` sets the outcome), which per the policy
    resets THAT ENTRY's streak and doubles its bar while every other entry's
    streak stands untouched.
    """
    triaged = result.get("triaged") or []
    hits = [
        entry
        for item in triaged
        if item.get("verified")
        and (item.get("verification") or {}).get("trap_held") is False
        and (entry := str((item.get("classification") or {}).get("runbook_entry") or "").strip())
    ]
    if not hits:
        return 0

    # Risk comes off the taxonomy, never from here. A cartridge that cannot name
    # the kind cannot say what it risks, and a row with an invented risk is a
    # row the policy would count against the wrong bar.
    spec = (cartridge.get("write_kinds") or {}).get("doc_update")
    risk = spec.get("risk") if isinstance(spec, Mapping) else None
    if not risk:
        print(
            f"trap did not hold for {len(hits)} entry(ies) but cartridge "
            f"'{cartridge.get('team', '?')}' declares no risk for 'doc_update'; "
            "no observation recorded — risk is read off the taxonomy, never invented",
            file=sys.stderr,
        )
        return 0

    for entry in hits:
        ledger.append_observation(
            {
                "run_id": result.get("run_id"),
                "ts": ts,
                "principal": graph_name,
                "kind": "doc_update",
                "risk": risk,
                "subject": entry,
                "cartridge_sha": cartridge.get("cartridge_sha"),
                "overlay_sha": cartridge.get("overlay_sha"),
                "provider_profile": provider_profile,
                "schema": core.SCHEMA_VERSION,
            },
            ledger_path,
        )
        print(f"observation: trap did not hold for '{entry}' — recorded against its streak")
    return len(hits)


def _governance_line(hits: list[str], *, label: str = "") -> str:
    where = f"{label}: " if label else ""
    return (
        f"{where}governance paths touched ({len(hits)}): "
        f"{', '.join(hits)} — proposals escalated to self_modification"
    )


_INTEGRATION_KEYS = (
    "integration_tasks_passed",
    "integration_tasks_failed",
    "integration_levels_passed",
    "integration_levels_failed",
)


def epic_summary_line(run_id: str, totals: Mapping[str, int]) -> str:
    """The end-of-run epic line; a missing total counts as 0. The integration clause prints only when an integration check ran."""
    integration = (
        f"; integration: {totals.get('integration_tasks_passed', 0)} task(s) passed, "
        f"{totals.get('integration_tasks_failed', 0)} failed, "
        f"{totals.get('integration_levels_passed', 0)} level(s) passed, "
        f"{totals.get('integration_levels_failed', 0)} failed"
        if any(totals.get(k, 0) for k in _INTEGRATION_KEYS)
        else ""
    )
    return (
        f"\nepic {run_id}: {totals.get('phases_complete', 0)} phase(s) complete, "
        f"{totals.get('phases_partial', 0)} partial, {totals.get('phases_blocked', 0)} blocked, "
        f"{totals.get('phases_awaiting_land', 0)} awaiting land, "
        f"{totals.get('tasks_quarantined', 0)} task(s) quarantined, "
        f"{totals.get('stacks_rebased', 0)} stack(s) rebased{integration}"
    )


def initiative_cost_line(cost: Mapping[str, float] | None) -> str | None:
    """The initiative's cumulative cost and retry share as one line; None without a read, no share on a zero total."""
    if cost is None:
        return None
    total = cost["total_usd"]
    share = f", {round(100 * cost['retry_usd'] / total)}% on retries" if total > 0 else ""
    return f"  initiative cost: ${total:.2f} across its runs{share}"


def _initiative_cost_read(store: Store, initiative: str | None) -> str | None:
    """The cost line for an initiative; a store that fails here warns and gives None, never a changed exit."""
    if not initiative:
        return None
    try:
        return initiative_cost_line(initiative_cost(store.conn, initiative))
    except Exception as exc:
        print(f"store: could not read the cost of initiative {initiative}: {' '.join(str(exc).split())}", file=sys.stderr)
        return None


def _provider_profile_scope(path: Path | str) -> str:
    """`stem@sha12` of the resolved profile file's bytes (triage.md §4)."""
    resolved = Path(path)
    digest = hashlib.sha256(resolved.read_bytes()).hexdigest()[:12]
    return f"{resolved.stem}@{digest}"


_PHASE_PRINCIPAL = "phase(lifecycle-propose)"
_COS_PRINCIPAL = "coxswain(dispatch)"


def read_provider_profile(path: Path | str) -> Mapping[str, Any]:
    """The provider profile's mapping; empty when unreadable, since the scripted path may name no real file."""
    try:
        data = yaml.safe_load(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, Mapping) else {}


def _parallel_cap(parser: argparse.ArgumentParser, args: argparse.Namespace, free_lanes: int) -> int:
    """The command-line cap, else the profile's max_parallel, else `free_lanes`. A bad profile value is a usage error."""
    # Not module-level: a process importing this module must not need the cartridges package to carry the new name.
    from core.profile import parse_max_parallel

    path = getattr(args, "provider_profile", None)
    from_profile = parse_max_parallel(read_provider_profile(path).get("max_parallel")) if path else None
    if isinstance(from_profile, str):
        parser.error(from_profile)
    return resolve_max_parallel(args.max_parallel, from_profile, free_lanes)


def _positive_number(key: str, value: object, default: float | None) -> float | str | None:
    """`value` as a float when positive, `default` when absent, else the usage-error message naming `key`."""
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return f"{key} must be a positive number, got {value}"
    return float(value)


def _usage_bound(
    parser: argparse.ArgumentParser, args: argparse.Namespace, runner: Any
) -> tuple[Callable[[], float | None], float]:
    """`(headroom_usd, est_task_usd)` from the profile's run_ceiling_usd and task_estimate_usd. A bad value is a usage error."""
    path = getattr(args, "provider_profile", None)
    profile = read_provider_profile(path) if path else {}
    ceiling = _positive_number("run_ceiling_usd", profile.get("run_ceiling_usd"), None)
    estimate = _positive_number("task_estimate_usd", profile.get("task_estimate_usd"), 6.0)
    for parsed in (ceiling, estimate):
        if isinstance(parsed, str):
            parser.error(parsed)

    def headroom_usd() -> float | None:
        if ceiling is None:
            return None
        return ceiling - summarize(list(getattr(runner, "calls", None) or []))["cost_usd"]

    return headroom_usd, estimate


def _record_refusal(store: Store | None, run_id: str, refusal: LintRefusal) -> None:
    """Store the first lint problem line as the run's outcome. A failed write warns; it never changes the exit."""
    first = first_problem_line(str(refusal).splitlines())
    if store is None or first is None:
        return
    try:
        store.record_outcome(run_id, {"refused": first})
    except Exception as exc:
        print(f"store: could not record the outcome of {run_id}: {' '.join(str(exc).split())}", file=sys.stderr)


def _materialise(spec: GraphSpec, args: argparse.Namespace, parser: argparse.ArgumentParser) -> dict[str, Any]:
    """Turn a spec's declared needs into graph args. All I/O happens HERE.

    The spec says `json_file`; the harness reads and parses the file. The graph
    module never touches the filesystem, which is what lets the portability
    suite hold it to that.
    """
    out: dict[str, Any] = {}
    for need in spec.needs:
        raw = getattr(args, need.flag.lstrip("-").replace("-", "_"), None)
        if raw is None:
            if need.required:
                parser.error(f"{spec.name} needs {need.flag}" + (f" ({need.help})" if need.help else ""))
            continue
        if need.kind == "json_file":
            out[need.name] = json.loads(Path(raw).read_text(encoding="utf-8"))
        elif need.kind == "jsonl_file":
            # One JSON object per line — the ledger's own dialect, parsed with
            # the ledger's own reader so a bad line is named the same way
            # everywhere. The graph gets rows; the file stays on this side.
            out[need.name] = list(ledger.read(raw))
        elif need.kind == "text_or_path":
            path = Path(raw)
            out[need.name] = path.read_text(encoding="utf-8") if path.is_file() else raw
        elif need.kind == "int":
            out[need.name] = int(raw)
        else:
            out[need.name] = raw
    return out


def _cos_docket_args(*, cartridge: Mapping[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    """The kwargs the cos arm hands `assemble_docket` — pulled out so the wire
    from `--runs-dir` (and the cartridge) into the docket it builds is one
    function a test can call directly, rather than something only a full CLI
    invocation could exercise.
    """
    from harness.cos import stranded_count

    intake_root = next(
        (
            entry.get("path")
            for entry in cartridge.get("intake") or []
            if isinstance(entry, Mapping) and entry.get("source") == "queue_dir" and entry.get("path")
        ),
        None,
    )
    return {
        "intake_root": intake_root,
        "ledger_path": args.ledger,
        "alerts_present": bool(getattr(args, "alerts", None)),
        "cartridge": cartridge,
        "runs_dir": args.runs_dir,
        "stranded": stranded_count(),
    }


def _words(declared: object) -> list[str]:
    """A declared command or name list as strings; a string splits like a shell line, unusable input is []."""
    if isinstance(declared, str):
        try:
            return shlex.split(declared)
        except ValueError:
            return []
    if isinstance(declared, list):
        return [str(w) for w in declared]
    return []


def _pool_setting(
    *, enabled: bool, keep: int, worktree_root: Path | str, landing_areas: Mapping[str, Any] | None
) -> PoolSetting | None:
    """The `PoolSetting` for `landing_areas.sync` and `.lockfiles`, or None when off.

    No sync command or no lock names also means off: without lock names the pool cannot tell a stale environment.
    """
    from harness.epic import PoolSetting

    areas = landing_areas or {}
    argv, locks = _words(areas.get("sync")), _words(areas.get("lockfiles"))
    if not enabled or not argv or not locks:
        return None
    return PoolSetting(
        pool_root=Path(worktree_root).expanduser().parent / "_pool", sync_argv=argv, lock_names=locks, keep=keep
    )


def _lifecycle_worktree(args: argparse.Namespace, cartridge: Mapping[str, Any], run_id: str) -> Path:
    """Where the lifecycle graph's own worktree lives: `<worktree_root>/<run_id>`.

    The one formula `_run_graph`'s check arm and its post-gate apply arm both
    need to create the worktree, and `main`'s exit-time cleanup needs to find
    the same directory again — kept here once so creation and cleanup can
    never compute two different paths for the same run.
    """
    root = args.worktree_root or (cartridge.get("landing_areas") or {}).get("worktree_root", "~/worktrees")
    return Path(str(root)).expanduser() / run_id


def _checks_env(environ: Mapping[str, str], cores: int) -> dict[str, str] | None:
    """`check_env` over the capacity COX_LANE_CAPACITY states; None unless `stated_check_env` accepts it."""
    return stated_check_env(environ, cores)


def _run_worktree_checks(
    worktree: Path, checks_config: Sequence[Mapping[str, Any]], log_dir: Path
) -> list[dict[str, Any]]:
    """The edge: reads the process environment and core count so the checks run under the lane cap.

    Their temp directory is the run's own, under the system temp directory (`harness.lane_pytest_tmp`), and goes with them.
    """
    root = run_scratch_root(Path(tempfile.gettempdir()), log_dir.parent)
    scratch = lane_scratch_dir(root, "checks", worktree.name)
    env = {
        **(_checks_env(os.environ, os.cpu_count() or 1) or dict(os.environ)),
        **lane_tmp_env(scratch),
    }
    scratch.mkdir(parents=True, exist_ok=True)
    try:
        return run_checks(worktree, checks_config, log_dir=log_dir, log_prefix="checks/", env=env)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _decompose_phase_dirs(
    proposals: Sequence[Mapping[str, Any]], cartridge: Mapping[str, Any], initiative_id: str | None
) -> list[str]:
    """Store-relative task phase directories; none when no `planned` landing routes, as `_settle_decompose` reports."""
    try:
        landing = landing_for(cartridge, "planned")
    except ContractViolation:
        return []
    return phase_dirs(proposals, landing=landing, initiative_id=initiative_id)


def _make_phase_dirs(root: Path, rels: Sequence[str]) -> None:
    """Edge: the model `work_item_arm` Write fails ENOENT on an absent phase directory, so create each first."""
    for rel in rels:
        (root / rel).mkdir(parents=True, exist_ok=True)


def _repo_trees(
    repo_map: Mapping[str, Any],
    workspace: Path,
    target: str | None,
    *,
    home: str,
    resolve: Callable[[str, Path, Callable[[Path], bool], str], str | None],
    is_checkout: Callable[[Path], bool],
    listing: Callable[[str], Sequence[Mapping[str, str]]],
) -> dict[str, list[str]]:
    """Repository path to its tracked paths for each `repo_map` value that is a checkout other than `target`.

    `resolve` is `route.resolve_repo`: a bare name resolves against the workspace's parent directory, None is refused."""
    own = Path(target).expanduser().resolve() if target else None
    trees: dict[str, list[str]] = {}
    for value in repo_map.values():
        if not isinstance(value, str):
            continue
        path = resolve(value, workspace.parent, is_checkout, home)
        if path is None or not is_checkout(Path(path).expanduser()):
            continue
        if own is not None and Path(path).expanduser().resolve() == own:
            continue
        trees[path] = [str(row["path"]) for row in listing(path)]
    return trees


def _decompose_repo_trees(
    profile: Mapping[str, Any], workspace: Path, target: str | None, ports: DecomposePorts
) -> dict[str, list[str]]:
    """Edge: `_repo_trees` over the profile's `repo_map`; empty when the profile has none."""
    from graphs.delivery.initiative_decompose import repo_listing

    repo_map = profile.get("repo_map")
    if not isinstance(repo_map, Mapping):
        return {}
    return _repo_trees(
        repo_map,
        workspace,
        target,
        home=str(Path.home()),
        resolve=ports.resolve_repo,
        is_checkout=ports.is_checkout,
        listing=repo_listing,
    )


def _open_initiative_rows(
    initiatives: Sequence[tuple[str, str, Sequence[Mapping[str, Any]]]],
) -> list[dict[str, Any]]:
    """Rows `{id, title, tasks}` for each `(id, title, items)`; shaping only.

    The decompose graph owns the filters: it drops closed tasks, empty initiatives and its own initiative.
    """
    return [
        {
            "id": ident,
            "title": title,
            "tasks": [
                {
                    "id": str(t["id"]),
                    "phase": str(t.get("phase") or ""),
                    "state": str(t.get("state") or ""),
                    "surfaces": [str(s) for s in t.get("surfaces") or []],
                }
                for t in items
            ],
        }
        for ident, title, items in initiatives
    ]


def _read_item_or_skip(path: Path) -> workstore.WorkItem | None:
    try:
        return workstore.read_item(path)
    except workstore.WorkStoreError as exc:
        logger.warning("skipping unreadable work item %s: %s", path, exc)
        return None


def _initiative_identity(directory: Path) -> tuple[str, str]:
    """`(id, title)` from the directory's `initiative.md`; the directory name stands for whatever is missing or unreadable."""
    overview = directory / "initiative.md"
    if not overview.is_file():
        return directory.name, directory.name
    try:
        meta, _ = workstore.split_frontmatter(overview.read_text(encoding="utf-8"), overview)
    except (OSError, UnicodeDecodeError, workstore.WorkStoreError) as exc:
        logger.warning("skipping unreadable work item %s: %s", overview, exc)
        return directory.name, directory.name
    return str(meta.get("id") or directory.name), str(meta.get("title") or directory.name)


_BRANCH_META_KEYS = ("branch", "issue", "epic_issue", "branch_kind")


def _initiative_branch_meta(directory: Path) -> tuple[str, dict[str, Any]]:
    """`(id, fields)` from the directory's `initiative.md`; `fields` holds only the branch-naming keys that are set."""
    overview = directory / "initiative.md"
    if not overview.is_file():
        return directory.name, {}
    try:
        meta, _ = workstore.split_frontmatter(overview.read_text(encoding="utf-8"), overview)
    except (OSError, UnicodeDecodeError, workstore.WorkStoreError) as exc:
        logger.warning("skipping unreadable work item %s: %s", overview, exc)
        return directory.name, {}
    return str(meta.get("id") or directory.name), {
        key: meta[key] for key in _BRANCH_META_KEYS if meta.get(key) not in (None, "")
    }


def _work_store_initiatives(store_root: Path) -> list[tuple[str, str, list[Any]]]:
    """Edge: every initiative directory under the work store as `(id, title, items)`, unreadable files skipped."""
    return [
        (
            *_initiative_identity(directory),
            [
                item
                for item in map(_read_item_or_skip, sorted(directory.glob("*/*.md")))
                if item is not None
            ],
        )
        for directory in sorted(p for p in store_root.glob("*") if p.is_dir())
    ]


def _decompose_open_initiatives(cartridge: Mapping[str, Any], workspace: Path) -> list[dict[str, Any]]:
    """Edge: the initiatives under the cartridge's planned landing in `workspace`; empty when it routes none."""
    try:
        landing = landing_for(cartridge, "planned")
    except ContractViolation:
        return []
    return _open_initiative_rows(_work_store_initiatives(workspace / landing))


def _decompose_initiative_meta(cartridge: Mapping[str, Any], workspace: Path) -> dict[str, dict[str, Any]]:
    """Edge: initiative id to the branch-naming fields in its `initiative.md`; empty when the cartridge routes no landing."""
    try:
        landing = landing_for(cartridge, "planned")
    except ContractViolation:
        return {}
    return dict(
        _initiative_branch_meta(directory)
        for directory in sorted(p for p in (workspace / landing).glob("*") if p.is_dir())
    )


def _decompose_branch_added(
    cartridge: Mapping[str, Any],
    open_initiatives: Sequence[Mapping[str, Any]],
    repo: Path,
    meta: Mapping[str, Mapping[str, Any]],
) -> dict[str, list[str]]:
    """Edge: for each open initiative id, the sorted paths and top-level names its branch adds relative to the default ref.

    The branch name is built from the row merged over the initiative's `meta` (branch, issue, epic_issue, branch_kind),
    as the lander does. An id missing from the result could not be named or read, with a line on stderr; an empty list
    means the branch adds nothing."""
    from harness.epic_branches import resolve_default_ref

    try:
        base: str | None = resolve_default_ref(repo, None)
    except RuntimeError as exc:
        print(f"decompose: default ref of {repo} could not be resolved: {exc}", file=sys.stderr)
        base = None
    target = base.removeprefix("origin/") if base else None
    branches: dict[str, str] = {}
    for row in open_initiatives:
        ident = str(row.get("id") or "")
        merged = {**meta.get(ident, {}), **row}
        try:
            branches[ident] = initiative_branch_name(cartridge, merged, target, merged.get("epic_issue"))
        except ValueError as exc:
            print(f"decompose: branch of {ident} could not be named: {exc}", file=sys.stderr)
    added = added_names_by_initiative(repo, branches, base) if base else {}
    for ident, branch in branches.items():
        if base and added.get(ident) is None:
            print(f"decompose: branch {branch} of {ident} could not be read", file=sys.stderr)
    return {ident: sorted(names) for ident, names in added.items() if names is not None}


def _file_decompose_follow_ups(
    result: Mapping[str, Any],
    *,
    initiative: str,
    workspace: Path,
    runs_dir: Path,
    date: str,
    file_follow_up: Callable[..., str | None],
) -> int:
    """Edge: file each follow-up as an intake waiting on `initiative`; the count whose write failed.

    The queue treats a landed initiative's id as met, so `initiative` is the id the intake waits on."""
    failed = 0
    for follow_up in result.get("follow_ups") or []:
        rel = file_follow_up(runs_dir, workspace, follow_up, after=initiative, date=date, home=str(Path.home()))
        if rel is None:
            print(f"decompose: follow-up for {follow_up['repo']} was not filed", file=sys.stderr)
            failed += 1
        else:
            print(f"decompose: filed follow-up for {follow_up['repo']}: {rel}")
    return failed


def _settle_decompose(
    proposals: Sequence[Mapping[str, Any]],
    diffs: Sequence[Mapping[str, Any]],
    auto_applied: Sequence[Mapping[str, Any]],
    *,
    cartridge: Mapping[str, Any],
    graph_args: Mapping[str, Any],
    runner: Any,
    runs_dir: Path,
    ports: DecomposePorts,
) -> tuple[str, int]:
    """Edge: settle every task `item_create` that was cleared, gated or auto-applied. `(closing line, missing count)`.

    A cartridge that routes no `planned` landing cannot say where a task file went, so every cleared
    task is reported missing with the routing error; it is never reported as zero tasks.
    When any task is missing, the tasks this run created are withdrawn so no initiative keeps a
    `needs` on an absent task; a task already in the store keeps its row. The count is what remains.
    """
    tasks = approved_task_ids(proposals, diffs, auto_applied)
    initiative_id = graph_args.get("initiative_id")
    root = Path(getattr(runner, "cwd", None) or Path.cwd())
    try:
        landing = landing_for(cartridge, "planned")
    except ContractViolation as exc:
        if tasks:
            print(f"decompose: cannot place {len(tasks)} approved task(s): {exc}", file=sys.stderr)
        return decompose_closing(tasks, (), ())
    expected = expected_task_files(proposals, tasks, landing=landing, initiative_id=initiative_id)
    initiative = initiative_id or root.name

    # a dropped row is a withdrawn task, so a retry writes it afresh
    def live(rd: Path, name: str) -> list[dict[str, Any]]:
        return [r for r in ports.read_tasks(rd, name) if r.get("state") != "dropped"]

    before_rows = live(runs_dir, initiative)
    before = {r["task_id"] for r in before_rows}
    in_store, on_disk = _settle_decompose_tasks(
        expected, root=root, runs_dir=runs_dir, initiative=initiative, write=ports.write_task, read=live
    )
    missing = sorted(task for task in expected if task not in in_store or task not in on_disk)
    gone = withdrawal(expected, before, missing)
    withdraw_fn = ports.withdraw_tasks
    withdrawn: set[str] = set()
    if gone:
        # whole only when this run's own initiative item_create cleared and no task row existed before it
        made = any(p.get("kind") == "item_create" and p.get("target") == "initiative" for p in auto_applied) or any(
            d.get("kind") == "item_create" and d.get("target") == "initiative" and d.get("decision") == "approved"
            for d in diffs
        )
        done = withdraw_fn(runs_dir, root, initiative, [expected[t] for t in gone], made and not before)
        withdrawn = {Path(rel).stem for rel in done}
        print(f"decompose: missing {', '.join(missing)}; withdrew {', '.join(sorted(withdrawn))}", file=sys.stderr)
    if missing:
        # a stored row's needs win over the proposal's for a task this run did not create
        needs = {**_task_needs(proposals, expected), **{r["task_id"]: list(r.get("needs") or []) for r in before_rows}}
        # a withdrawn task is gone too, so a kept task that needs one dangles just as it would on a missing one
        withdrawn |= _withdraw_dependents(
            needs,
            {*missing, *withdrawn},
            [t for t in {*expected, *before} if t not in missing and t not in withdrawn],
            before,
            expected,
            withdraw=lambda rels: withdraw_fn(runs_dir, root, initiative, rels, False),
        )
        print(f"decompose: partial: initiative {initiative} missing {', '.join(missing)}", file=sys.stderr)
    kept = {task: rel for task, rel in expected.items() if task not in withdrawn or task in missing}
    return decompose_closing(kept, in_store - withdrawn, on_disk - withdrawn)


def _dependents_of_missing(
    needs: Mapping[str, Sequence[str]], missing: Collection[str], candidates: Collection[str]
) -> list[str]:
    """Sorted candidates whose needs name a missing id, directly or through another such candidate."""

    def grow(hit: frozenset[str]) -> frozenset[str]:
        more = hit | {t for t in candidates if set(needs.get(t, ())) & (set(missing) | hit)}
        return hit if more == hit else grow(more)

    return sorted(grow(frozenset()))


def _action_needs(action: str) -> list[str]:
    """The `needs` in the frontmatter block of a decompose `suggested_action`; `[]` when it carries none."""
    block = action.partition("\n")[2].rpartition("body = ")[0]
    try:
        data = yaml.safe_load(block)
    except yaml.YAMLError:
        return []
    return [str(n) for n in (data.get("needs") if isinstance(data, dict) else None) or []]


def _task_needs(proposals: Sequence[Mapping[str, Any]], expected: Collection[str]) -> dict[str, list[str]]:
    """Task id to the ids named by `needs:` in its `item_create` proposal's `suggested_action`."""
    return {
        str(p["target"]): _action_needs(str(p.get("suggested_action") or ""))
        for p in proposals
        if p.get("kind") == "item_create" and str(p.get("target")) in expected
    }


def _withdraw_dependents(
    needs: Mapping[str, Sequence[str]],
    missing: Collection[str],
    candidates: Collection[str],
    before: Collection[str],
    expected: Mapping[str, str],
    *,
    withdraw: Callable[[Sequence[str]], Sequence[str]],
) -> set[str]:
    """Edge: withdraw each kept task that needs a missing id, so none is left needing one; the ids withdrawn.

    A task already in the store keeps its row and file and is named instead, as is any task the withdraw path refuses.
    """
    dependents = _dependents_of_missing(needs, missing, candidates)
    for task in (t for t in dependents if t in before):
        print(f"decompose: {task} was already in the store and needs a task that is missing or withdrawn; its row is kept", file=sys.stderr)
    sweep = [t for t in dependents if t not in before]
    done = {Path(rel).stem for rel in withdraw([expected[t] for t in sweep])} if sweep else set()
    for task in (t for t in sweep if t not in done):
        print(f"decompose: {task} needs a missing task and could not be withdrawn", file=sys.stderr)
    return done


def _outside_root(root: Path, rel: str) -> Path | None:
    """Edge: `rel` under the process cwd when that is not the work root and a file is there, else None.

    The one place an arm that resolved a store-relative path against the wrong directory leaves its file.
    """
    try:
        here = Path.cwd()
        candidate = here / rel
        return candidate if here.resolve() != root.resolve() and candidate.is_file() else None
    except OSError:
        return None


def _settle_decompose_tasks(
    expected: Mapping[str, str],
    *,
    root: Path,
    runs_dir: Path,
    initiative: str,
    write: Callable[[Path, Path, tuple[str, ...], str], int],
    read: Callable[[Path, str], Sequence[Mapping[str, Any]]],
) -> tuple[set[str], set[str]]:
    """Edge: `(in_store, on_disk)` for the cleared tasks, after each file goes through `route file`'s writer.

    The apply arm writes the file and nothing else, so a task could be on disk and absent from the
    queue (`route edit` then says `no queued intake or initiative named <task>`). Each file the arm
    left is handed to `write_filed_item`, which builds the row with `queue_rows.parse_item` (extra
    frontmatter kept), rewrites the same text, and records the export baseline. That writer only
    warns when it cannot reach the store, so the row is read back through the tools' own reader,
    the one `route edit` uses, before the task counts as stored. A task already in the store keeps
    its row, so a re-decompose never resets started work. A task not in the store, or not on disk, is tried
    once more; one still missing after the second try gets a stderr line for each failed try.
    """
    on_disk: set[str] = set()
    in_store: set[str] = set()
    kept = {r["task_id"]: r for r in read(runs_dir, initiative)}

    def has_row(task: str) -> bool:
        try:
            return any(r["task_id"] == task for r in read(runs_dir, initiative))
        except Exception:  # an unreadable store means no row can be vouched for
            return False

    def attempt(task: str, rel: str, retry: bool = False) -> tuple[bool, bool, str]:
        """One read-and-write try: `(on_disk, in_store, stderr line)`; the line is empty when the task is in the store."""
        path = root / rel
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            stray = _outside_root(root, rel)
            if stray is not None:
                # Named, never moved: which copy is right is the operator's call, not the settle step's.
                return False, False, (
                    f"decompose: {task} not written: found at {stray}, outside the work root {root}; "
                    "it was left where it is"
                )
            return False, False, f"decompose: {task} not written: {exc} (the apply line above carries the arm's own detail)"
        if task in kept:
            print(f"decompose: {task} was already in the store as '{kept[task].get('state')}'; its row is kept", file=sys.stderr)
            return True, True, ""
        try:
            code = write(runs_dir, path, (initiative, Path(rel).parent.name, Path(rel).name), text)
            stored = any(r["task_id"] == task for r in read(runs_dir, initiative))
        except Exception as exc:  # the driver's errors differ by dialect; any one means the row is not in
            left = " (the first try left its row in the store)" if retry and has_row(task) else ""
            return True, False, f"decompose: {task} is on disk but the write failed: {type(exc).__name__}: {exc}{left}"
        if code != 0:
            return True, False, f"decompose: {task} is in the store but its file write failed (exit {code})"
        if not stored:
            return True, False, f"decompose: {task} is on disk but the store has no row for it after the write"
        return True, True, ""

    for task, rel in sorted(expected.items()):
        tries = [attempt(task, rel)]
        if not tries[0][1]:  # the one retry: a task still missing after the second try is missing
            tries.append(attempt(task, rel, retry=True))
        disk, stored, _ = tries[-1]
        if disk:
            on_disk.add(task)
        if stored:
            in_store.add(task)
        else:
            for _, _, line in tries:
                print(line, file=sys.stderr)
    return in_store, on_disk


def _record_run_to_store(
    store: Store,
    manifest: Mapping[str, Any],
    diffs: Sequence[Mapping[str, Any]],
    *,
    graph_name: str,
    ledger_path: Path | str,
) -> None:
    """Record a run as the epic driver records a phase: one phases row, its gate decisions, its ledger rows.

    A store error warns and never changes the exit code.
    """
    run_id = str(manifest["run_id"])
    phase_run_id = f"{run_id}:{graph_name}"
    row = {
        "run_id": phase_run_id,
        "phase": graph_name,
        "ts": manifest["ts"],
        "principal": manifest["principal"],
        "human_minutes": manifest["human_minutes"],
        "totals": manifest["totals"],
        "manifest": phase_run_id,
        "manifest_record": dict(manifest),
    }
    try:
        for entry in ledger.read(ledger_path):
            if entry.get("run_id") == run_id:
                store.record_ledger(entry)
        store.record_gate_decisions(run_id, graph_name, diffs)
        store.record_phase(row)
    except Exception as exc:
        print(f"store: could not record {run_id}: {' '.join(str(exc).split())}", file=sys.stderr)


def register_stack_dump(stream: TextIO) -> None:
    """Dump every thread's stack to `stream` on SIGUSR1, without pausing or killing the process.

    Leaves `faulthandler.is_enabled()` (the fault handler's own enabled state, for
    SIGSEGV/SIGABRT/etc.) untouched — this registers a handler for a user signal only.
    `faulthandler.register` needs a real file descriptor; a stream that has none (a
    captured stdout under a test runner, say) means there is nowhere to dump to, so
    registration is skipped rather than taking the run down over it.
    """
    try:
        stream.fileno()
    except (OSError, AttributeError):
        return
    faulthandler.register(signal.SIGUSR1, file=stream, all_threads=True)


def _run_phase_lane(
    *, parser: argparse.ArgumentParser, args: argparse.Namespace, cartridge: Mapping[str, Any], runner: Any,
    specs: dict[str, GraphSpec], run_id: str, store: Store | None, ports: DecomposePorts,
) -> int:
    """Edge. `shell.py phase-lane`: build the one phase a worker claimed (`harness.phase_lane`), under its epoch."""
    from core.cartridge import test_database_setting
    from harness import initiative_review, phase_lane, phase_pick
    from harness.checks import repo_checks
    from harness.cli_launch import _child_pids, _pgrep_children, lane_store_url, profile_storage_url
    from harness.epic import Ctx, resolve_default_ref
    from harness.epic_context import phase_goal
    from harness.store_scoped import open_scoped

    phase = (getattr(args, "phase", None) or [None])[0]
    if not (args.initiative and args.repo and phase and args.lane_worker and args.claim_epoch is not None and store):
        parser.error("phase-lane needs --initiative, --repo, --phase, --lane-worker, --claim-epoch and a store")
    try:
        initiative = workstore.read_initiative(args.initiative)
        provider = read_provider_profile(args.provider_profile)
        artifacts = artifacts_root(provider, os.environ, Path(args.runs_dir))
    except (workstore.WorkStoreError, ValueError, ImportError) as exc:
        print(f"phase-lane: {exc}", file=sys.stderr)
        return phase_lane.EXIT_FAILED
    repo = Path(args.repo)
    claim = phase_lane.LaneClaim(str(initiative.get("id")), phase, args.lane_worker, args.claim_epoch)
    threads = phase_lane.threads_for(store.conn, claim.worker, os.environ)
    task_workers, gate_workers = task_gate_workers(os.cpu_count() or 1, phase_lane.lanes_of(os.environ), threads)
    try:
        checks_text = (repo / ".agent-checks").read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        checks_text = ""
    try:
        default_ref = resolve_default_ref(repo, getattr(args, "base", None))
    except RuntimeError as exc:
        print(f"phase-lane: {exc}", file=sys.stderr)
        return phase_lane.EXIT_FAILED
    worktree_root = args.worktree_root or (cartridge.get("landing_areas") or {}).get("worktree_root", "~/worktrees")
    ctx = Ctx(
        repo=repo, cartridge=cartridge, runner=runner, specs=specs, run_id=run_id, date=args.date,
        max_parallel=threads, ledger_path=Path(args.ledger), provider_profile=_provider_profile_scope(args.provider_profile),
        runs_dir=Path(args.runs_dir), worktree_root=Path(str(worktree_root)).expanduser(), assume=args.assume,
        fix_attempts=0, initiative_id=claim.initiative, default_ref=default_ref, repo_checks=repo_checks(checks_text),
        check_levels=True,  # the phase model: each `.agent-checks` level at its own gate (the smoke is `_smoke`'s)
        store=store, test_database=cast("Mapping[str, str] | None", test_database_setting(cartridge)),
        # a task check's workers split the cores over every task build this machine runs at once; a gate check's over the lanes
        lane_workers=task_workers, gate_workers=gate_workers, environ=os.environ,
        pool=_pool_setting(enabled=not getattr(args, "no_pool", False), keep=getattr(args, "pool_keep", DEFAULT_POOL_KEEP),
                           worktree_root=worktree_root, landing_areas=cartridge.get("landing_areas")),
        artifacts=artifacts, file_follow_up=ports.file_follow_up,
    )
    url, _ = lane_store_url(profile_storage_url(provider, args.runs_dir))
    register_stack_dump(sys.stdout)
    # The lane's sockets find a dead peer within LANE_SOCKET_S; a store gone silent is found by the fence's bounded
    # check, which then abandons every connection of the lane's (`phase_lane.run_lane`).
    bound = phase_pick.LANE_SOCKET_S
    code = phase_lane.run_lane(
        ctx, claim, store.conn.bound_socket(bound), lambda: open_scoped(url).bound_socket(bound),
        list(initiative.get("items") or []),
        default_ref, lambda line: print(line, flush=True),
        lambda: phase_lane.terminate_groups(_child_pids(pgrep=_pgrep_children)),
        goal=(initiative_review.initiative_goal(initiative) if phase == initiative_review.QUEUE_PHASE
              else phase_goal(initiative, phase)),
        stop_new_children=lambda: phase_lane.terminate_groups(_child_pids(pgrep=_pgrep_children), groups_only=True),
        # A lane still at its work `LOST_EXIT_S` after it lost its claim kills the children that lead groups of their
        # own (checks, agents, pushes; never its own git in the shared checkout) and exits (`run_lane`).
        kill_children=lambda: phase_lane.terminate_groups(_child_pids(pgrep=_pgrep_children), groups_only=True,
                                                           sig=signal.SIGKILL),
    )
    print(f"phase-lane {run_id}: {claim.initiative}/{claim.phase} exit {code}")
    return code


def _run_graph(
    *,
    specs: dict[str, GraphSpec],
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    cartridge: Mapping[str, Any],
    runner: Any,
    run_id: str,
    store: Store | None = None,
    epoch: int | None = None,
    lease_name: str | None = None,
    ports: DecomposePorts | None = None,
) -> int:
    if args.graph == "phase-lane":
        assert ports is not None, "a phase lane started without the tools' ports"
        return _run_phase_lane(parser=parser, args=args, cartridge=cartridge, runner=runner, specs=specs,
                               run_id=run_id, store=store, ports=ports)

    if args.graph == "epic":
        # The whole initiative. The driver gates and records PER PHASE — phase
        # N+1's base depends on which merges the gate let into phase N's branch,
        # so one gate at the end would be deciding after the ground had already
        # been chosen. Everything below this block (policy split, gate, record)
        # is therefore already done by the time run_epic returns, and this
        # branch returns instead of falling through to do it twice.
        from harness.epic import run_epic, work_state_of

        if not args.initiative:
            parser.error("epic needs --initiative (a work/<initiative> directory)")
        if not args.repo:
            parser.error("epic needs --repo (the repository the initiative's work targets)")
        try:
            initiative = workstore.read_initiative(args.initiative)
        except workstore.WorkStoreError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        try:
            work_state = work_state_of(read_provider_profile(args.provider_profile))
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        try:
            artifacts = artifacts_root(read_provider_profile(args.provider_profile), os.environ, Path(args.runs_dir))
        except (ValueError, ImportError) as exc:
            print(f"artifacts: {exc}", file=sys.stderr)
            return 1
        headroom_usd, est_task_usd = _usage_bound(parser, args, runner)

        # Wired to stdout because that's the stream this branch's own status
        # lines (the "epic {run_id}: ..." summary below) already write to —
        # the run's log, for whatever is capturing this process's output.
        register_stack_dump(sys.stdout)

        worktree_root = args.worktree_root or (cartridge.get("landing_areas") or {}).get("worktree_root", "~/worktrees")
        pool = _pool_setting(
            enabled=not getattr(args, "no_pool", False),
            keep=getattr(args, "pool_keep", DEFAULT_POOL_KEEP),
            worktree_root=worktree_root,
            landing_areas=cartridge.get("landing_areas"),
        )
        result = run_epic(
            initiative=initiative,
            repo=Path(args.repo),
            cartridge=cartridge,
            runner=runner,
            specs=specs,
            run_id=run_id,
            date=args.date,
            max_parallel=_parallel_cap(parser, args, len(initiative.get("items") or [])),
            headroom_usd=headroom_usd,
            est_task_usd=est_task_usd,
            ledger_path=args.ledger,
            provider_profile=_provider_profile_scope(args.provider_profile),
            runs_dir=args.runs_dir,
            worktree_root=worktree_root,
            assume=args.assume,
            fix_attempts=args.fix_attempts,
            resume_from=args.resume_from,
            pool=pool,
            artifacts=artifacts,
            store=store,
            epoch=epoch,
            lease_name=lease_name,
            work_state=work_state,
            cores=os.cpu_count() or 1,
            environ=os.environ,
            base=getattr(args, "base", None),
            **({"only_phases": frozenset(args.phase)} if getattr(args, "phase", None) else {}),
        )
        totals = result.get("totals") or {}
        print(epic_summary_line(run_id, totals))
        cost_line = _initiative_cost_read(store, str(initiative.get("id") or ""))
        if cost_line is not None:
            print(cost_line)
        for entry in result.get("quarantined") or []:
            print(f"  quarantined {entry.get('grain')}: {entry.get('id')} — {entry.get('reason')}", file=sys.stderr)
        print(f"  phases   : recorded in the run store under {run_id}")
        print(f"  ledger   : {args.ledger}")
        for line in result.get("exit_summary") or []:
            print(f"  {line}", file=sys.stderr)
        return int(result.get("exit_code", 0))

    if args.graph == "sweep" and "sweep" not in specs:
        # Listed in `_build_parser`'s choices (docs/design/work-shape.md §1) so
        # the coxswain and this CLI agree the name exists, but
        # graphs/ops/sweep.py declares no SPEC yet, so it never lands in
        # `specs`. Refuse here, the same way `parser.error` refuses a missing
        # `--initiative` below, rather than let `specs[args.graph]` further
        # down raise a bare `KeyError` for a choice argparse just accepted.
        # Gated on `specs` (not just the literal name) so this refusal turns
        # itself off the day a later task gives sweep a real SPEC, instead of
        # outliving its own reason and blocking a working graph forever.
        parser.error("sweep is registered but has no SPEC yet (graphs/ops/sweep.py); not runnable standalone")

    # Set only by the generic single-graph branch below; the phase and cos
    # drivers build a synthetic result and do not honour --result-out.
    result_out: str | None = None

    if args.graph == "phase":
        # Not one graph run but many, one per unblocked task. The work store is
        # read HERE and the tasks handed in as arguments, because a graph that
        # reads the filesystem cannot be replayed.
        if not args.initiative:
            parser.error("phase needs --initiative (a work/<initiative> directory)")
        try:
            initiative = workstore.read_initiative(args.initiative)
        except workstore.WorkStoreError as exc:
            print(str(exc), file=sys.stderr)
            return 1

        # States of tasks in other initiatives, from the same load as the items:
        # a need on one is met only through this mapping.
        foreign = initiative.get("foreign") or {}
        # Resolved the way run_epic does, so an unmerged approved need is met at ticket and level, not at task.
        try:
            land_at = resolve_land_at(cartridge, initiative.get("land_at"))
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        phase_name = args.phase_name
        if phase_name is None:
            phase_name = next(
                (
                    p
                    for p in initiative["phases"]
                    if workstore.ready_tasks(initiative["items"], phase=p, foreign=foreign, land_at=land_at)
                ),
                None,
            )
        ready = (
            workstore.ready_tasks(initiative["items"], phase=phase_name, foreign=foreign, land_at=land_at)
            if phase_name
            else []
        )
        if not ready:
            print(f"nothing ready in {initiative['id']}" + (f" phase {phase_name}" if phase_name else ""))
            return 0

        max_parallel = _parallel_cap(parser, args, len(ready))
        print(f"phase {phase_name}: {len(ready)} task(s) ready, running up to {max_parallel} at once")
        print("  " + ", ".join(t["id"] for t in ready))
        results, proposals, failures = run_phase(
            lifecycle_run=specs["lifecycle"].run,
            tasks=ready,
            cartridge=cartridge,
            runner=runner,
            run_id=run_id,
            date=args.date,
            max_parallel=max_parallel,
        )
        for failure in failures:
            print(f"task failed: {failure}", file=sys.stderr)
        graph_name = _PHASE_PRINCIPAL
        result = {
            "run_id": run_id,
            "phase": phase_name,
            "tasks": [r.get("ticket") for r in results],
            "proposals": proposals,
            "totals": {"ready": len(ready), "completed": len(results), "failed": len(failures)},
        }
    elif args.graph == "cos" and not getattr(args, "docket", None):
        # The coxswain driver path. With --docket the cos graph runs alone
        # through the generic arm below — judgment only, nothing invoked. Without
        # it, the driver assembles the docket from what is actually readable
        # (intake queue, ledger, registry), runs the dispatch graph, and invokes
        # what it selected through the nested-invocation primitive, so every
        # dispatched proposal lands in the same policy/gate/record as any other.
        from harness.cos import CosError, assemble_docket, run_cos

        # `--runs-dir` is the same global flag every other arm already writes
        # manifests under; reusing it here (default: the real runs directory)
        # is safe because assemble_docket only counts a live `*.pid` as
        # in flight — everything else already down there is ignored.
        docket_args = _cos_docket_args(cartridge=cartridge, args=args)
        docket = assemble_docket(specs=specs, **docket_args)
        alerts = (
            json.loads(Path(args.alerts).read_text(encoding="utf-8")) if getattr(args, "alerts", None) else None
        )
        try:
            cos_out = run_cos(
                docket=docket,
                specs=specs,
                runner=runner,
                cartridge=cartridge,
                run_id=run_id,
                date=args.date,
                max_parallel=4 if args.max_parallel is None else args.max_parallel,  # cos keeps its old default of 4
                intake_root=docket_args["intake_root"],
                ledger_path=args.ledger,
                alerts=alerts,
            )
        except (ContractViolation, RunnerError, CosError) as exc:
            print(f"coxswain failed: {exc}", file=sys.stderr)
            return 1
        for failure in cos_out["failures"]:
            print(f"dispatched run failed: {failure}", file=sys.stderr)
        deferred = cos_out["deferred"]
        invoked = cos_out["invoked"]
        if invoked:
            picked = ", ".join(str(s.get("graph")) for s in invoked)
        elif deferred:
            picked = "nothing (at capacity)"
        else:
            picked = "nothing (idle)"
        print(f"coxswain dispatched: {picked}")
        if deferred:
            reasons = "; ".join(f"{d['graph']} ({d['reason']})" for d in deferred)
            print(f"coxswain deferred: {reasons}")
        if cos_out["consumed"]:
            print(f"intake consumed: {', '.join(cos_out['consumed'])}")
        graph_name = _COS_PRINCIPAL
        result = {
            "run_id": run_id,
            "date": args.date,
            "selections": cos_out["selections"],
            "results": cos_out["results"],
            "proposals": cos_out["proposals"],
            "consumed": cos_out["consumed"],
            "deferred": deferred,
            "totals": {
                "selected": len(cos_out["selections"]),
                "completed": len(cos_out["results"]),
                "failed": len(cos_out["failures"]),
                "consumed": len(cos_out["consumed"]),
                "deferred": len(deferred),
            },
        }
    else:
        spec = specs[args.graph]
        graph_name = spec.graph_name
        result_out = getattr(args, "result_out", None)
        if args.graph == "retro" and getattr(args, "ledger_rows", None) is None:
            # The rows retro reasons over default to the ledger this harness
            # already keeps. Explicit --ledger-rows still points it anywhere —
            # a retro over some other record is a legitimate ask — but the graph
            # itself never reads either; the harness does, right here.
            args.ledger_rows = str(args.ledger)
        graph_args: dict[str, Any] = {"run_id": run_id, "date": args.date, "cartridge": cartridge}
        graph_args.update(_materialise(spec, args, parser))
        if getattr(args, "repo", None):
            graph_args.setdefault("checkout", str(Path(args.repo).expanduser()))  # the readable repo the seats get
        if graph_name == _DECOMPOSE_GRAPH_NAME:
            if ports is None:
                parser.error("decompose needs the tools' store and route calls; start it through shell.py")
            trees = _decompose_repo_trees(
                read_provider_profile(args.provider_profile) if getattr(args, "provider_profile", None) else {},
                Path(getattr(runner, "cwd", None) or Path.cwd()),
                graph_args.get("checkout"),
                ports,
            )
            if trees:
                graph_args["repo_trees"] = trees
            # an explicit --open-initiatives file wins; otherwise the work store says what else is in flight
            if "open_initiatives" not in graph_args:
                others = _decompose_open_initiatives(cartridge, Path(getattr(runner, "cwd", None) or Path.cwd()))
                if others:
                    graph_args["open_initiatives"] = others
            if graph_args.get("open_initiatives") and "branch_added" not in graph_args:
                graph_args["branch_added"] = _decompose_branch_added(
                    cartridge,
                    graph_args["open_initiatives"],
                    Path(graph_args.get("checkout") or getattr(runner, "cwd", None) or Path.cwd()),
                    _decompose_initiative_meta(cartridge, Path(getattr(runner, "cwd", None) or Path.cwd())),
                )
        try:
            result = spec.run(graph_args, runner)
        except LintRefusal as exc:
            # Recorded before the exit, so the run says why it refused; the exit itself is the same as below.
            _record_refusal(store, run_id, exc)
            print(f"{graph_name} failed: {exc}", file=sys.stderr)
            return 1
        except (ContractViolation, RunnerError) as exc:
            # A contract violation or a dead runner is a bad invocation, and it
            # is reported as one. Anything else is a bug in this code and is
            # allowed to raise with its traceback intact rather than be
            # flattened into "failed".
            print(f"{graph_name} failed: {exc}", file=sys.stderr)
            return 1

    provider_profile = _provider_profile_scope(args.provider_profile)
    proposals = result.get("proposals", [])

    # The check arm. Only when --repo names the project this change targets,
    # and only for the single-graph lifecycle path — the epic driver arriving
    # separately owns fanning this out across a phase's per-task results. It
    # runs BEFORE the policy and the gate see anything: evidence attached
    # after the decision is already made is decoration, not evidence.
    if args.repo and args.graph == "lifecycle" and result.get("build", {}).get("patch"):
        worktree = _lifecycle_worktree(args, cartridge, run_id)
        targets = [p for p in proposals if p.get("kind") == "draft_pr_create"]

        wt_ok, wt_detail = create_worktree(Path(args.repo), worktree, branch=f"agents/{run_id}")
        if not wt_ok:
            print(f"\nworktree FAILED for agents/{run_id}: {wt_detail}", file=sys.stderr)
            for item in targets:
                item.setdefault("evidence", []).append({"check": "patch_apply", "output": f"FAIL — {wt_detail}"})
        else:
            ok, detail = apply_patch(result["build"]["patch"], worktree)
            print(f"\npatch {'applied in' if ok else 'FAILED to apply in'} {worktree}")
            if not ok:
                print(f"  {detail}", file=sys.stderr)
                for item in targets:
                    item.setdefault("evidence", []).append({"check": "patch_apply", "output": f"FAIL — {detail}"})
            else:
                evidence_rows = [{"check": "patch_apply", "output": f"ok — applied in {worktree}"}]
                checks_config = (cartridge.get("landing_areas") or {}).get("checks") or []
                if not checks_config:
                    print("no checks configured; the gate decides on review evidence alone")
                else:
                    check_results = _run_worktree_checks(
                        worktree, checks_config, Path(args.runs_dir) / run_id / "checks"
                    )
                    result["checks"] = check_results
                    for r in check_results:
                        print(f"  check {r['name']}: {'pass' if r['passed'] else 'FAIL'} (exit {r['exit_code']})")
                    print(f"  checks overall: {'all passed' if all_passed(check_results) else 'FAILURES present'}")
                    evidence_rows.extend(checks_evidence(check_results))
                for item in targets:
                    item.setdefault("evidence", []).extend(evidence_rows)

    # Escalation, from the patch's paths alone. Here because it must land AFTER
    # the graph named its kinds and the check arm attached its verdict — the
    # gate should see the tests' opinion of a governance change too — and
    # BEFORE the policy split, which is the only window where no streak on a
    # mundane kind can carry an edit to the rules past the gate.
    if args.graph == "phase":
        escalated: list[dict[str, Any]] = []
        for r in results:
            slice_, hits = escalate_self_modification(
                r.get("proposals", []),
                patch=r.get("build", {}).get("patch") or "",
                cartridge=cartridge,
                ledger_path=args.ledger,
            )
            r["proposals"] = slice_
            if hits:
                print(_governance_line(hits, label=str(r.get("ticket") or "task")))
            escalated.extend(slice_)
        proposals = result["proposals"] = escalated
    elif result.get("build", {}).get("patch"):
        proposals, hits = escalate_self_modification(
            proposals, patch=result["build"]["patch"], cartridge=cartridge, ledger_path=args.ledger
        )
        result["proposals"] = proposals
        if hits:
            print(_governance_line(hits))

    # Consult the policy BEFORE the human sees anything. Without this the gate
    # asks about every kind forever, no streak is ever spent, and the whole
    # earned-autonomy argument is decoration.
    # With a store the streaks come from its shared ledger table, so every host earns and spends one streak.
    auto, gated = split_by_policy(
        proposals, cartridge=cartridge, ledger_path=args.ledger, provider_profile=provider_profile, store=store
    )

    if graph_name == _DECOMPOSE_GRAPH_NAME:
        _make_phase_dirs(
            Path(getattr(runner, "cwd", None) or Path.cwd()),
            _decompose_phase_dirs(proposals, cartridge, graph_args.get("initiative_id")),
        )

    auto_applied: list[dict[str, Any]] = []
    for item in auto:
        ok, detail = auto_apply(item, cartridge=cartridge, runner=runner)
        if ok:
            print(f"auto-applied {item['kind']} -> {item['target']}: {detail}")
            auto_applied.append(item)
        else:
            # Cleared by policy but nothing here can execute it. It goes to the
            # gate rather than being reported as done.
            print(f"auto-eligible but not executed ({detail}); sending to the gate", file=sys.stderr)
            gated.append(item)

    decisions, human_minutes = gate(gated, assume=args.assume)
    diffs = apply_decisions(decisions, cartridge=cartridge, runner=runner)

    # Settled straight after the arms, before the patch, manifest and ledger work, so the window in which a
    # task file exists and its row does not is as short as the run can make it. The closing line waits for the end.
    closing, missing, unfiled = "", 0, 0
    if graph_name == _DECOMPOSE_GRAPH_NAME:
        # A decompose without its ports was refused before the graph ran; one here would leave files with no rows.
        assert ports is not None, "a decompose reached its settle without the tools' ports"
        closing, missing = _settle_decompose(
            proposals, diffs, auto_applied,
            cartridge=cartridge, graph_args=graph_args, runner=runner, runs_dir=Path(args.runs_dir), ports=ports,
        )  # fmt: skip
    if graph_name == _DECOMPOSE_GRAPH_NAME and not missing and approved_task_ids(proposals, diffs, auto_applied):
        assert ports is not None, "a decompose reached its follow-ups without the tools' ports"
        root = Path(getattr(runner, "cwd", None) or Path.cwd())
        unfiled = _file_decompose_follow_ups(
            result,
            initiative=graph_args.get("initiative_id") or root.name,
            workspace=root,
            runs_dir=Path(args.runs_dir),
            date=args.date,
            file_follow_up=ports.file_follow_up,
        )

    # A build patch is applied only after the gate approved the work it belongs
    # to. Skipped when --repo already ran the check arm above: the work is
    # already applied in a real worktree, and applying it again into the old
    # scratch dir would be redundant at best and misleading at worst.
    if not args.repo and args.graph == "lifecycle" and result.get("build", {}).get("patch"):
        approved = any(d["decision"] == "approved" for d in diffs)
        if approved:
            worktree = _lifecycle_worktree(args, cartridge, run_id)
            ok, detail = apply_patch(result["build"]["patch"], worktree)
            print(f"\npatch {'applied in' if ok else 'FAILED to apply in'} {worktree}")
            if not ok:
                print(f"  {detail}", file=sys.stderr)

    ts = datetime.now(UTC).isoformat()
    manifest = build_manifest(
        run_id=run_id,
        ts=ts,
        principal=graph_name,
        cartridge=cartridge,
        provider_profile=provider_profile,
        proposals=proposals,
        gate_diffs=diffs,
        human_minutes=human_minutes,
        totals={**result.get("totals", {}), "auto_applied": len(auto_applied), "gated": len(gated)},
    )
    append_ledger(manifest, ledger_path=args.ledger)
    if store is not None:
        _record_run_to_store(store, manifest, diffs, graph_name=graph_name, ledger_path=args.ledger)

    if result_out:
        Path(result_out).parent.mkdir(parents=True, exist_ok=True)
        Path(result_out).write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")

    # And then what the run itself established, on the same clock as the
    # manifest. This lands AFTER the manifest is recorded because it is a post-hoc verdict on
    # a run already recorded, not a second opinion on the gate.
    _observe_trap_failures(
        result,
        graph_name=graph_name,
        ts=ts,
        cartridge=cartridge,
        provider_profile=provider_profile,
        ledger_path=args.ledger,
    )

    # A decompose run's whole point is the task item_create it proposes. An
    # approved item_create that never actually landed (the arm refused, or
    # nothing executed it) means the intake was never decomposed, so the run
    # ends failed here rather than reporting the gate's approval as success.
    if graph_name == _DECOMPOSE_GRAPH_NAME:
        print(closing, file=sys.stderr if missing else sys.stdout)
        reason = unexecuted_item_create_reason(diffs)
        if reason is not None:
            print(f"decompose failed: no task item_create was executed: {reason}", file=sys.stderr)
            return 1
        if missing or unfiled:
            return 1

    print(f"\nrecorded {run_id}: {len(auto_applied)} auto-applied, {len(diffs)} gated decision(s), {len(proposals)} proposal(s)")
    print(f"  manifest: recorded in the run store under {run_id}")
    if result_out:
        print(f"  result  : {result_out}")
    print(f"  ledger  : {args.ledger}")
    return 0
