"""Standing `needs_chair` alarm detection and `last_seen` JSON update."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import cast

from harness.store_dialect import json_load, json_text

__all__ = ["standing_alarm", "touched_action_json"]

# Mirrors agent_tools/inbox_needs_chair.py (_CLOSING_STATUS); harness cannot import agent_tools.
_CLOSING_STATUS: Mapping[str, str] = {
    "land": "landed",
    "land_phase": "landed",
    "relaunch": "done",
    "check_login": "recorded",
}


def _login_ok(reason: str) -> bool:
    """True when a check_login's recorded row says login_ok true, at top level or under versions."""
    try:
        row: object = json.loads(reason)
    except ValueError:
        return False
    if not isinstance(row, dict):
        return False
    row_dict = cast("dict[str, object]", row)
    versions = row_dict.get("versions")
    nested = isinstance(versions, dict) and cast("dict[str, object]", versions).get("login_ok") is True
    return row_dict.get("login_ok") is True or nested


def _closes_alarm(row: Mapping[str, object]) -> bool:
    kind = str(row.get("kind") or "")
    if kind not in _CLOSING_STATUS or row.get("status") != _CLOSING_STATUS[kind]:
        return False
    if kind == "check_login":
        return _login_ok(str(row.get("reason") or ""))
    return True


def _action_doc(raw: object) -> dict[str, object]:
    if isinstance(raw, dict):
        return dict(cast("dict[str, object]", raw))
    if isinstance(raw, (str, bytes)):
        loaded = json_load(raw)
        if isinstance(loaded, dict):
            return dict(cast("dict[str, object]", loaded))
    return {}


def standing_alarm(
    action: Mapping[str, object], target_rows: Sequence[Mapping[str, object]]
) -> Mapping[str, object] | None:
    """Pure. Return the newest open `needs_chair` row in `target_rows` matching `action`, or None."""
    if action.get("kind") != "needs_chair" or str(action.get("cause") or "") == "no_run":
        return None
    want_cause = str(action.get("cause") or "")
    want_reason = str(action.get("reason") or "")
    ordered = sorted(enumerate(target_rows), key=lambda pair: (str(pair[1].get("ts") or ""), pair[0]), reverse=True)
    for _, row in ordered:
        if _closes_alarm(row):
            return None
        if row.get("kind") == "needs_chair":
            doc = _action_doc(row.get("action_json"))
            row_cause = str(doc.get("cause") or "")
            row_reason = str(row.get("reason") or "")
            return row if row_cause == want_cause and row_reason == want_reason else None
    return None


def touched_action_json(raw_json: object, last_seen: str) -> str:
    """Pure. Return `raw_json` with its `last_seen` field set to `last_seen`."""
    doc = _action_doc(raw_json)
    return json_text({**doc, "last_seen": last_seen})
