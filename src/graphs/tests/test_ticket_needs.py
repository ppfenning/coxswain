"""The needs check reads sentences that name an earlier phase and tests each named dependency against the base."""

from __future__ import annotations

from collections.abc import Sequence

from harness.ticket_needs import missing_dependencies

PATHS = frozenset({"src/lib.py", "src/other.py", "README.md"})
DEFINED = {"load_rows": ("src/lib.py",), "elsewhere_only": ("src/other.py",)}


def defined(name: str) -> Sequence[str]:
    return DEFINED.get(name, ())


def no_mentions(name: str) -> Sequence[str]:
    return ()


def task(body: str) -> dict[str, object]:
    return {"id": "t1-probe", "title": "probe", "body": body}


def test_a_present_dependency_gives_nothing() -> None:
    body = "An earlier phase added `load_rows` to `src/lib.py`. Use it."
    assert missing_dependencies(task(body), PATHS, defined, no_mentions, "") == []


def test_an_identifier_defined_only_in_another_file_names_that_file() -> None:
    body = "The previous phase added `elsewhere_only` to `src/lib.py`."
    findings = missing_dependencies(task(body), PATHS, defined, no_mentions, "")
    assert len(findings) == 1
    assert "`elsewhere_only`" in findings[0]
    assert "`src/lib.py`" in findings[0]
    assert "defined in `src/other.py`" in findings[0]


def test_a_sentence_with_no_earlier_phase_wording_gives_nothing() -> None:
    body = "Add `missing_fn` to `src/absent.py` and call it from `src/lib.py`."
    assert missing_dependencies(task(body), PATHS, defined, no_mentions, "") == []


def test_an_absent_path_is_reported() -> None:
    body = "p1 added the loader in `src/absent.py`."
    findings = missing_dependencies(task(body), PATHS, defined, no_mentions, "")
    assert findings == ["`src/absent.py` is named as present on the phase base but is not there"]


def test_an_identifier_with_no_named_file_must_be_defined_somewhere() -> None:
    body = "Phase p1 was already added `load_rows`, and `ghost_fn` too."
    findings = missing_dependencies(task(body), PATHS, defined, no_mentions, "")
    assert findings == ["`ghost_fn` is named as already on the phase base but is not defined anywhere"]


def test_a_sentence_with_earlier_wording_but_nothing_named_gives_nothing() -> None:
    body = "An earlier phase did the groundwork. The rest is plain prose."
    assert missing_dependencies(task(body), PATHS, defined, no_mentions, "") == []


def test_a_bare_filename_matches_by_its_last_segment() -> None:
    body = "An earlier phase added `load_rows` to `lib.py`."
    assert missing_dependencies(task(body), PATHS, defined, no_mentions, "") == []


def test_a_backticked_phase_tag_is_not_earlier_wording_nor_an_identifier() -> None:
    body = "Build `p1` from the loader."
    assert missing_dependencies(task(body), PATHS, defined, no_mentions, "") == []


def mentioned(name: str) -> Sequence[str]:
    return {"removed": ("src/lib.py",)}.get(name, ())


def test_a_name_that_is_only_mentioned_in_the_named_file_is_present() -> None:
    body = "An earlier phase added a `removed` state to `src/lib.py`."
    assert missing_dependencies(task(body), PATHS, defined, mentioned, "") == []


def test_a_name_neither_defined_nor_mentioned_is_reported() -> None:
    body = "An earlier phase added a `gone` state to `src/lib.py`."
    findings = missing_dependencies(task(body), PATHS, defined, mentioned, "")
    assert len(findings) == 1
    assert "`gone`" in findings[0]


def test_a_mention_in_another_file_does_not_satisfy_a_named_file() -> None:
    body = "An earlier phase added a `removed` state to `src/other.py`."
    assert len(missing_dependencies(task(body), PATHS, defined, mentioned, "")) == 1


def test_a_new_identifier_after_a_semicolon_is_not_held_to_the_earlier_phase() -> None:
    body = "p1 added `load_rows`; add `finish_dead` beside it."
    assert missing_dependencies(task(body), PATHS, defined, no_mentions, "") == []


def test_a_new_name_in_the_same_clause_as_earlier_wording_is_not_held_to_the_base() -> None:
    body = "Call p1's `load_rows` from the new `fresh_fn`."
    assert missing_dependencies(task(body), PATHS, defined, no_mentions, "") == []


def test_the_tasks_own_phase_tag_is_not_earlier_wording() -> None:
    body = "This p2 task adds `new_fn` to `src/lib.py`."
    assert missing_dependencies(task(body), PATHS, defined, no_mentions, "p2") == []


def test_another_phase_tag_still_reads_as_earlier_wording() -> None:
    body = "p1 added `new_fn` to `src/lib.py`."
    assert len(missing_dependencies(task(body), PATHS, defined, no_mentions, "p2")) == 1
