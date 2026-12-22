"""Why a phase-model initiative is not launched by the tick, from its phase queue rows. Pure: facts in, reasons out."""

from collections.abc import Mapping, Sequence

PHASE_WAITS = "waits for a phase worker"
_LIVE_STATES = ("ready", "waiting", "claimed")


def phase_row_reason(rows: Sequence[Mapping[str, str]]) -> str:
    """A ready, waiting or claimed row reads as waiting for a worker.

    With none live, the failed phase finished earliest is named with the date part of `finished_at`, else a quarantined one."""
    if any(r["state"] in _LIVE_STATES for r in rows):
        return PHASE_WAITS
    failed = sorted((r for r in rows if r["state"] == "failed"), key=lambda r: r["finished_at"])
    if failed:
        return f"phase {failed[0]['phase']} finished failed {failed[0]['finished_at'][:10]}: the operator decides (cox worker reopen)"
    quarantined = next((r for r in rows if r["state"] == "quarantined"), None)
    return PHASE_WAITS if quarantined is None else f"phase {quarantined['phase']} quarantined"


def phase_withheld(initiatives: Sequence[Mapping[str, object]]) -> dict[str, frozenset[str]]:
    """Reason text to the ids it names; each initiative sits in exactly one set. An absent `phase_rows` reads as waiting."""
    reasons = {str(i["id"]): phase_row_reason(i.get("phase_rows", [])) for i in initiatives}  # type: ignore[arg-type]
    return {why: frozenset(iid for iid, w in reasons.items() if w == why) for why in dict.fromkeys(reasons.values())}
