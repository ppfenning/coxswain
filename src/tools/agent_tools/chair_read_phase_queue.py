"""The tick's read of the phase queue: the stored `phase_queue` rows, the lane-prerequisite gate, and which
initiatives are on the phase model or closed, and each one's `target_release`, explicit priority and intake `kind`
(the queue's order, `chair_phase_queue.order`), from the work-item rows the tick already read (no second read); for
the initiative review (D2), the phase initiatives' landing records and their own review rounds; and, for each phase
finished quarantined at its revision cap, its review rounds and the commits its branch gained since (`cap_commits`),
which `chair_phase_queue.final_reviews` decides on."""

import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from agent_tools import bounded_run, chair_capacity, queue_rows, release_gate, repo_path, run_store
from agent_tools.chair_types import PhaseQueueFacts
from harness import cap_tip_moved, landing_ops, phase_pick

GitRun = Callable[[list[str]], tuple[int, str]]  # argv after `git` -> (exit code, output); the edge's only door to git


def initiative_sets(heads: Sequence[Mapping[str, object]]) -> tuple[list[str], list[str]]:
    """Pure. From the work-item rows: the initiatives stamped `lane_model: phase`, and those done or dropped."""
    own = [r for r in heads if r.get("kind") == "initiative"]
    phase = sorted(str(r["initiative"]) for r in own if queue_rows.lane_model_of_row(r) == "phase")
    closed = sorted(str(r["initiative"]) for r in own if r.get("state") in ("done", "dropped"))
    return phase, closed


_OPEN = frozenset({"todo", "ready", "in_progress"})


def _int(value: object) -> int:
    try:
        return int(str(value).strip()) if value not in (None, "") else 0
    except ValueError:
        return 0


def initiative_priorities(heads: Sequence[Mapping[str, object]]) -> dict[str, int]:
    """Pure. Each initiative's explicit priority, higher first: the highest `priority` among its open task rows, as the
    docket ranks it (`chair_read_docket._by_priority`, which `cox route priority` sets on every item of one). An
    initiative with no open task, or none with a priority, is left out (0). A value that is not a whole number reads 0."""
    out: dict[str, int] = {}
    for row in heads:
        if row.get("kind") == "task" and row.get("state") in _OPEN and (value := _int(row.get("priority"))):
            initiative = str(row.get("initiative"))
            out[initiative] = max(value, out.get(initiative, value))
    return out


def run_git(argv: list[str]) -> tuple[int, str]:
    """Edge. `git <argv>` under the bounded default timeout: (exit code, stdout)."""
    done: subprocess.CompletedProcess[str] = bounded_run.completed(["git", *argv], capture_output=True, text=True)
    return done.returncode, done.stdout


def quarantined_phases(rows: Sequence[Mapping[str, object]]) -> list[tuple[str, str]]:
    """Pure. The (initiative, phase) of each stored row finished quarantined, the initiative review's row left out."""
    return sorted((str(r.get("initiative")), str(r.get("phase"))) for r in rows
                  if r.get("state") == "finished" and r.get("outcome") == "quarantined"
                  and r.get("phase") != phase_pick.REVIEW_PHASE)


def cap_commits(rounds: Mapping[str, Sequence[Mapping[str, object]]], repo_of: Callable[[str], str],
                git: GitRun = run_git, fetch: bool = True) -> dict[str, list[dict[str, object]]]:
    """Edge. For each `<initiative>/<phase>` of `rounds` that ends on a cap quarantine whose final review is not
    granted yet (`cap_tip_moved.cap_quarantine`), the commits its branch gained since, as origin holds it: fetched into
    the initiative's repository (`repo_of`) as `refs/remotes/origin/epic/<initiative>/<phase>`, then listed
    (`cap_tip_moved.log_args`). A phase with no repository, or whose fetch or log fails, is left out: nothing moved.
    With `fetch` False nothing is fetched and the log reads the ref the last fetch left (a read-only status)."""
    out: dict[str, list[dict[str, object]]] = {}
    for key, rows in sorted(rounds.items()):
        initiative, _, phase = key.rpartition("/")
        quarantine = cap_tip_moved.cap_quarantine(rows)
        recorded = repo_of(initiative) if quarantine is not None and not quarantine.extra_used else ""
        if quarantine is None or not recorded:
            continue
        clone = repo_path.expand(recorded, os.path.expanduser("~"))
        branch = landing_ops.phase_branch(initiative, phase)
        remote = f"refs/remotes/origin/{branch}"
        fetched = git(["-C", clone, "fetch", "--quiet", "origin", f"+refs/heads/{branch}:{remote}"])[0] if fetch else 0
        listed, text = git(["-C", clone, *cap_tip_moved.log_args(quarantine, remote)]) if fetched == 0 else (1, "")
        if listed == 0:
            out[key] = [{"sha": c.sha, "at": c.at, "trailers": {k: list(v) for k, v in c.trailers.items()}}
                        for c in cap_tip_moved.parse_log(text)]
    return out


def quarantine_facts(url: str, stored: Sequence[Mapping[str, object]], repo_of: Callable[[str], str],
                     fetch: bool = True,
                     ) -> tuple[dict[str, list[dict[str, object]]], dict[str, list[dict[str, object]]]]:
    """Edge. The review rounds of each phase of `stored` finished quarantined, keyed `<initiative>/<phase>`, and the
    commits each cap quarantine's branch gained since (`cap_commits`, fetching only when `fetch`). A store that
    cannot be read gives no rounds."""
    from harness import store_api

    held = store_api.quarantined_rounds(url, quarantined_phases(stored))
    rounds = held if not isinstance(held, (store_api.Failed, store_api.NotAvailable)) else {}
    return rounds, cap_commits(rounds, repo_of, fetch=fetch)


def read_phase_queue(runs_dir: Path, profile: Mapping[str, object], work_rows: Sequence[Mapping[str, object]],
                     repo_of: Callable[[str], str]) -> PhaseQueueFacts:
    """Edge. `work_rows` is the tick's own cached read of `work_items`. When `phase_queue` cannot be read the fact says
    so (`readable` False): the phase model is still known from `work_rows`, so the old-model gate holds, and the
    planner writes nothing to a queue it could not read. `repo_of` maps an initiative to its repository, where a cap
    quarantine's branch is read for a final review."""
    from harness import store_api

    phase, closed = initiative_sets(work_rows)
    url = run_store.store_url_for(runs_dir)
    rows = store_api.phase_queue_rows(url)
    review = store_api.phase_review_facts(url, phase)
    unread = (store_api.Failed, store_api.NotAvailable)
    rollups, tasks = review if not isinstance(review, unread) else ([], [])
    whole = store_api.initiative_review_facts(url, phase)  # unread: no record is assembled, so no review is planned
    records, rounds = whole if not isinstance(whole, unread) else ([], {})
    stored = rows if not isinstance(rows, unread) else []
    quarantined, commits = quarantine_facts(url, stored, repo_of)
    return {
        "rows": stored,
        "readable": not isinstance(rows, unread) and not isinstance(review, unread),
        "lane_prereqs": chair_capacity.chair_lane_prereqs(profile),
        "phase_initiatives": phase, "closed": closed, "tasks": tasks, "rollups": rollups,
        "records": [dict(r) for r in records], "initiative_rounds": rounds,
        "releases": release_gate.initiative_values(work_rows, "target_release"),
        "priorities": initiative_priorities(work_rows),
        "kinds": release_gate.initiative_values(work_rows, "kind"),
        "quarantined_rounds": quarantined,
        "cap_commits": commits,
    }
