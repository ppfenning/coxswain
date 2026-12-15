"""The needs check reads sentences that name an earlier phase and tests each named dependency against the base."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from harness.ticket_needs import missing_dependencies, quoted_in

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


def quoted_on_line(text: str, path: str = "src/lib.py"):
    return lambda name: quoted_in(name, [(path, 3, text)])


STATES_LINE = 'STATES = ("removed", "done")'


def test_a_name_that_is_only_quoted_in_the_named_file_is_present() -> None:
    body = "An earlier phase added a `removed` state to `src/lib.py`."
    assert missing_dependencies(task(body), PATHS, defined, quoted_on_line(STATES_LINE), "") == []


def test_a_bare_unquoted_mention_does_not_satisfy_the_check() -> None:
    body = "An earlier phase added a `removed` state to `src/lib.py`."
    bare = quoted_on_line("# removed rows are skipped")
    findings = missing_dependencies(task(body), PATHS, defined, bare, "")
    assert len(findings) == 1
    assert "`removed`" in findings[0]


def test_the_evidence_wording_is_refused_when_the_file_has_neither_name() -> None:
    body = 'p1 added a "removed" state and a finish-as-removed function to `landing_store.py`.'
    paths = frozenset({"harness/landing_store.py", "harness/store_phases.py"})
    findings = missing_dependencies(task(body), paths, defined, no_mentions, "p2")
    assert len(findings) == 2
    assert "`removed` is named as already on the phase base" in findings[0]
    assert "`finish_as_removed` or `finish_removed`" in findings[1]
    assert all("`landing_store.py`" in f for f in findings)


def test_a_hyphenated_function_phrase_is_present_when_defined_in_the_named_file() -> None:
    body = "p1 added the finish-as-removed function to `lib.py`."
    found = {"finish_removed": ("src/lib.py",)}
    assert missing_dependencies(task(body), PATHS, lambda n: found.get(n, ()), no_mentions, "p2") == []


def test_the_evidence_wording_names_the_other_file_that_defines_the_names() -> None:
    body = 'p1 added a "removed" state and a finish-as-removed function to `landing_store.py`.'
    paths = frozenset({"harness/landing_store.py", "harness/store_phases.py"})
    elsewhere = "harness/store_phases.py"
    findings = missing_dependencies(
        task(body),
        paths,
        lambda n: (elsewhere,) if n == "finish_removed" else (),
        quoted_on_line('STATES = ("removed",)', elsewhere),
        "p2",
    )
    assert len(findings) == 2
    assert all(f.endswith("; it is defined in `harness/store_phases.py`") for f in findings)
    assert "`removed` is named as already on the phase base" in findings[0]
    assert "`finish_as_removed` or `finish_removed`" in findings[1]


def test_ordinary_prose_after_earlier_wording_is_not_read_as_a_name() -> None:
    bodies = [
        "An earlier phase did the groundwork in a plain function, so the new state is simple.",
        "p1 added a read-only function.",
        "An earlier phase left the built-in function alone.",
        'p1 wrote "TODO" in the header.',
    ]
    assert [missing_dependencies(task(b), PATHS, defined, no_mentions, "p2") for b in bodies] == [[]] * 4


def test_a_name_neither_defined_nor_mentioned_is_reported() -> None:
    body = "An earlier phase added a `gone` state to `src/lib.py`."
    findings = missing_dependencies(task(body), PATHS, defined, quoted_on_line(STATES_LINE), "")
    assert len(findings) == 1
    assert "`gone`" in findings[0]


def test_a_mention_in_another_file_does_not_satisfy_a_named_file() -> None:
    body = "An earlier phase added a `removed` state to `src/other.py`."
    assert len(missing_dependencies(task(body), PATHS, defined, quoted_on_line(STATES_LINE), "")) == 1


LANDER_PATHS = frozenset({"harness/lander.py", "harness/store_phases.py"})


def test_a_consumer_file_does_not_pin_a_name_defined_elsewhere_on_the_base() -> None:
    body = "Have `harness/lander.py` call p1's `finish_removed`."
    where = {"finish_removed": ("harness/store_phases.py",)}
    assert missing_dependencies(task(body), LANDER_PATHS, lambda n: where.get(n, ()), no_mentions, "p2") == []


def test_a_name_tied_to_a_file_that_lacks_it_is_reported() -> None:
    body = "p1 left `finish_removed` in `harness/store_phases.py`."
    findings = missing_dependencies(task(body), LANDER_PATHS, lambda n: (), no_mentions, "p2")
    assert len(findings) == 1
    assert "`finish_removed`" in findings[0]
    assert "in `harness/store_phases.py`" in findings[0]


def test_a_consumer_path_beside_a_name_defined_in_another_file_gives_nothing() -> None:
    body = "Use p1's `load_rows` in `src/other.py`."
    assert missing_dependencies(task(body), PATHS, defined, no_mentions, "p2") == []


def test_a_has_added_sentence_tied_to_a_file_that_lacks_the_name_is_reported() -> None:
    paths = LANDER_PATHS | {"harness/landing_store.py"}
    where = {"finish_removed": ("harness/store_phases.py",)}
    bodies = [
        "p1 has added `finish_removed` to `harness/landing_store.py`.",
        "p1 left `finish_removed` from `harness/landing_store.py`.",
    ]
    for body in bodies:
        findings = missing_dependencies(task(body), paths, lambda n: where.get(n, ()), no_mentions, "p2")
        assert len(findings) == 1
        assert "in `harness/landing_store.py`" in findings[0]
        assert "is defined in `harness/store_phases.py`" in findings[0]


def test_a_plain_path_possessive_ties_the_name_to_that_file() -> None:
    body = "p1 left src/other.py's `load_rows`."
    findings = missing_dependencies(task(body), PATHS, defined, no_mentions, "p2")
    assert len(findings) == 1
    assert "in `src/other.py`" in findings[0]


def test_a_possessive_path_ties_the_name_to_that_file() -> None:
    body = "p1 left `src/other.py`'s `load_rows`."
    findings = missing_dependencies(task(body), PATHS, defined, no_mentions, "p2")
    assert len(findings) == 1
    assert "in `src/other.py`" in findings[0]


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


OTHER_PATHS = frozenset({"src/ui/regatta.rs", "src/app.rs", "web/rows.ts", "src/lib.py"})
IN_OTHER_LANGUAGES = {
    "render_frame": ("src/ui/regatta.rs",),
    "fetchRows": ("web/rows.ts",),
    "finish_removed": ("src/lib.py",),
}


def present(name: str) -> Sequence[str]:
    return IN_OTHER_LANGUAGES.get(name, ())


# Realistic ticket prose that names a dependency which is present, or names nothing the base must hold. A wrong
# refusal costs a ticket round trip, so each of these must read as buildable.
BUILDABLE = {
    "rust identifier in a .rs file": "The earlier phase added `render_frame` to `src/ui/regatta.rs`. Call it from the new `draw_all`.",
    "camelCase identifier in a .ts file": "p1 added `fetchRows` to `web/rows.ts`. Render its rows in the page.",
    "hyphenated phrase for a function that exists": "p1 added a finish-as-removed function to `src/lib.py`. Use it here.",
    "the task adds the quoted state itself": 'Following p1, the "removed" state is what this task adds to `src/lib.py`.',
    "a command in backticks": "p1 already added the tests; run `pytest` to see them.",
    "a branch name in backticks": "The previous phase merged into `main`; branch from `main` and add the note.",
    "earlier wording with nothing named": "An earlier phase did the groundwork. The rest is plain prose.",
}


def test_a_plain_lowercase_word_is_still_held_to_the_base_when_the_sentence_names_a_file() -> None:
    body = "p1 added `load` to `src/lib.py`."
    assert len(missing_dependencies(task(body), PATHS, defined, no_mentions, "p2")) == 1


@pytest.mark.parametrize("body", list(BUILDABLE.values()), ids=list(BUILDABLE))
def test_a_realistic_ticket_naming_something_present_or_nothing_is_not_refused(body: str) -> None:
    assert missing_dependencies(task(body), OTHER_PATHS, present, no_mentions, "p2") == []
