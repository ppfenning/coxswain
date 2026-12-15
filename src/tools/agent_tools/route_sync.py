"""The pure planner for the one-way GitHub Projects mirror: work-store items
in, `gh` steps out. No subprocess, filesystem or clock; the edge hands in plain data."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from agent_tools.route_profile import PROJECT_SHAPE

_RELEASE_LINE = re.compile(r"^Target release:[ \t]*(\d+(?:\.\d+)*)\.?[ \t]*$", re.MULTILINE)

_STATE_LABEL = {
    "intake": "Queued",
    "queued": "Queued",
    "decomposed": "Decomposed",
    "ready": "Ready",
    "in_flight": "Running",
    "running": "Running",
    "quarantined": "Quarantined",
    "done": "Landed",
    "landed": "Landed",
}

_LABEL = "coxswain"

# States with no board label whose issue still syncs: `approved` is what an item is when `runs land`
# syncs it before the PR opens, `dropped` is closed. Any other unlabelled state stays a refusal.
_ISSUE_ONLY = frozenset({"approved", "dropped"})
_CLOSING = frozenset({"done", "dropped"})


@dataclass(frozen=True)
class Item:
    id: str
    title: str
    body: str
    repo: str
    state: str
    phase: str
    run: str | dict
    cost_usd: float
    gate: str
    issue: str | None
    parent: str | None = None
    parent_issue: str | None = None
    initiative: bool = False
    pr_url: str = ""
    release: str = ""
    repo_named: str = ""  # the `repo:` value as written, kept when it does not resolve
    repo_error: str = ""  # why `repo` is empty when the item named one that does not resolve; a sync refuses with it
    landed_pr: str = ""  # the PR number a landed task records in `landed`, "" when none
    marker_key: str = ""  # unique per item, unlike a task id; `item_key` falls back to the id when empty

    def __post_init__(self) -> None:
        # Frozen dataclass: the one write is the normalised issue, so every reader sees the bare number.
        parsed = parse_issue(self.issue)
        if isinstance(parsed, int):
            object.__setattr__(self, "issue", str(parsed))


@dataclass(frozen=True)
class IssueError:
    raw: str


def parse_issue(raw: str | int | None) -> int | IssueError:
    """The issue number in a front-matter value. One pair of matching quotes around digits is stripped,
    because `route.parse_frontmatter` unquotes only double quotes. Anything else is an `IssueError`,
    and `Item` leaves that value for `gh` to refuse with its own message."""
    text = str(raw).strip() if raw is not None and not isinstance(raw, bool) else ""
    unquoted = text[1:-1] if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"" else text
    return int(unquoted) if unquoted.isascii() and unquoted.isdigit() else IssueError(str(raw))


_RECORD_RUN = re.compile(r"""[{,]\s*run:\s*(['"]?)([^\s,'"}]+)\1""")


def run_id_of(value: object) -> str:
    """The run id in an attempt value: a plain id, a dict with `run`, or the flow-mapping text
    `{run: id, ...}` that `route.parse_frontmatter` hands back for a record. Never the record itself."""
    if isinstance(value, dict):
        run = value.get("run")
        return run if isinstance(run, str) else ""
    text = value.strip() if isinstance(value, str) else ""
    if not text.startswith("{"):
        return text
    match = _RECORD_RUN.search(text)
    return match.group(2) if match else ""


def parse_release(body: str) -> str:
    """The version on a body line `Target release: <version>.`, or `""`. The body line is the only source;
    a `release:` front-matter key is not read. The first matching line wins."""
    match = _RELEASE_LINE.search(body)
    return match.group(1) if match else ""


def epic_release(releases: list[str]) -> str:
    """The latest of `releases`, compared as dotted integers so 2026.10.10 follows 2026.10.5. `""` when none."""
    named = [r for r in releases if r]
    return max(named, key=lambda r: tuple(int(part) for part in r.split("."))) if named else ""


_PR_NUMBER = re.compile(r"(\d+)/?$")


def landed_pr_of(value: object) -> str:
    """The PR number in a task's `landed` value, `""` when it names none. The store records the dict
    `{"at": ..., "pr": N}`; `pr` may be a number or the PR's URL. Any other value (`true`, a list) names no PR."""
    raw = str(value.get("pr") or "") if isinstance(value, dict) else ""
    number = _PR_NUMBER.search(raw)
    return number.group(1) if number else ""


CHECKLIST_OPEN = "<!-- coxswain:tasks -->"
CHECKLIST_CLOSE = "<!-- /coxswain:tasks -->"


# Every issue the sync creates ends with its item's key on a hidden last line, so an issue whose number never reached
# the item's file (a crash between `gh issue create` and the write-back) is found again instead of created twice. Only
# the last line counts: a body that quotes a marker anywhere else keeps the text and claims nothing.
_MARKER_LINE = re.compile(r"<!-- coxswain:item (.+) -->")


def item_key(item: Item) -> str:
    """Pure. The key an item's marker carries: unique per item, where a task id alone is not (two initiatives may
    each hold a task `t1`). `marker_key` when the edge set one, else the id."""
    return item.marker_key or item.id


def item_marker(key: str) -> str:
    return f"<!-- coxswain:item {key} -->"


def _split_marker(body: str) -> tuple[str, str | None]:
    """Pure. `body` without a marker on its last line, and that marker's key; `(body, None)` when the last line is
    not one. The inverse of `marked_body`: `_split_marker(marked_body(k, b)) == (b, k)` for every `b`."""
    head, sep, last = body.rstrip().rpartition("\n")
    found = _MARKER_LINE.fullmatch(last)
    if found is None:
        return body, None
    return (head.removesuffix("\n") if sep else ""), found.group(1)


def marked_body(key: str, body: str) -> str:
    """Pure. `body` as the issue carries it: unchanged, then a blank line and the item's marker as its last line."""
    return f"{body}\n\n{item_marker(key)}" if body else item_marker(key)


def unmarked(body: str) -> str:
    """Pure. An issue body without its last-line marker: what the work item itself holds."""
    return _split_marker(body)[0]


def marked_issues(rows: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """Pure. Item key to issue number for every row (`number`, `body`) whose body ends with an item marker. Two
    issues marked for one item resolve to the lower number, the one created first."""
    found: dict[str, str] = {}
    for row in sorted(rows, key=lambda r: int(r.get("number") or 0), reverse=True):
        key = _split_marker(str(row.get("body") or ""))[1]
        if key is not None:
            found[key] = str(row["number"])
    return found


def checklist_line(task: Item) -> str:
    """`- [x] <title>: done, PR #12`; the box is ticked only for a done task."""
    pr = f", PR #{task.landed_pr}" if task.landed_pr else ""
    return f"- [{'x' if task.state == 'done' else ' '}] {task.title}: {task.state}{pr}"


def replace_block(body: str, lines: Sequence[str]) -> str:
    """`body` with the marked checklist block replaced by `lines`, or appended when it has none.
    Every character outside the two markers is returned unchanged."""
    block = "\n".join([CHECKLIST_OPEN, *lines, CHECKLIST_CLOSE])
    start = body.find(CHECKLIST_OPEN)
    end = body.find(CHECKLIST_CLOSE, start + len(CHECKLIST_OPEN)) if start != -1 else -1
    if end != -1:
        return body[:start] + block + body[end + len(CHECKLIST_CLOSE) :]
    return f"{body}\n\n{block}" if body.strip() else block


def with_checklists(items: list[Item], universe: Sequence[Item], scope: str) -> list[Item]:
    """`items` with each initiative that has tasks in `universe` carrying their checklist block in its body.
    `all` is unchanged: its tasks have issues of their own, linked as sub-issues."""
    if scope == "all":
        return items
    tasks_of = {i.id: [t for t in universe if t.parent == i.id] for i in items if i.initiative}
    return [
        replace(i, body=replace_block(i.body, [checklist_line(t) for t in tasks_of[i.id]]))
        if i.initiative and tasks_of[i.id]
        else i
        for i in items
    ]


ROLLUP_PREFIX = "release-fixes:"


def rollup_title(version: str) -> str:
    return f"{version} fixes"


def _fix_groups(
    universe: Sequence[Item], scope: str, threshold: Mapping[str, Any]
) -> dict[str, list[tuple[Item, Item]]]:
    """`{version: [(initiative, task)]}` for the one-task initiatives below `threshold` that name a target
    release, under `epics` only. A one-task initiative with no release is in no group: it stays in the store."""
    if scope != "epics":
        return {}
    tasks_of = {i.id: [t for t in universe if t.parent == i.id] for i in universe if i.initiative and i.release}
    groups: dict[str, list[tuple[Item, Item]]] = {}
    for initiative in (i for i in universe if i.id in tasks_of):
        tasks = tasks_of[initiative.id]
        if len(tasks) == 1 and not is_epic(threshold, tasks):
            groups.setdefault(initiative.release, []).append((initiative, tasks[0]))
    return groups


def rollup_items(universe: Sequence[Item], scope: str, threshold: Mapping[str, Any]) -> list[Item]:
    """One `<version> fixes` initiative item per release, its body the checklist of that release's one-task
    fixes. Its `issue` is None; `link_rollups` fills it from the issues on file."""
    return [
        Item(
            id=f"{ROLLUP_PREFIX}{version}",
            title=rollup_title(version),
            body=replace_block("", [checklist_line(t) for t in sorted((t for _, t in pairs), key=lambda t: t.id)]),
            repo=pairs[0][0].repo,
            state="done" if all(t.state in _CLOSING for _, t in pairs) else "ready",
            phase="",
            run="",
            cost_usd=0.0,
            gate="",
            issue=None,
            initiative=True,
            release=version,
        )
        for version, pairs in sorted(_fix_groups(universe, scope, threshold).items())
    ]


def rollup_for(universe: Sequence[Item], scope: str, threshold: Mapping[str, Any], member_id: str) -> Item | None:
    """The roll-up item holding the one-task initiative or task `member_id`, None when it is in none."""
    rollups = {r.id: r for r in rollup_items(universe, scope, threshold)}
    return next(
        (
            rollups[f"{ROLLUP_PREFIX}{version}"]
            for version, pairs in _fix_groups(universe, scope, threshold).items()
            if any(member_id in (initiative.id, task.id) for initiative, task in pairs)
        ),
        None,
    )


def link_rollups(items: list[Item], issues: Mapping[str, Mapping[str, Any]]) -> list[Item]:
    """`items` with each roll-up's `issue` set to the one on file titled `<version> fixes` (the lowest number
    when there are several), so a sync never opens a second one. A settled roll-up with none is dropped."""
    by_repo_title: dict[tuple[str, str], str] = {}
    by_title: dict[str, str] = {}

    def _sort_key(key: str) -> tuple[int, str]:
        num = key.rpartition("#")[2] if "#" in key else key
        return (len(num), num)

    for key in sorted(issues, key=_sort_key, reverse=True):
        title = issues[key].get("title", "")
        if "#" in key:
            repo, _, num = key.rpartition("#")
            by_repo_title[(repo, title)] = num
        else:
            by_title[title] = key
    linked = []
    for item in items:
        if item.id.startswith(ROLLUP_PREFIX) and item.issue is None:
            number = by_repo_title.get((item.repo, item.title))
            if number is None:
                number = by_title.get(item.title)
        else:
            number = item.issue
        if number is None and item.id.startswith(ROLLUP_PREFIX) and item.state == "done":
            continue
        linked.append(replace(item, issue=number))
    return linked


def _fields(item: Item) -> dict | None:
    """The board's six field values, plus `Release` when the item names one, or `None` for an unrecognized
    `item.state` — a step-less refusal, not a `KeyError` three calls up."""
    label = _STATE_LABEL.get(item.state)
    if label is None:
        return None
    return {
        "State": label,
        "Phase": item.phase,
        "Run": run_id_of(item.run),
        "Cost": f"${item.cost_usd:.2f}",
        "Gate": item.gate,
        "PR": item.pr_url,
        **({"Release": item.release} if item.release else {}),
    }


def _lookup(table: Mapping[str, Any], repo: str, issue: str | None) -> Any:
    """Look up `issue` in `table` by `repo#issue` when repo-qualified keys are present, else bare `issue`."""
    if issue is None:
        return None
    if "#" in issue:
        return table.get(issue)
    qualified = f"{repo}#{issue}" if repo else ""
    if qualified and qualified in table:
        return table[qualified]
    if any("#" in k for k in table):
        return None
    return table.get(issue)


def _step_issue_key(
    item: Item, issues: Mapping[str, Any], project_items: Mapping[str, Any], multi_repo: bool
) -> str | None:
    """The issue key carried on planned steps: `repo#number` whenever multiple repos or qualified maps are in play."""
    if item.issue is None:
        return None
    if "#" in item.issue or not item.repo:
        return item.issue
    qualified = f"{item.repo}#{item.issue}"
    if multi_repo or qualified in issues or qualified in project_items:
        return qualified
    return item.issue


def _issue_steps(item: Item, issues: dict, key: str | None) -> tuple[list[dict], str | None]:
    """`issue_create` with no issue key, `issue_edit` when the labelled issue
    on file has drifted (its item marker aside, `marked_body`), no step when `item.issue` is not in `issues` (it
    lost the `coxswain` label, or is gone — nothing on file to edit against).
    The paired key is the item's own issue key, or `None` for a fresh item —
    not a work-store id standing in for one — that the edge fills in once
    `issue_create` runs."""
    if item.issue is None:
        step = {"kind": "issue_create", "repo": item.repo, "title": item.title,
                 "body": marked_body(item_key(item), item.body), "label": _LABEL, "item_id": item.id,
                 "marker": item.marker_key}
        return [step], None
    stored = _lookup(issues, item.repo, item.issue)
    if stored is not None and (stored.get("title") != item.title or unmarked(stored.get("body") or "") != item.body):
        return [{"kind": "issue_edit", "issue": key, "title": item.title,
                 "body": marked_body(item_key(item), item.body)}], key
    return [], key


def _project_steps(key: str | None, repo: str, issue: str | None, wanted: dict, project_items: dict) -> list[dict]:
    """`project_add` when no project item exists yet, then a `project_set`
    per differing field. A `None` key (fresh item) never matches, so both
    always plan, carrying `issue: None` for the edge to resolve. A card value
    that is non-empty and differs is carried as `was`, so the report shows it lost."""
    current = _lookup(project_items, repo, issue)
    known = current or {}
    add_step = [{"kind": "project_add", "issue": key}] if current is None else []
    set_steps = [{"kind": "project_set", "issue": key, "field": field, "value": value,
                  **({"was": known[field]} if known.get(field) else {})}
                 for field, value in wanted.items() if (known.get(field) or "") != value]
    return add_step + set_steps


def _close_steps(item: Item, issues: dict, key: str | None) -> list[dict]:
    """`issue_close` when the item is `done` or `dropped` and its labelled issue on file is open.
    An initiative card reads Done on the board, but closing its issue is not this sync's call."""
    if item.initiative:
        return []
    stored = _lookup(issues, item.repo, item.issue) if item.issue else None
    is_open = stored is not None and str(stored.get("state", "")).upper() == "OPEN"
    return [{"kind": "issue_close", "issue": key}] if item.state in _CLOSING and is_open else []


def _link_steps(item: Item, key: str | None, planned_ids: frozenset) -> list[dict]:
    """`sub_issue_link` of the item's issue under its initiative's issue, when that
    issue is on file or the initiative is planned in this same run. A `None` issue
    is filled in by the edge once `issue_create` has run."""
    if item.parent is None or not (item.parent_issue or item.parent in planned_ids):
        return []
    return [{"kind": "sub_issue_link", "repo": item.repo, "parent_item": item.parent,
             "parent_issue": item.parent_issue, "child_item": item.id, "child_issue": key}]


def _milestone_steps(item: Item, key: str | None) -> list[dict]:
    """`milestone_set` on an epic's issue when its tasks name a release. Tasks get the Release field only."""
    if not (item.initiative and item.release):
        return []
    return [{"kind": "milestone_set", "repo": item.repo, "issue": key, "title": item.release}]


def _item_steps(
    item: Item, issues: dict, project_items: dict, planned_ids: frozenset, multi_repo: bool
) -> list[dict]:
    wanted = _fields(item)
    if wanted is None and item.state not in _ISSUE_ONLY:
        return [{"kind": "refuse", "item_id": item.id, "detail": f"unknown state: {item.state!r}"}]
    if not item.repo and item.issue is None:
        return [{"kind": "refuse", "item_id": item.id, "detail": "no repository resolves for this item"}]
    step_key = _step_issue_key(item, issues, project_items, multi_repo)
    issue_steps, key = _issue_steps(item, issues, step_key)
    project_steps = [] if wanted is None else _project_steps(key, item.repo, item.issue, wanted, project_items)
    writeback = ([{"kind": "writeback", "item_id": item.id, "issue": key, "marker": item.marker_key}]
                 if item.issue is None else [])
    return (issue_steps + project_steps + writeback + _milestone_steps(item, key)
            + _link_steps(item, key, planned_ids) + _close_steps(item, issues, key))


SCOPES = ("all", "epics", "initiatives")


def resolve_scope(profile_scope: str | None, cartridge: Mapping[str, Any]) -> str:
    """The cartridge's `policy.tracker_scope` over the profile's `tracker_scope`, `all` when neither names one.
    Raises `ValueError` for a value outside `SCOPES`: a misspelt narrowing setting must not read as `all`."""
    named = (cartridge.get("policy") or {}).get("tracker_scope") or profile_scope or "all"
    if named not in SCOPES:
        raise ValueError(f"tracker_scope {named!r} is not one of {', '.join(SCOPES)}")
    return named


def resolve_project(profile_value: str | None, cartridge: Mapping[str, Any]) -> str | None:
    """The cartridge's `policy.tracker_project` over the profile's `tracker_project`, `None` when neither names one.
    Raises `ValueError` for a value that is not `<org>/<number>`: a misspelt board must not fall through to find-or-create."""
    named = (cartridge.get("policy") or {}).get("tracker_project") or profile_value
    if named is None:
        return None
    if not isinstance(named, str) or not PROJECT_SHAPE.fullmatch(named):
        raise ValueError(f"tracker_project {named!r} is not <org>/<number>")
    return named


def is_epic(threshold: Mapping[str, Any], tasks: Sequence[Item]) -> bool:
    """True when an initiative with these `tasks` meets the cartridge's `epic_threshold`.
    A copy of graphs' `_contract.epic_shape` epic test (src/graphs/graphs/_contract.py), because tools does not
    import graphs; the defaults are that function's, and a change there must be made here too."""
    return (len({t.phase for t in tasks}) >= int(threshold.get("phases_min", 2))
            or len(tasks) >= int(threshold.get("tickets_min", 3))
            or (bool(threshold.get("multi_repo", True)) and len({t.repo for t in tasks}) > 1))


def scoped(items: list[Item], scope: str, threshold: Mapping[str, Any]) -> list[Item]:
    """The items `scope` syncs. `all` keeps every item. `initiatives` keeps every initiative and `epics` only
    those meeting `threshold`. Under both, any other item is kept only when it has an `issue`.
    The store cannot tell a hand-set `issue:` from one an earlier sync wrote back, so the task issues this
    sync made before the scope existed count as operator-linked: they keep syncing and closing. Removing them
    from the board is the prune task, not this one."""
    if scope == "all":
        return items
    tasks_of = {i.id: [t for t in items if t.parent == i.id] for i in items if i.initiative}
    return [i for i in items
            if (i.issue is not None if not i.initiative
                else scope == "initiatives" or is_epic(threshold, tasks_of[i.id]))]


def is_settled(item: Item, universe: Sequence[Item]) -> bool:
    """An item is settled when it is done or dropped. An initiative is settled when it has tasks in `universe`
    (the unscoped store) and all of them are done or dropped; its own state stays `ready` once a task is dropped."""
    tasks = [t for t in universe if t.parent == item.id]
    return item.state in _CLOSING or (item.initiative and bool(tasks) and all(t.state in _CLOSING for t in tasks))


def unbackfilled(items: list[Item], universe: Sequence[Item], scope: str, backfill: bool) -> list[Item]:
    """`items` without the settled ones that have no `issue` yet, so a narrowed scope starts the board with open
    items only. `all` and `backfill` keep every item; an item with an `issue`, hand-set or not, always stays."""
    if scope == "all" or backfill:
        return items
    return [i for i in items if i.issue is not None or not is_settled(i, universe)]


def split_unresolved(items: Sequence[Item], universe: Sequence[Item]) -> tuple[list[Item], list[Item], list[Item]]:
    """`(actionable, settled, open)`: `items` whose repo resolves, then those whose repo does not, split by settled or open.

    An initiative is settled when it has tasks and all of them, looked up in `universe` (the unscoped store, since a
    narrowed scope drops issue-less tasks), are done or dropped; its own state stays `ready` once a task is dropped.
    """
    bad = [i for i in items if i.repo_error]
    return ([i for i in items if not i.repo_error],
            [i for i in bad if is_settled(i, universe)], [i for i in bad if not is_settled(i, universe)])


def initiative_facts(items: list[Item], scope: str, threshold: Mapping[str, Any],
                     initiative_id: str | None, task_id: str) -> tuple[str | None, bool]:
    """`(issue, last)` for the task `task_id` in the initiative `initiative_id`: the initiative's issue when
    the scope syncs it and it has one, and whether every other task of it is closed. `(None, False)` otherwise."""
    kept = {i.id: i for i in scoped(items, scope, threshold) if i.initiative}
    initiative = kept.get(initiative_id or "")
    if initiative is None:
        return None, False
    others = [t for t in items if t.parent == initiative.id and t.id != task_id]
    return initiative.issue, all(t.state in _CLOSING for t in others)


def _linked_task_steps(item: Item, issues: dict, project_items: dict, multi_repo: bool) -> list[dict]:
    """An operator-linked task under a narrowed scope: its fields on a card that already exists, then its close.
    No create, edit, project add, writeback or sub-issue link: sync never makes a task issue in this scope."""
    wanted = _fields(item)
    key = _step_issue_key(item, issues, project_items, multi_repo)
    card = _lookup(project_items, item.repo, item.issue)
    sets = _project_steps(key, item.repo, item.issue, wanted, project_items) if wanted is not None and card is not None else []
    return sets + _close_steps(item, issues, key)


def plan(items: list[Item], issues: dict, project_items: dict, tracker: str, scope: str = "all") -> list[dict]:
    """Steps grouped per item, create/edit then add then sets then writeback,
    so the edge runs them top to bottom. Empty unless tracker is `github-projects`.
    `items` are already narrowed by `scoped`; with a scope other than `all`, a task gets `_linked_task_steps`."""
    if tracker != "github-projects":
        return []
    planned_ids = frozenset(item.id for item in items)
    multi_repo = len({item.repo for item in items if item.repo}) > 1
    return [step for item in items
            for step in (_item_steps(item, issues, project_items, planned_ids, multi_repo)
                         if scope == "all" or item.initiative
                         else _linked_task_steps(item, issues, project_items, multi_repo))]


def _sync_made_issue(item: Item, issues: Mapping[tuple[str, str], Mapping[str, Any]],
                     initiative_keys: frozenset) -> Mapping[str, Any] | None:
    """The `coxswain`-labelled row for an unsettled task's issue in its own repo, else None. `issues` is keyed
    `(repo, number)`, so a labelled issue in another repo never stands in for an unlabelled one linked by hand."""
    key = (item.repo, item.issue)
    skip = (item.initiative or item.parent is None or not item.repo or bool(item.repo_error)
            or item.state in _CLOSING or key in initiative_keys)
    return None if skip else issues.get(key)


def _task_prune_steps(item: Item, stored: Mapping[str, Any], cards: Mapping[tuple[str, str], str],
                      scope: str) -> list[dict]:
    """`issue_prune` while the issue is open, `card_remove` while it has a card. A closed issue keeps its card step,
    so a card left by a failed delete is found again."""
    is_open = str(stored.get("state", "")).upper() == "OPEN"
    card = cards.get((item.repo, item.issue))
    prune = [{"kind": "issue_prune", "issue": item.issue, "repo": item.repo, "title": item.title, "scope": scope}]
    remove = [{"kind": "card_remove", "issue": item.issue, "repo": item.repo, "card": card}]
    return (prune if is_open else []) + (remove if card else [])


def prune_steps(items: Sequence[Item], issues: Mapping[tuple[str, str], Mapping[str, Any]],
                cards: Mapping[tuple[str, str], str], scope: str) -> list[dict]:
    """The steps that prune the sync-made task issues and cards outside `scope`. Empty under `all`. `items` is the
    whole store, repos resolved; `issues` and `cards` are keyed `(repo, number)`. The dry run and the real run
    both take this one list."""
    if scope == "all":
        return []
    initiative_keys = frozenset((i.repo, i.issue) for i in items if i.initiative and i.issue)
    found = [(item, _sync_made_issue(item, issues, initiative_keys)) for item in items]
    return [step for item, stored in found if stored is not None for step in _task_prune_steps(item, stored, cards, scope)]


def _line(step: dict) -> str:
    kind = step["kind"]
    if kind == "issue_prune":
        return f"issue_prune {step['issue']} {step['repo']}: {step['title']!r} (close as not planned)"
    if kind == "card_remove":
        return f"card_remove {step['issue']} {step['repo']}"
    if kind == "issue_create":
        return f"issue_create {step['repo']}: {step['title']!r}"
    if kind == "issue_edit":
        return f"issue_edit {step['issue']}: {step['title']!r}"
    if kind == "project_add":
        return f"project_add {step['issue'] or '(new issue)'}"
    if kind == "project_set":
        line = f"project_set {step['issue'] or '(new issue)'} {step['field']}={step['value']}"
        return f"{line} overwrote {step['was']!r}" if "was" in step else line
    if kind == "issue_close":
        return f"issue_close {step['issue']}"
    if kind == "milestone_set":
        return f"milestone_set {step['issue'] or '(new issue)'} {step['title']}"
    if kind == "sub_issue_link":
        return f"sub_issue_link {step['child_issue'] or '(new issue)'} under {step['parent_item']}"
    if kind == "writeback":
        return f"writeback {step['item_id']} -> {step['issue'] or '(new issue)'}"
    return f"refuse {step['item_id']}: {step['detail']}"


def render(steps: list[dict]) -> list[str]:
    """One line per step, for `--dry-run`."""
    return [_line(step) for step in steps]
