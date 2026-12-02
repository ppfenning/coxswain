"""Pure: which remaining review requests at the revision cap are only fat or style."""

from __future__ import annotations

from collections.abc import Mapping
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


def deferred_fat(
    review: Mapping[str, Any] | None,
    adversary: Mapping[str, Any] | None,
    arbitration: Mapping[str, Any] | str | None,
) -> list[dict[str, str]] | None:
    """The fat findings a cap round defers, or None when anything else is left.

    Only a revise defers, and only when at least one finding or objection exists
    and every one is fat or style. A missing kind is not fat. The arbitration is
    accepted and ignored: it decides the verdict, the kinds carry the substance.
    """
    items = [
        *((review or {}).get("findings") or []),
        *((adversary or {}).get("objections") or []),
    ]
    deferrable = (
        (review or {}).get("verdict") == "revise"
        and bool(items)
        and all(isinstance(item, Mapping) and item.get("kind") in DEFERRABLE_KINDS for item in items)
    )
    return [_deferred_item(item) for item in items] if deferrable else None


def deferred_fat_row(deferred: list[dict[str, str]]) -> dict[str, str]:
    """The evidence row listing what a cap round deferred."""
    return {
        "check": "fat deferred at cap",
        "output": "; ".join(
            f"{item['kind']} {item.get('charter_principle') or item.get('claim')}: {item['detail']}"
            + (f" ({item['file']})" if item["file"] else "")
            for item in deferred
        ),
    }
