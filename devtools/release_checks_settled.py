"""Judge whether every check a pull request reports has concluded, from `gh pr checks --json name,bucket`. Pure: no subprocess, clock or environment."""

from devtools.release_required_checks import _FAILED, _GREEN, Judgement, _load


def judge_settled(reported_json: str) -> Judgement:
    """Precedence failed, missing, pending, green. No rows is missing; a bucket outside pass and skipping is pending."""
    rows = _load(reported_json)
    entries = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    if not entries:
        return Judgement("missing")
    failed = tuple(dict.fromkeys(str(r.get("name")) for r in entries if r.get("bucket") in _FAILED))
    if failed:
        return Judgement("failed", failed)
    pending = tuple(dict.fromkeys(str(r.get("name")) for r in entries if r.get("bucket") not in _GREEN))
    return Judgement("pending", pending) if pending else Judgement("green")
