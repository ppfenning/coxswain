"""phase-review — one review round of a whole phase: its branch read against its base, with the phase smoke as evidence.

    review_phase -> review_adversary -> [arbitrate] -> emit

The phase lane (L6) builds a phase's tasks without a review each: a task is planned, built, checked and rolled up
onto the phase branch, and the phase is reviewed once, after its smoke has run at the branch's tip, passed or failed
for real (an approve over a failed smoke is written as a quarantine). This graph is that review. Its reviewer, adversary and arbiter are lifecycle-propose's own (`_review_round`), under the same tier
arithmetic and arbitration trigger, lifted from one task's patch to the branch's diff against its base. The smoke's
checks fill the slot a build's `commands_run` fills there, so the reviewers meet them under the sentence that says
the harness ran them.

The reviewer answers two questions of the phase as a whole (the `review-phase` skill): does it meet the phase's goal
(`validate_phase`'s goal check, folded into the prompt), and does it carry fat. Its verdict is the phase's:

- `approve`: the goal is met and nothing needs to go;
- `revise`: one revision of the branch fixes what the findings name (the lane builds it, `review_loop.revision_task`);
- `reject`: what is wrong is more than one revision can fix, and the phase is quarantined with the reason.

The first reviewer's seat is `review_phase` when the team binds it, else `review_charter`. A phase is reviewed at
tier 1 or above: the adversary runs whenever the team binds one, whatever the diff's size. A round where both
reviewers abstained, or a node failed, decides nothing: the result says `harness_fault` and the lane writes no round.

With `scope: initiative` (D2) the round is of a whole assembled new-model initiative: its branch's diff against its
parent, judged against the initiative's goal, the same two questions asked of the initiative; its `revise` is one
revision phase, which the chair writes (`harness.initiative_review`).

Advisory like every graph: no proposals, and nothing is written. The lane records the round.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from graphs._contract import require, require_cartridge, review_tier
from graphs._spec import GraphSpec, Need
from graphs.delivery.lifecycle_patch import _change_facts, _file_chunks, patch_parses
from graphs.delivery.lifecycle_review import _NodeFailure, _review_round
from graphs.delivery.prior_rulings import Ruling, prior_rulings_block, ruling_lines
from runner.protocol import NodeRunner

__all__ = ["GRAPH_NAME", "SPEC", "run"]

GRAPH_NAME = "phase-review"
PHASE_ROLE = "review_phase"
_PHASE_VERDICTS = {"approve": "approve", "revise": "revise"}  # anything else quarantines the phase

QUESTIONS = (
    "Review the whole phase, not one task: the diff below is its branch against its base, every task and revision "
    "together. The lane has run the smoke files the goal or an earlier round names at this tip, and its result is the "
    "phase smoke evidence; never ask the builder to quote a smoke run, since its sandbox cannot run one. When a named "
    "file's row failed, that is a finding on the code or test, quoting the row's tail; when it has no row, the lane has "
    "nothing to read, and the finding asks for a lane rerun of that file and names it. Answer two questions, and name the file that proves each answer.\n"
    "1. Does the phase meet its goal? Judge against the goal, not the task list: tasks that each passed their own "
    "checks can still not add up, and 'every task finished' is not the goal being met.\n"
    "2. Does it carry fat? Code the goal does not need: a helper written twice, a function or module nothing the "
    "phase reaches calls, a layer or parameter that only passes a value through, a test of nothing the phase "
    "changed. Each is a finding with its file.\n"
    "approve: the goal is met and there is no fat. revise: one revision of the branch fixes every finding; say "
    "exactly what to change, file by file, since the findings are the revision task. reject: the goal is missed in a "
    "way one revision cannot fix; the rationale is the reason the phase is quarantined. When the smoke failed, the "
    "failing tests are a finding to fix in one revision, and the phase is never approved with a failing smoke."
)

_IDS_CAP = 700  # characters of failing ids kept per check
_TEXT_CAP = 1100  # characters of failure text per check; the summary line adds about 300 more
_TAIL_LINES = 15


def _as_lines(value: Any) -> list[str]:
    """Non-blank lines of a string, or of each item of a list; anything else has none."""
    if isinstance(value, str):
        parts = value.splitlines()
    elif isinstance(value, (list, tuple)):
        parts = [line for item in value for line in str(item).splitlines()]
    else:
        parts = []
    return [p.rstrip() for p in parts if p.strip()]


def _failure_text(check: Mapping[str, Any]) -> str:
    """What names the failing tests: failed ids one per line, a flaky line, the output's last lines; capped."""
    flaky = _as_lines(check.get("flaky"))
    flake_block = f"flaky (passed on re-run, not a failure): {', '.join(flaky)[:200]}" if flaky else ""
    if check.get("passed") is True:
        return flake_block
    ids = "\n".join(_as_lines(check.get("failed")))[:_IDS_CAP]
    ids_block = f"failing tests:\n{ids}" if ids else ""
    tail = "\n".join(_as_lines(check.get("output_tail"))[-_TAIL_LINES:])
    room = _TEXT_CAP - len(ids_block) - len(flake_block) - len("output tail:\n") - 2
    tail_block = f"output tail:\n{tail[-room:]}" if tail and room > 0 else ""
    return "\n".join(block for block in (ids_block, flake_block, tail_block) if block)


