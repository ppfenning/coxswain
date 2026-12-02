"""The builder-side twin of `clean_gate`: refuse a patch that adds `monkeypatch.setattr` to a test, before review.

docs/hardening.md H10 rejects such a test at review; this finds it in the patch text, so the builder is told in its
next prompt and no reviewer is paid for a round that cannot pass. `lifecycle_propose` joins the finding to the clean
check's, so the round is a revise with the label `clean check`.
"""

from __future__ import annotations

import re

from graphs.delivery.lifecycle_patch import _patch_sections

_NEEDLE = "monkeypatch." + "setattr"
# The most hits a refusal quotes; the rest are counted, as `clean_gate` does.
_MAX_HITS = 20
_TEST_DIRS = frozenset({"tests", "test", "smoke", "fixtures"})
_HUNK_START = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)")
_H10_RULE = (
    "Test the logic as a pure function and pass it literal inputs. Drive an edge through the real store double or a "
    "temporary git repo, not a patched seam. Prove the wiring with a smoke case that runs the real command and that "
    "the phase smoke selects."
)


def _is_test_path(path: str) -> bool:
    *folders, name = path.split("/")
    return (
        any(folder in _TEST_DIRS for folder in folders)
        or (name.startswith("test_") and name.endswith(".py"))
        or name.endswith("_test.py")
        or name == "conftest.py"
    )


def _added_hits(section: str) -> tuple[tuple[int, str], ...]:
    """`(new-file line, added text)` for each added line of one file's diff that holds the needle.

    A section with a hunk header is read from its first `@@` on, so `+++` and `---` header lines never count. A
    section with none, as a hand-built patch may be, is numbered from 1 and skips blank lines and lines opening
    `+++ ` or `--- `.
    """
    lines = section.splitlines()
    first_hunk = next((i for i, line in enumerate(lines) if _HUNK_START.match(line)), None)
    body = lines if first_hunk is None else lines[first_hunk:]
    hits: list[tuple[int, str]] = []
    number = 1 if first_hunk is None else 0
    for line in body:
        start = _HUNK_START.match(line)
        if start:
            number = int(start.group(1))
        elif first_hunk is None and (not line or line.startswith(("+++ ", "--- "))):
            continue
        elif line.startswith("+"):
            if _NEEDLE in line:
                hits.append((number, line[1:].strip()))
            number += 1
        elif line.startswith("-") or line.startswith("\\"):
            continue
        else:
            number += 1
    return tuple(hits)


def h10_finding(patch: str) -> str | None:
    """The refusal for added `monkeypatch.setattr` lines in test files of `patch`; None when there is none.

    Quotes the first `_MAX_HITS` as `file:line: text` and counts the rest.
    """
    hits = tuple(
        f"{path}:{number}: {text}"
        for path, section in _patch_sections(patch).items()
        if _is_test_path(path)
        for number, text in _added_hits(section)
    )
    if not hits:
        return None
    shown = "\n".join(f"  {hit}" for hit in hits[:_MAX_HITS])
    more = f"\n  +{len(hits) - _MAX_HITS} more" if len(hits) > _MAX_HITS else ""
    return f"The H10 check (docs/hardening.md) refused a patched seam added to a test:\n{shown}{more}\n{_H10_RULE}"


def with_h10(finding: str | None, patch: str) -> str | None:
    """`finding` followed by the H10 finding for `patch`, either alone when the other is None."""
    found = tuple(text for text in (finding, h10_finding(patch)) if text)
    return "\n\n".join(found) if found else None
