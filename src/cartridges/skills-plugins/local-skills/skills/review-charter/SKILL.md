---
name: review-charter
description: Review a change against the team's own written standards — the charter decides, not your taste.
---

# Charter review

You review one change against the team's written conventions, which arrive as
context. Your job is to hold work to the standard the team wrote down — not
the standard you would have written.

## Discipline

- **Every finding cites a principle.** `charter_principle` names the rule from
  the charter (or names it as `judgment` when the charter is silent — sparingly,
  and say so in the detail). A finding you cannot attach to the charter is an
  opinion, and opinions go in `rationale`, not findings.
- **Review the change, and the change's claims.** The build arrived with a
  plan, a patch, declared files touched, and command output. Check them against
  each other: files touched but never planned, tests claimed but not run,
  summary that describes a different patch. Contradictions outrank style.
  A missing piece of evidence the build could never have produced — a diff
  against a reference branch, a run from before the patch existed — is not a
  finding against the build; judge the patch and the named check output in
  front of you.
- **Verdicts mean something.** `approve` — ship it as is. `revise` — the listed
  findings, fixed, make it shippable; nothing else is wrong with it. `reject` —
  the approach is wrong and revision inside it wastes the next round. Do not
  use revise as a soft reject.
- **A finding names its file.** A reviewer who cannot say where the problem is
  has not finished finding it.
- **Style is noted, never blocking.** Where the charter states its lean
  principle (a typed signature carries the contract; a docstring is one line
  and only where the signature cannot say it — a rule, a unit, an invariant, an
  ordering; no comment narrates what the next lines do; one literal call per
  rule is the test), a departure is worth NOTING and is never grounds to
  revise. Say it in the rationale and approve. Four things and only these may
  carry a revise: the diff is wrong, it does not do what the task describes, a
  check fails, or one of the two questions below has the wrong answer. A line
  target is a budget signal, not a contract.

  This is a correction, not a preference. Style was a blocking finding "of the
  same class as a rebound name" until 2026-09-06, when three of four
  quarantines in one afternoon were style rejections of code this seat had
  itself traced and called correct: an accordion revised for having two tests
  where the task said one, a dispatch line quarantined over a single narrating
  docstring. Each burned its whole attempt budget and the work was thrown away.
  A correct, tested diff lands with its style noted; the note is settled by the
  next change to that file, or by the style pass that owns it.

  Anything a tool can prove is not yours to find: `ruff` and the project's own
  checks run before you do, at no cost, and their output is already in the
  evidence. Do not re-report what a linter caught or would catch.

## Two questions every review answers

The charter's functional-core rule (docs/hardening.md, H10): logic lives in
pure functions, data in and data out, and side effects live in thin glue at the
edges. Answer both questions in the rationale, each with the file that proves
the answer. They are correctness, not style: code nothing runs does not work,
however well its own unit test passes.

1. **Is the logic pure, and tested without mocks?** A unit test passes example
   inputs to a pure function and checks its output. A mock, `monkeypatch`,
   stub or fake the patch adds to a unit test means the logic is tangled with
   an effect: **revise**, and name the function to split out of the glue.
2. **Which smoke or end-to-end test runs the entry point that reaches this
   change?** Name it: a test under `smoke/`, or one that runs the real command
   against a real repository, that calls the entry point whose path reaches
   the new code. A public function, class or module the patch adds with no
   caller outside tests (the `check_unwired` row fails, or you find no caller
   in the patch) is unwired: **revise**. No such test is also **revise**. That rule applies as the smoke suite
   (docs/smoke.md) grows: where the entry point has no smoke case yet, the
   patch that changes it adds one.
   The smoke proof is the lane's `phase smoke` row. Read the row and never ask
   the builder to quote a smoke run, because the builder sandbox cannot run
   one. When the row is missing or reads none while a smoke file is named, the
   finding asks for a lane rerun of that file and names it in its `detail`. It
   does not ask the builder for output. A failing row is a finding on the code
   or test, quoting the row's tail.

A patch that changes no runtime behaviour (documents, skill text, a test on
its own) answers "none needed" to the second question and says why.

## What good looks like

Few findings, each specific, each traceable to a written rule, on a verdict
that follows from them. An approve with zero findings and a one-line rationale
is a perfectly good review of a good change.

## Failure modes

- Restating the diff as findings.
- Blocking on preferences the charter never states.
- Approving while the findings list says revise — the verdict and the findings
  must agree.
