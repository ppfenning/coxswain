"""`cox route store-fill`: fill the store's work_items from the workspace files.

The plan is pure: `plan_fill` takes the rows `queue_rows.parse_item` built and the rows the store holds, and returns
the writes. Reading files and calling `run_store` is the edge's job, at the bottom of this module.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from agent_tools import queue_rows, run_store

Row = queue_rows.Row

# The fields a file can supply to a row that lacks them. state, needs and priority are never here: the store owns them.
_FILLABLE = ("kind", "phase", "title", "surfaces", "body", "extra")
_CLAIM_KEYS = ("holder", "epoch", "expires_at")  # store-only columns; a write never carries them
_UNREADABLE = "store-fill: the store could not be read; nothing written"


@dataclass(frozen=True)
class Plan:
    writes: tuple[Row, ...]
    inserted: int
    filled: int
    unchanged: int
    warnings: tuple[str, ...] = ()


def dropped_need_warnings(inserted: Sequence[Row], known: Sequence[Row]) -> tuple[str, ...]:
    """One line per need of an inserted row that names a task `known` holds as dropped: the need can never be met."""
    dropped = frozenset(str(row["task_id"]) for row in known if row.get("state") == "dropped")
    return tuple(
        f"warning: {row['initiative']}/{row['task_id']} needs {need}, a dropped task"
        for row in inserted
        for need in row.get("needs") or ()
        if str(need) in dropped
    )


def _key(row: Row) -> tuple[str, str]:
    return row["initiative"], row["task_id"]


def _filled(parsed: Row, stored: Row) -> Row | None:
    """The stored row with each missing (None) field taken from `parsed`; None when nothing is missing.
    An empty parsed value is not taken: a store that reads "" or {} back as None would refill it on every run."""
    gaps = {field: parsed[field] for field in _FILLABLE if stored.get(field) is None and parsed.get(field)}
    if not gaps:
        return None
    return {**{k: v for k, v in stored.items() if k not in _CLAIM_KEYS}, **gaps}


def _live(row: Row) -> bool:
    """A dropped initiative is gone: it must not re-claim a requeued intake. No state, or any other state, is live."""
    return row.get("state") != "dropped"


def intake_state(intake_id: str, initiative_ids: frozenset[str]) -> tuple[str, dict[str, str]]:
    """An intake whose id names an existing initiative is decomposed and links to it; any other stays queued."""
    return ("decomposed", {"initiative": intake_id}) if intake_id in initiative_ids else ("queued", {})


def initiative_ids(existing: list[Row]) -> frozenset[str]:
    return frozenset(row["task_id"] for row in existing if row.get("kind") == "initiative" and _live(row))


def _linked(row: Row, ids: frozenset[str]) -> Row:
    """A new queued intake row linked to its initiative, or the row unchanged: a done intake stays done."""
    if row.get("kind") != "intake" or row.get("state") != "queued":
        return row
    state, extra = intake_state(row["task_id"], ids)
    return {**row, "state": state, "extra": {**(row.get("extra") or {}), **extra}}


def _intake_match(row: Row, initiatives: Sequence[Row]) -> Row | None:
    """The first initiative whose id is the intake's id, or whose `extra.intake` path has it as its stem (route.initiative_repo's rule)."""
    return next(
        (
            i for i in initiatives
            if i.get("kind") == "initiative"
            and _live(i)
            and (
                i["task_id"] == row["task_id"]
                or Path(str((i.get("extra") or {}).get("intake") or "")).stem == row["task_id"]
            )
        ),
        None,
    )


def intake_links(stored: Sequence[Row], initiatives: Sequence[Row]) -> tuple[Row, ...]:
    """Each stored queued intake with no initiative link, decomposed and linked to its matching initiative; no match, no row."""
    pairs = [
        (row, _intake_match(row, initiatives))
        for row in stored
        if row.get("kind") == "intake" and row.get("state") == "queued" and not (row.get("extra") or {}).get("initiative")
    ]
    return tuple(
        {
            **{k: v for k, v in row.items() if k not in _CLAIM_KEYS},
            "state": "decomposed",
            "extra": {**(row.get("extra") or {}), "initiative": match["task_id"]},
        }
        for row, match in pairs
        if match is not None
    )


def plan_fill(parsed: list[Row], existing: list[Row], lane_model: str = queue_rows.DEFAULT_LANE_MODEL) -> Plan:
    """Insert a row the store lacks; fill only the missing content of one it has; link a stored queued intake to its
    initiative, one write per row. First row per key wins, so `intake/x.md` and `intake/done/x.md` cannot overwrite each other.

    `lane_model` is stamped on an inserted initiative row whose file names none (`queue_rows.stamp_lane_model`): the
    insert is the decompose's first write. A row the store holds is never restamped, so a repeat fill writes nothing."""
    first_at = {_key(row): i for i, row in reversed(list(enumerate(parsed)))}
    deduped = [row for i, row in enumerate(parsed) if first_at[_key(row)] == i]
    stored = {_key(row): row for row in existing}
    known = [*existing, *(row for row in deduped if _key(row) not in stored)]
    ids = initiative_ids(known)
    outcomes = [
        ("inserted", queue_rows.stamp_lane_model(_linked(row, ids), lane_model))
        if _key(row) not in stored else ("filled", _filled(row, stored[_key(row)]))
        for row in deduped
    ]
    filled_rows = {_key(write): write for tag, write in outcomes if tag == "filled" and write is not None}
    links = intake_links([filled_rows.get(_key(row), row) for row in existing], known)
    linked_keys = frozenset(_key(link) for link in links)
    base = tuple(write for _, write in outcomes if write is not None and _key(write) not in linked_keys)
    writes = (*base, *links)
    inserted = sum(tag == "inserted" for tag, _ in outcomes)
    written_keys = frozenset(_key(write) for write in writes)
    unchanged = sum(_key(row) not in written_keys for row in deduped)
    warnings = dropped_need_warnings([write for tag, write in outcomes if tag == "inserted" and write is not None], known)
    return Plan(writes, inserted, len(writes) - inserted, unchanged, warnings)


