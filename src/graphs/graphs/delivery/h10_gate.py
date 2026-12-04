"""The builder-side twin of `clean_gate`: refuse a patch that adds `monkeypatch.setattr` or a `mock.patch` to a test.

docs/hardening.md H10 rejects such a test at review; this finds it in the patch text, so the builder is told in its
next prompt and no reviewer is paid for a round that cannot pass. `lifecycle_propose` joins the finding to the clean
check's, so the round is a revise with the label `clean check`.
"""

from __future__ import annotations

import re
import sys
from itertools import dropwhile

from graphs.delivery.lifecycle_patch import _patch_sections

# The owner, the call and the rest of the line after its `(`; nothing quoted, backticked or commented may come before it.
_PATCH_CALL = re.compile(r"""^[^"'`#]*\b(?P<owner>\w+)\.(?P<call>setattr|patch(?:\.object)?)\s*\((?P<rest>.*)$""")
# A bare `patch` counts only as a decorator or a `with` item, so a function that happens to be named `patch` is not one.
_BARE_PATCH = re.compile(r"""^\s*(?:@|(?:async\s+)?with\s+)patch(?:\.object)?\s*\((?P<rest>.*)$""")
_TARGET_ROOT = re.compile(r"""^\s*["']?([A-Za-z_]\w*)""")
_CONTEXT_NAME = re.compile(r"""^\s*with\s+monkeypatch\.context\(\)\s+as\s+(\w+)""")
# The most hits a refusal quotes; the rest are counted, as `clean_gate` does.
_MAX_HITS = 20
_TEST_DIRS = frozenset({"tests", "test", "smoke", "fixtures"})
_HUNK_START = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)")
_H10_RULE = (
    "Test the logic as a pure function and pass it literal inputs. Drive an edge through the real store double or a "
    "temporary git repo, not a patched seam. Prove the wiring with a smoke case that runs the real command and that "
    "the phase smoke selects. A patch of the clock or the standard library is not refused."
)


def _is_test_path(path: str) -> bool:
    *folders, name = path.split("/")
    return (
        any(folder in _TEST_DIRS for folder in folders)
        or (name.startswith("test_") and name.endswith(".py"))
        or name.endswith("_test.py")
        or name == "conftest.py"
    )


def _is_seam_call(line: str, context_names: frozenset[str] = frozenset()) -> bool:
    """True when `line` patches a seam of the code's own: `monkeypatch.setattr`, the `setattr` of a name bound by
    `monkeypatch.context()`, `mocker.patch`, `mock.patch`, or a bare `patch` as a decorator or `with` item, with no
    quote, backtick or `#` before the call.

    A target whose root is a standard-library module (`time`, `os`) is an edge patch, not a seam. A target the line
    does not name, as in a call split over lines, counts as a seam.
    """
    if line.lstrip().startswith(("def ", "class ")):
        return False
    found, bare = _PATCH_CALL.match(line), _BARE_PATCH.match(line)
    if found is not None:
        owner, call = found.group("owner"), found.group("call")
        patches = owner in ("mocker", "mock") if call != "setattr" else owner == "monkeypatch" or owner in context_names
        rest = found.group("rest")
    elif bare is not None:
        patches, rest = True, bare.group("rest")
    else:
        return False
    target = _TARGET_ROOT.match(rest)
    return patches and (target is None or target.group(1) not in sys.stdlib_module_names)


def _added_hits(section: str) -> tuple[tuple[int, str], ...]:
    """`(new-file line, added text)` for each added line of one file's diff that calls the patch.

    Reading starts at the first `@@` header, so `+++` and `---` header lines never count. A name bound by
    `with monkeypatch.context() as name` on an earlier kept line counts as `monkeypatch`.
    """
    hits: list[tuple[int, str]] = []
    names: frozenset[str] = frozenset()
    number = 0
    for line in dropwhile(lambda text: not _HUNK_START.match(text), section.splitlines()):
        start = _HUNK_START.match(line)
        if start:
            number = int(start.group(1))
        elif not line.startswith(("-", "\\")):
            bound = _CONTEXT_NAME.match(line[1:])
            names = names | {bound.group(1)} if bound else names
            if line.startswith("+") and _is_seam_call(line[1:], names):
                hits.append((number, line[1:].strip()))
            number += 1
    return tuple(hits)


def h10_finding(patch: str) -> str | None:
    """The refusal for added `monkeypatch.setattr` and `mock.patch` lines in test files of `patch`; None when there is none.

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