def _counts(check: Mapping[str, Any]) -> str:
    """`13 passed, 1 skipped`: a check's non-zero counts, empty when it has none."""
    counts = check.get("counts")
    return ", ".join(f"{n} {k}" for k, n in counts.items() if n) if isinstance(counts, Mapping) else ""


def _smoke_output(check: Mapping[str, Any]) -> str:
    """How a check came out: pass or fail and exit, its outcome, its counts, then what names its failing or flaky
    tests and the tail of one that failed (`_failure_text`)."""
    head = f"{'passed' if check.get('passed') is True else 'failed'} (exit {check.get('exit_code')})"
    outcome = " ".join(str(check.get("outcome") or "").split())[:300]
    text = _failure_text(check)
    return ": ".join([head, *(part for part in (outcome, _counts(check)) if part)]) + (f"\n{text}" if text else "")


def _smoke_rows(smoke: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The smoke's checks as harness_verify evidence rows: the command and how it came out."""
    checks = [c for c in smoke.get("checks") or [] if isinstance(c, Mapping)]
    rows = [{"source": "harness_verify", "command": str(c.get("cmd") or c.get("name") or ""),
             "output": _smoke_output(c)} for c in checks]
    verdict = str(smoke.get("verdict") or "")
    return rows or ([{"source": "harness_verify", "command": "phase smoke", "output": verdict}] if verdict else [])


# The initiative review (D2): the same two questions, of the whole initiative branch against its parent.
INITIATIVE_QUESTIONS = (
    QUESTIONS.replace("Review the whole phase, not one task: the diff below is its branch against its base, every task "
                      "and revision together.",
                      "Review the whole initiative, not one phase: the diff below is its branch against its parent, every "
                      "phase and revision merged together.")
    .replace("revise: one revision of the branch", "revise: one revision phase of the branch")
    .replace("the findings are the revision task", "the findings are the revision phase's task")
    .replace("reason the phase is quarantined", "reason the initiative is held")
    .replace("when it has no row, the lane has nothing to read, and the finding asks for a lane rerun of that file and names it.",
             "the ticket lists the row of each smoke file the initiative adds or changes that the lane ran at this tip: "
             "judge that row, and never ask for a row the ticket shows. A named file the ticket does not list with a "
             "row, or names as not run, has no row: ask for a lane rerun of that file, and name it.")
    .replace("the phase", "the initiative")
)


def _row_text(row: Mapping[str, Any]) -> str:
    ids = [str(i) for i in row.get("failing_ids") or []]
    return f"{row.get('status') or 'skipped'} ({row.get('source') or 'not-run'})" + (f", failing: {', '.join(ids)}" if ids else "")


def _smoke_rows_paragraph(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    """The ticket's smoke paragraphs: the files the lane ran at this tip, each with its row, and apart from them the
    files it did not run (source `not-run`), which have no row and are named for a rerun. Nothing without rows."""
    given = [r for r in rows if isinstance(r, Mapping)]
    ran = [r for r in given if (r.get("source") or "not-run") != "not-run"]
    unrun = [str(r.get("path")) for r in given if r not in ran]
    return [
        *(["Smoke rows the lane holds at this tip, one per smoke file the initiative adds or changes that ran (a file "
           "listed here has a row; a review that asks only for its row is wrong):\n"
           + "\n".join(f"- {r.get('path')}: {_row_text(r)}" for r in ran)] if ran else []),
        *([f"Smoke files the initiative adds or changes that the lane has not run at this tip, so they have no row: "
           f"{', '.join(unrun)}. A review that needs their evidence asks for a lane rerun of exactly these files."]
          if unrun else []),
    ]


def _ticket(args: Mapping[str, Any]) -> str:
    previous = [p for p in args.get("previous") or [] if isinstance(p, Mapping)]
    asked = "".join(f"\nRound {p.get('round')} said {p.get('verdict')}: {p.get('reason')}" for p in previous)
    rulings = tuple(Ruling(int(p.get("round") or 0), tuple(str(e) for e in p["ordered"])) for p in previous if p.get("ordered"))
    block = str(args.get("rulings") or "")  # built by `harness/rulings.py`; absent when there is none; it ends with the rule
    held = "\n".join(ruling_lines(rulings)) if block else prior_rulings_block(rulings)
    ordered = f"\n{held}" if rulings else ""
    whole = args.get("scope") == "initiative"
    subject = "initiative" if whole else "phase"
    return "\n".join([
        (f"Initiative {args.get('initiative') or ''} as a whole, review round {args.get('round') or 1}." if whole else
         f"Phase {args['phase']} of initiative {args.get('initiative') or ''}, review round {args.get('round') or 1}."),
        f"THE {subject.upper()}'S GOAL, which is what you are judging against:\n{args.get('goal') or ''}",
        *([f"Its tasks: {', '.join(str(t) for t in args.get('tasks') or [])}"] if args.get("tasks") else []),
        *([f"What earlier rounds of this {subject} said (their revisions are in the diff):{asked}{ordered}"] if asked else []),
        *([block] if block else []),
        *(["Fat its phases were approved with at their round cap, left standing (judge the goal, not these):\n"
           + "\n".join(f"- {line}" for line in fat)] if (fat := args.get("fat_left")) else []),
        *(_smoke_rows_paragraph(args.get("smoke_rows") or []) if whole else []),
        INITIATIVE_QUESTIONS if whole else QUESTIONS,
    ])


def _reason(verdict: str, review: Mapping[str, Any], adversary: Mapping[str, Any] | None,
            arbitration: Mapping[str, Any] | str | None) -> str:
    """The round's reason: the arbiter's when it decided, else the reviewer's rationale (and the adversary's
    strongest objection when it did not approve)."""
    if isinstance(arbitration, Mapping) and arbitration.get("reasoning"):
        return " ".join(str(arbitration["reasoning"]).split())
    parts = [str(review.get("rationale") or "")]
    if adversary and adversary.get("verdict") != "approve":
        parts.append(str(adversary.get("strongest_objection") or ""))
    text = "; ".join(" ".join(p.split()) for p in parts if p.strip())
    return text or f"the review said {verdict}"


def _result(args: Mapping[str, Any], verdict: str, reason: str, *, tier: int | None = None,
            review: Mapping[str, Any] | None = None, adversary: Mapping[str, Any] | None = None,
            arbitration: Mapping[str, Any] | str | None = None, fault: str = "",
            facts: Mapping[str, Any] | None = None, role: str = "") -> dict[str, Any]:
    return {
        "run_id": args["run_id"], "date": args["date"], "initiative": args.get("initiative") or "",
        "phase": args["phase"], "round": int(args.get("round") or 1), "goal": args.get("goal") or "",
        "verdict": verdict, "reason": reason, "review_tier": tier, "reviewer": role,
        "review": dict(review or {}), "adversary": adversary, "arbitration": arbitration,
        "change_facts": dict(facts or {}), "harness_fault": fault,
    }


def run(args: Mapping[str, Any], runner: NodeRunner) -> dict[str, Any]:
    """Run the graph: one review round of the phase branch's diff against its base."""
    cartridge = require_cartridge(args)
    _, _, _, patch = require(args, "run_id", "date", "phase", "patch")
    bound = cartridge.get("skills") or {}
    role = PHASE_ROLE if PHASE_ROLE in bound else "review_charter"
    rows = _smoke_rows(args.get("smoke") or {})
    build = {
        "patch": patch, "summary": "the phase branch against its base: every task's roll-up and every revision",
        "files_touched": [path for path, _ in _file_chunks(patch)], "commands_run": rows, "reused": True,
    }
    facts = _change_facts(build)
    unusable = patch_parses(patch) if patch.strip() else "the phase branch holds no change against its base"
    if unusable is not None:
        return _result(args, "quarantine", unusable, facts=facts, role=role)
    surfaces: Sequence[str] = list(args.get("surfaces") or [])
    tier = max(review_tier(cartridge, change_facts=facts, surfaces=surfaces, patterns=list(args.get("patterns") or [])), 1)
    try:
        review, adversary, arbitration, verdict, _, abstained = _review_round(
            runner, context=list(cartridge.get("context") or []), bound=bound, ticket=_ticket(args), build=build,
            facts=facts, handoff=None, tier=tier, attempt=int(args.get("round") or 1),
            task_id=f"{args['phase']}-review-{int(args.get('round') or 1)}", charter_role=role,
        )
    except _NodeFailure as exc:
        return _result(args, "", "", tier=tier, review=exc.review, adversary=exc.adversary, fault=str(exc),
                       facts=facts, role=role)
    if abstained:
        return _result(args, "", "", tier=tier, review=review, adversary=adversary, facts=facts, role=role,
                       fault="both reviewers returned a placeholder twice and produced no judgment")
    phase_verdict = _PHASE_VERDICTS.get(verdict, "quarantine")
    return _result(args, phase_verdict, _reason(verdict, review, adversary, arbitration), tier=tier, review=review,
                   adversary=adversary, arbitration=arbitration, facts=facts, role=role)


SPEC = GraphSpec(
    name="phase-review",
    graph_name=GRAPH_NAME,
    run=run,
    summary="review a phase branch against its base, with the phase smoke as evidence: approve, revise or quarantine",
    needs=(
        Need("phase", flag="--review-phase", help="the phase under review"),
        Need("goal", flag="--goal", kind="text_or_path", required=False, help="the phase's goal, or a path to it"),
        Need("patch", flag="--patch", kind="text_or_path", help="the phase branch's diff against its base, or a path"),
        Need("smoke", flag="--smoke", kind="json_file", required=False,
             help="the phase smoke's result at the tip ({verdict, checks})"),
    ),
)