def shape_of(parts: tuple[str, ...]) -> tuple[str, tuple[str, ...]] | None:
    """(`kind`, `path_parts`) for parse_item from a workspace-relative path, or None outside work/ and intake/."""
    if len(parts) == 3 and parts[0] == "work" and parts[2] == "initiative.md":
        return "initiative", parts[1:]
    if len(parts) == 4 and parts[0] == "work":
        return "task", parts[1:]
    if len(parts) in (2, 3) and parts[0] == "intake":
        return "intake", parts[1:]
    return None


def parse_workspace(files: list[tuple[tuple[str, ...], str]]) -> tuple[list[Row], int]:
    """The rows parse_item builds from `(path_parts, text)` pairs, and how many files gave none.
    parse_item has no shape for intake/held/, so those files land in the skipped count."""
    rows = [
        None if (shape := shape_of(parts)) is None else queue_rows.parse_item(*shape, text) for parts, text in files
    ]
    return [row for row in rows if row is not None], sum(row is None for row in rows)


def inserted_texts(files: list[tuple[tuple[str, ...], str]], existing: list[Row]) -> dict[str, str]:
    """Pure: workspace-relative path to text for each file whose row the fill inserts, first file per key as
    `plan_fill` takes it. Such a file is the store's own copy of the row: a decompose wrote it, so it is recorded
    as the workspace's export baseline and a later store change rewrites it instead of holding it as a hand edit."""
    stored = {_key(row) for row in existing}
    texts: dict[str, str] = {}
    seen: set[tuple[str, str]] = set()
    for parts, text in files:
        shape = shape_of(parts)
        row = None if shape is None else queue_rows.parse_item(*shape, text)
        if row is None or _key(row) in stored or _key(row) in seen:
            continue
        seen.add(_key(row))
        texts["/".join(parts)] = text
    return texts


def _record_inserted(ws: Path, files: list[tuple[tuple[str, ...], str]], existing: list[Row]) -> None:
    """Edge: record the files whose rows were just inserted as the workspace's export baseline."""
    from agent_tools import queue_export  # imported here: queue_export reads shape_of from this module

    texts = inserted_texts(files, existing)
    if texts:
        queue_export.record_written(ws, texts)


def stale_exports(files: list[tuple[tuple[str, ...], str]], existing: list[Row], record: dict[str, str], blob: Callable[[str], str]) -> list[str]:
    """Pure: the workspace-relative paths that are this machine's own exported copy of a row the store no longer
    holds: the file names no stored row, and its text is exactly what an export last recorded writing there.
    A file nobody exported (a new intake someone wrote here) or one edited since is never listed."""
    stored = {_key(row) for row in existing}
    stale = []
    for parts, text in files:
        path = "/".join(parts)
        shape = shape_of(parts)
        row = None if shape is None else queue_rows.parse_item(*shape, text)
        if row is not None and _key(row) not in stored and record.get(path) == blob(text):
            stale.append(path)
    return stale


