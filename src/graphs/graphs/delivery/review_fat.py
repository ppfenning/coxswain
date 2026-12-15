"""Pure: which remaining review requests at the revision cap are only fat or style."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

DEFERRABLE_KINDS = ("fat", "style")


def _deferred_item(item: Mapping[str, Any]) -> dict[str, str]:
    """One finding or objection in the deferred_fat shape; objections carry a claim, not a principle."""
    named = {"charter_principle": item["charter_principle"]} if "charter_principle" in item else {"claim": item.get("claim")}
    return {
        "kind": str(item.get("kind")),
        **{key: str(value or "") for key, value in named.items()},
        "detail": str(item.get("detail") or item.get("why_wrong") or ""),
        "file": str(item.get("file") or ""),
    }


def deferred_fat(findings: Sequence[Mapping[str, Any]], objections: Sequence[Mapping[str, Any]]) -> list[dict[str, str]] | None:
    """The fat a cap round defers, or None when anything else is left.

    The caller passes the asks the round would send to a revision: the findings that say something and the
    objections the arbiter upheld. Defers only when there is at least one and every one is fat or style.
    A missing kind is not fat.
    """
    items = [*findings, *objections]
    deferrable = bool(items) and all(item.get("kind") in DEFERRABLE_KINDS for item in items)
    return [_deferred_item(item) for item in items] if deferrable else None


def not_carried(deferred: Sequence[Mapping[str, str]], carried: Sequence[str]) -> list[Mapping[str, str]]:
    """The deferred findings no `carried` line (`<phase>: <finding>; <finding>`) already lists whole, so each is filed once."""
    return [item for item in deferred if not any(_lists(line, deferred_fat_text([item])) for line in carried)]


def _lists(line: str, finding: str) -> bool:
    """Whether `line`, after its `<phase>: ` prefix, holds `finding` as one whole `; `-separated entry."""
    return f"; {finding}; " in f"; {line.partition(': ')[2]}; "


def deferred_fat_text(deferred: Sequence[Mapping[str, str]]) -> str:
    """One line listing what a cap round deferred."""
    return "; ".join(
        f"{item['kind']} {item.get('charter_principle') or item.get('claim')}: {item['detail']}"
        + (f" ({item['file']})" if item["file"] else "")
        for item in deferred
    )
