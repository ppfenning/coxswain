"""Turns harness records into run-record table rows, and writes them once.

The builders are pure: plain data in, plain row dicts out, no clock and no I/O. JSON
columns hold Python values in a row; `Store` encodes them with `json_text` at the edge.
Booleans are 0/1, and anything a record does not carry is None.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from harness.store_dialect import POSTGRES, Connection, JsonObject, insert_ignore, json_load, json_text, upsert
from harness.store_types import TaskRecordWriteRow, WorkItemWriteRow

log = logging.getLogger(__name__)

Row = dict[str, object]

# Table to primary key, as harness/store_ddl_0001.py declares them.
KEYS: dict[str, tuple[str, ...]] = {
    "runs": ("run_id",),
    "phases": ("run_id", "phase_id"),
    "tasks": ("run_id", "task_id"),
    "task_records": ("run_id", "phase_id", "task_id"),
    "work_items": ("initiative", "task_id"),
    "attempts": ("run_id", "task_id", "seq"),
    "node_calls": ("call_id",),
    "ledger": ("row_hash",),
    "gate_decisions": ("run_id", "phase_id", "seq"),
    "leases": ("name",),
}

RUN_KEYS = ("principal", "cartridge_sha", "cartridge_team", "overlay_sha", "provider_profile")
_CALL_KEYS = (
    "task_id",
    "role",
    "tier",
    "cost_usd",
    "ceiling_usd",
    "ceiling_source",
    "turns",
    "duration_ms",
    "input_tokens",
    "cache_read_tokens",
    "cache_creation_tokens",
    "input_total",
    "output_tokens",
    "ts",
)
_CALL_RENAMED = ("id", "model", "ok")
_DECISION_KEYS = (
    "requested_tier",
    "chosen_tier",
    "model_id",
    "claude_code_version",
    "router_tier",
    "router_reason",
    "ticket_key",
    "outcome_key",
    "system_one_confidence",
)
_LEDGER_KEYS = (
    "run_id",
    "ts",
    "principal",
    "kind",
    "risk",
    "outcome",
    "cartridge_sha",
    "provider_profile",
    "schema_tag",
)
_GATE_KEYS = ("kind", "target", "decision", "risk", "outcome")
_GATE_FLAGS = ("applied", "edited")


def _pick(src: Mapping[str, object], keys: Sequence[str]) -> Row:
    return {k: src.get(k) for k in keys}


def _flag(value: bool | None) -> int | None:
    return None if value is None else int(value)


def _rest(src: Mapping[str, object], known: Sequence[str]) -> Row | None:
    """The keys of `src` outside `known`, or None when there are none."""
    extra = {k: v for k, v in src.items() if k not in known}
    return extra or None


def _params(row: Mapping[str, object]) -> list[object]:
    """Row values in column order, with each non-None *_json value encoded as text."""
    return [json_text(v) if c.endswith("_json") and v is not None else v for c, v in row.items()]


def merge_outcome(record: Mapping[str, object] | None, outcome: Mapping[str, object]) -> dict[str, object]:
    """A new record with `outcome` under the key 'outcome'; a null or empty record starts from {}."""
    return {**(record or {}), "outcome": dict(outcome)}


def split_phase_id(run_id: str) -> tuple[str, str]:
    """Split 'run:phase' at the first colon. A run-level id has phase '', never None: phase_id is a key column."""
    run, _, phase = run_id.partition(":")
    return run, phase


def run_row(record: Mapping[str, object], launch: Mapping[str, object] | None = None, *, host: str | None = None) -> Row:
    """`host` is passed in, never read from `launch` (written by tools) or from the machine: this stays pure."""
    launched = launch or {}
    return {
        "run_id": record["run_id"],
        **_pick(record, RUN_KEYS),
        "launched_by": launched.get("launched_by"),
        "launched_at": launched.get("at"),
        "graph_id": launched.get("graph_id"),
        "host": host,
        "started_at": None,
        "ended_at": None,
        "status": None,
        "record_json": dict(record),
    }


def phase_row(record: Mapping[str, object]) -> Row:
    run_id, phase_id = split_phase_id(cast(str, record["run_id"]))
    return {
        "run_id": run_id,
        "phase_id": phase_id,
        **_pick(record, ("ts", "principal", "human_minutes")),
        "totals_json": record.get("totals"),
        "record_json": dict(record),
    }


def task_row(run_id: str, phase_id: str, task_id: str, state: str, updated_at: str) -> Row:
    return {"run_id": run_id, "phase_id": phase_id, "task_id": task_id, "state": state, "updated_at": updated_at}


def task_record_row(run_id: str, phase_id: str, task_id: str, record: Mapping[str, object], updated_at: str) -> TaskRecordWriteRow:
    return {
        "run_id": run_id,
        "phase_id": phase_id,
        "task_id": task_id,
        "record_json": cast(JsonObject, dict(record)),
        "updated_at": updated_at,
    }


def work_item_row(
    initiative: str,
    task_id: str,
    phase: str,
    state: str,
    needs: Sequence[str],
    updated_at: str,
    updated_by: str,
) -> WorkItemWriteRow:
    """A work_items row; needs stays a list here and `_params` encodes it into needs_json."""
    return {
        "initiative": initiative,
        "task_id": task_id,
        "phase": phase,
        "state": state,
        "needs_json": list(needs),
        "updated_at": updated_at,
        "updated_by": updated_by,
    }


def upsert_work_item(
    conn: Connection,
    initiative: str,
    task_id: str,
    phase: str,
    state: str,
    needs: Sequence[str],
    updated_at: str,
    updated_by: str,
) -> int:
    """Save a work item, replacing phase, state, needs_json, updated_at and updated_by when the key is there."""
    row = work_item_row(initiative, task_id, phase, state, needs, updated_at, updated_by)
    sql = upsert(conn.dialect, "work_items", list(row), KEYS["work_items"])
    return conn.execute(sql, _params(row))


def record_merge(conn: Connection, initiative: str, task_id: str, commit: str, updated_at: str, updated_by: str) -> int:
    """Stamp the commit an approved task was merged at; rows changed, 0 for no such row or the same commit again.

    Raises ValueError when the row's state is not approved. Updates the existing row only, never inserts.
    """
    mark = conn.dialect.placeholder
    lock = " FOR UPDATE" if conn.dialect is POSTGRES else ""
    with conn.transaction():
        found = conn.query_one(
            f"SELECT state FROM work_items WHERE initiative = {mark} AND task_id = {mark}{lock}",
            (initiative, task_id),
        )
        if found is None:
            return 0
        if found[0] != "approved":
            raise ValueError(f"cannot record a merge for {initiative}/{task_id}: state is {found[0]!r}, not 'approved'")
        sql = (
            f"UPDATE work_items SET merged_commit = {mark}, updated_at = {mark}, updated_by = {mark} "
            f"WHERE initiative = {mark} AND task_id = {mark} AND state = 'approved' "
            f"AND (merged_commit IS NULL OR merged_commit <> {mark})"
        )
        changed = conn.execute(sql, [commit, updated_at, updated_by, initiative, task_id, commit])
        if changed == 0:
            recheck = conn.query_one(
                f"SELECT state FROM work_items WHERE initiative = {mark} AND task_id = {mark}",
                (initiative, task_id),
            )
            if recheck is not None and recheck[0] != "approved":
                raise ValueError(
                    f"cannot record a merge for {initiative}/{task_id}: state is {recheck[0]!r}, not 'approved'"
                )
        return changed


def record_handoff(
    conn: Connection, initiative: str, task_id: str, handoff: object, updated_at: str, updated_by: str
) -> int:
    """Store a task's handoff record as JSON; rows changed, 0 for no such row or the same handoff again.

    Updates the existing row only, never inserts.
    """
    mark = conn.dialect.placeholder
    text = json_text(handoff)
    sql = (
        f"UPDATE work_items SET handoff_json = {mark}, updated_at = {mark}, updated_by = {mark} "
        f"WHERE initiative = {mark} AND task_id = {mark} AND (handoff_json IS NULL OR handoff_json <> {mark})"
    )
    return conn.execute(sql, [text, updated_at, updated_by, initiative, task_id, text])


def task_cause(record: Mapping[str, object]) -> tuple[str | None, str | None]:
    """The (cause, cause_why) a task record carries; None for each one it does not."""
    return cast("str | None", record.get("cause")), cast("str | None", record.get("cause_why"))


def attempt_row(
    run_id: str,
    task_id: str,
    seq: int,
    phase_id: str,
    kind: str,
    reason: str | None,
    ts: str,
    *,
    cause: str | None = None,
    cause_why: str | None = None,
) -> Row:
    return {
        "run_id": run_id,
        "task_id": task_id,
        "seq": seq,
        "phase_id": phase_id,
        "kind": kind,
        "reason": reason,
        "ts": ts,
        "cause": cause,
        "cause_why": cause_why,
    }


def call_row(
    call: Mapping[str, object],
    decision: Mapping[str, object] | None = None,
    *,
    run_id: str,
    seq: int,
    phase_id: str | None = None,
) -> Row:
    """One node_calls row. `decision` has the shape of CallDecision.to_row and is kept whole in decision_json.

    model_alias is the call's own `model`; model_id is the decision's. A decision's `reason` is
    decision_reason and its `system_one_answer` is system_one_prediction. Call keys with no
    column of their own go to detail_json.
    """
    chosen = decision or {}
    return {
        "call_id": call.get("id"),
        "run_id": run_id,
        "seq": seq,
        "phase_id": phase_id,
        **_pick(call, _CALL_KEYS),
        "model_alias": call.get("model"),
        "ok": _flag(cast("bool | None", call.get("ok"))),
        **_pick(chosen, _DECISION_KEYS),
        "decision_reason": chosen.get("reason"),
        "system_one_prediction": chosen.get("system_one_answer"),
        "decision_json": dict(chosen) if decision is not None else None,
        "detail_json": _rest(call, (*_CALL_KEYS, *_CALL_RENAMED)),
    }


def ledger_row(entry: Mapping[str, object], *, epoch: int | None = None) -> Row:
    """row_hash is sha256 of the canonical row without row_hash and epoch, so a rerun under a new epoch is the same row."""
    body = {**_pick(entry, _LEDGER_KEYS), "row_json": dict(entry)}
    return {**body, "row_hash": hashlib.sha256(json_text(body).encode()).hexdigest(), "epoch": epoch}


def gate_rows(
    run_id: str, phase_id: str, decisions: Sequence[Mapping[str, object]], *, epoch: int | None = None
) -> list[Row]:
    """One row per decision, seq being its index. A run-level list passes phase_id ''."""
    return [
        {
            "run_id": run_id,
            "phase_id": phase_id,
            "seq": i,
            **_pick(d, _GATE_KEYS),
            **{k: _flag(cast("bool | None", d.get(k))) for k in _GATE_FLAGS},
            "epoch": epoch,
            "detail_json": _rest(d, (*_GATE_KEYS, *_GATE_FLAGS)),
        }
        for i, d in enumerate(decisions)
    ]


@dataclass(frozen=True)
class Store:
    """The edge: inserts built rows, skipping any whose primary key is already present.

    Each `record_*` returns the rows actually inserted, 0 on a rerun. `epoch` is stored on
    ledger and gate rows; the other tables have no epoch column, so it is accepted and unused there.
    """

    conn: Connection

    def insert_row(self, table: str, row: Mapping[str, object]) -> int:
        sql = insert_ignore(self.conn.dialect, table, list(row), KEYS[table])
        return self.conn.execute(sql, _params(row))

    def record_run(
        self,
        record: Mapping[str, object],
        launch: Mapping[str, object] | None = None,
        epoch: int | None = None,
        *,
        host: str | None = None,
    ) -> int:
        return self.insert_row("runs", run_row(record, launch, host=host))

    def finish_run(self, run_id: str, ended_at: str, status: str) -> int:
        """Stamp how a run ended. Returns the rows changed; the same values twice is harmless."""
        mark = self.conn.dialect.placeholder
        sql = f"UPDATE runs SET ended_at = {mark}, status = {mark} WHERE run_id = {mark}"
        return self.conn.execute(sql, (ended_at, status, run_id))

    def record_outcome(self, run_id: str, outcome: Mapping[str, object]) -> bool:
        """Merge `outcome` into the run's record_json. False, logged, on any failure or a missing run; never raises."""
        mark = self.conn.dialect.placeholder
        try:
            with self.conn.transaction():
                row = self.conn.query_one(f"SELECT record_json FROM runs WHERE run_id = {mark}", (run_id,))
                if row is None:
                    log.error("record_outcome: no run %r to record an outcome on", run_id)
                    return False
                merged = merge_outcome(cast("Mapping[str, object] | None", json_load(row[0])), outcome)
                sql = f"UPDATE runs SET record_json = {mark} WHERE run_id = {mark}"
                self.conn.execute(sql, (json_text(merged), run_id))
            return True
        except Exception:
            log.exception("record_outcome: could not write the outcome for run %r", run_id)
            return False

    def record_phase(self, record: Mapping[str, object], epoch: int | None = None) -> int:
        return self.insert_row("phases", phase_row(record))

    def record_task(
        self, run_id: str, phase_id: str, task_id: str, state: str, updated_at: str, epoch: int | None = None
    ) -> int:
        return self.insert_row("tasks", task_row(run_id, phase_id, task_id, state, updated_at))

    def record_task_record(
        self, run_id: str, phase_id: str, task_id: str, record: Mapping[str, object], updated_at: str
    ) -> int:
        """Save a task's record, replacing record_json and updated_at when the key is already there."""
        row = task_record_row(run_id, phase_id, task_id, record, updated_at)
        sql = upsert(self.conn.dialect, "task_records", list(row), KEYS["task_records"])
        return self.conn.execute(sql, _params(row))

    def record_attempt(
        self,
        run_id: str,
        task_id: str,
        seq: int,
        phase_id: str,
        kind: str,
        reason: str | None,
        ts: str,
        epoch: int | None = None,
        *,
        cause: str | None = None,
        cause_why: str | None = None,
    ) -> int:
        row = attempt_row(run_id, task_id, seq, phase_id, kind, reason, ts, cause=cause, cause_why=cause_why)
        return self.insert_row("attempts", row)

    def set_attempt_cause(self, run_id: str, task_id: str, seq: int, cause: str | None, cause_why: str | None) -> int:
        """Set cause and cause_why on an existing attempt. Returns the rows changed, 0 when there is no such attempt."""
        m = self.conn.dialect.placeholder
        sql = f"UPDATE attempts SET cause = {m}, cause_why = {m} WHERE run_id = {m} AND task_id = {m} AND seq = {m}"
        return self.conn.execute(sql, (cause, cause_why, run_id, task_id, seq))

    def record_call(
        self,
        call: Mapping[str, object],
        decision: Mapping[str, object] | None = None,
        *,
        run_id: str,
        seq: int,
        phase_id: str | None = None,
        epoch: int | None = None,
    ) -> int:
        return self.insert_row("node_calls", call_row(call, decision, run_id=run_id, seq=seq, phase_id=phase_id))

    def record_ledger(self, entry: Mapping[str, object], epoch: int | None = None) -> int:
        return self.insert_row("ledger", ledger_row(entry, epoch=epoch))

    def record_gate_decisions(
        self, run_id: str, phase_id: str, decisions: Sequence[Mapping[str, object]], epoch: int | None = None
    ) -> int:
        with self.conn.transaction():
            return sum(self.insert_row("gate_decisions", r) for r in gate_rows(run_id, phase_id, decisions, epoch=epoch))

    def total_rows(self, table: str) -> int:
        """Row count of a run-record table, for asserting that a write landed."""
        if table not in KEYS:
            raise ValueError(f"unknown table {table!r}: expected one of {sorted(KEYS)}")
        row = self.conn.query_one(f"SELECT COUNT(*) FROM {table}")
        return 0 if row is None else int(cast(int, row[0]))