def format_summary(plan: Plan, skipped: int) -> str:
    summary = f"inserted {plan.inserted}, filled {plan.filled}, unchanged {plan.unchanged}, skipped {skipped}"
    return "\n".join((summary, *plan.warnings))


def _read_store(runs_dir: Path) -> list[Row] | None:
    """Edge. None when the store cannot be opened or read; [] only for a store that opened and holds no rows.
    `read_queue` returns [] for both, so the store is opened and counted first, and rows missing from a
    counted store mean the read failed."""
    try:
        conn = run_store.connect_readonly(runs_dir)
        if conn is None:
            return None
        try:
            held = conn.execute("SELECT COUNT(*) AS n FROM work_items").fetchone()["n"]
        finally:
            conn.close()
    except Exception:  # an absent table, an unreachable Postgres or a missing driver all mean unreadable
        return None
    rows = run_store.read_queue(runs_dir)
    return None if held and not rows else rows


def _workspace_files(ws: Path) -> list[tuple[tuple[str, ...], str]]:
    """Edge. `(path_parts, text)` for every initiative.md, ticket and intake file, held and done included.
    A file that cannot be read as text is left out, so it counts as skipped."""
    paths = sorted(
        p
        for pattern in ("work/*/initiative.md", "work/*/*/*.md", "intake/*.md", "intake/done/*.md", "intake/held/*.md")
        for p in ws.glob(pattern)
    )
    texts = [(p.relative_to(ws).parts, _text_or_none(p)) for p in paths]
    return [(parts, text) for parts, text in texts if text is not None]


def _text_or_none(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def fill_workspace(ws: Path, prune_stale: bool = False) -> str:
    """Edge. Insert or fill the store's rows from `ws`'s files and return the summary line. Raises RuntimeError when the
    store cannot be read or refuses a row, so a caller about to export (and delete files with no row) stops instead.

    With `prune_stale` (a workspace that is only this machine's copy of the store), a file that is an unchanged
    exported copy of a row the store has since dropped is deleted first, so a stale machine never puts the row back.

    Under the workspace lock (`workspace_lock`); a lock held past its bound raises `WorkspaceBusy`, a RuntimeError."""
    from agent_tools import workspace_lock

    with workspace_lock.held(ws, "fill"):
        return _fill(ws, prune_stale)


def _fill(ws: Path, prune_stale: bool) -> str:
    runs_dir = ws / "runs"
    existing = _read_store(runs_dir)
    if existing is None:
        raise RuntimeError(_UNREADABLE)
    files = _workspace_files(ws)
    if prune_stale and existing:  # no rows at all reads as a store that is not there yet, never as "everything was dropped"
        from agent_tools import queue_export  # imported here: queue_export reads shape_of from this module

        gone = set(stale_exports(files, existing, queue_export.read_baseline_record(ws), queue_export.blob_hash))
        for path in sorted(gone):
            (ws / path).unlink(missing_ok=True)
        files = [(parts, text) for parts, text in files if "/".join(parts) not in gone]
    parsed, skipped = parse_workspace(files)
    plan = plan_fill(parsed, existing)
    for row in plan.writes:
        detail = run_store.upsert_row_detail(runs_dir, row)
        if detail:
            raise RuntimeError(f"store-fill: store refused {row['initiative']}/{row['task_id']}: {detail}")
    _record_inserted(ws, files, existing)
    return format_summary(plan, skipped)


def main(a: argparse.Namespace) -> int:
    """Exits 2 without writing when the store cannot be read, and the moment a row fails to upsert."""
    from agent_tools import cli, cli_route_sync  # lazy: cli's table names this module as a handler

    ws = cli._route_import_workspace(a)
    if isinstance(ws, str):
        print(f"store-fill: {ws}")
        return 2
    runs_dir = ws / "runs"
    existing = _read_store(runs_dir)
    if existing is None:
        print(_UNREADABLE)
        return 2
    if not (ws / "work").is_dir() and not (ws / "intake").is_dir():
        print(f"store-fill: no work/ or intake/ under {ws}; pass --workspace or set workspace_dir in the profile")
        return 2
    files = _workspace_files(ws)
    parsed, skipped = parse_workspace(files)
    plan = plan_fill(parsed, existing, cli_route_sync._lane_model_for(a))
    for written, row in enumerate(plan.writes):
        detail = run_store.upsert_row_detail(runs_dir, row)
        if detail:
            print(f"store-fill: store refused {row['initiative']}/{row['task_id']}: {detail}")
            print(f"store-fill: wrote {written} of {len(plan.writes)} rows before the refusal")
            return 2
    _record_inserted(ws, files, existing)
    print(format_summary(plan, skipped))
    return 0
