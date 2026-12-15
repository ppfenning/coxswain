from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import TypedDict, cast

from core.jsontypes import is_mapping, is_object_mapping

# `land_at` answers one question: which level opens a pull request on origin. Everything below it completes locally.
# `initiative` is the default; `ticket` is its permanent alias, so no cartridge or `initiative.md` needs editing.
# `level` (one pull request per phase) is retired: it is still read, with a warning, and treated as `initiative`.
INITIATIVE = "initiative"
TASK = "task"
LAND_AT_VALUES = (INITIATIVE, TASK)
LAND_AT_ALIASES = {"ticket": INITIATIVE, "level": INITIATIVE}
RETIRED_LAND_AT = ("level",)
ACCEPTED_LAND_AT = (*LAND_AT_VALUES, *LAND_AT_ALIASES)
DEFAULT_LAND_AT = INITIATIVE


def canonical_land_at(value: object) -> str | None:
    """`initiative` or `task` for any accepted spelling (`ticket` and the retired `level` read as `initiative`); None for anything else."""
    if not isinstance(value, str):
        return None
    if value in LAND_AT_VALUES:
        return value
    return LAND_AT_ALIASES.get(value)


def is_initiative(value: object) -> bool:
    """True for `initiative` and the spellings that read as it (`ticket`, the retired `level`); False for `task`, an
    absent value and anything else. Use it wherever a stored or recorded `land_at` is compared."""
    return canonical_land_at(value) == INITIATIVE


def retired_land_at_warning(value: object, where: str) -> str | None:
    """The warning a retired `land_at` value earns, None for every other value."""
    if value in RETIRED_LAND_AT:
        return (f"{where} land_at {value!r} is retired: per-phase pull requests no longer exist; "
                f"it is treated as {INITIATIVE!r} (one pull request per initiative)")
    return None


def _checked(value: object, where: str) -> str:
    canonical = canonical_land_at(value)
    if canonical is not None:
        return canonical
    allowed = ", ".join(repr(v) for v in ACCEPTED_LAND_AT)
    raise ValueError(f"{where} land_at must be one of {allowed}, got {value!r}")


def resolve_land_at(cartridge: Mapping[str, object], initiative_land_at: object) -> str:
    """The initiative value, else the cartridge or overlay value, else `initiative`; every value given is validated,
    and every accepted spelling comes back canonical (`initiative` or `task`)."""
    landing = cartridge.get("landing_areas")
    configured = landing.get("land_at") if is_mapping(landing) else None
    # Both places are checked even when the initiative overrides, so a bad cartridge never hides.
    checked_config = None if configured is None else _checked(configured, "cartridge")
    checked_initiative = None if initiative_land_at is None else _checked(initiative_land_at, "initiative")
    return checked_initiative or checked_config or DEFAULT_LAND_AT


def land_at_warnings(cartridge: Mapping[str, object], initiative_land_at: str | None) -> list[str]:
    """One warning per retired `land_at` value given, the cartridge's first."""
    landing = cartridge.get("landing_areas")
    configured = landing.get("land_at") if is_mapping(landing) else None
    found = (retired_land_at_warning(configured, "cartridge"), retired_land_at_warning(initiative_land_at, "initiative"))
    return [w for w in found if w is not None]


_BRANCH_FORBIDDEN = frozenset("~^:?*[\\")


def valid_branch(value: object, where: str) -> str:
    """A bare branch name under git's ref-name rules; a non-string or any broken rule raises."""
    ok = (
        isinstance(value, str)
        and value != ""
        and not any(c.isspace() or c < " " or c == "\x7f" or c in _BRANCH_FORBIDDEN for c in value)
        and ".." not in value
        and "@{" not in value
        and not value.startswith(("-", "/"))
        and not value.endswith(("/", ".", ".lock"))
    )
    if ok:
        return cast("str", value)
    raise ValueError(f"{where} target_branch must be a valid branch name, got {value!r}")


def _branch_ok(value: object) -> bool:
    try:
        valid_branch(value, "")
    except ValueError:
        return False
    return True


_KIND_WORD = re.compile(r"[a-z0-9-]+")


def is_kind_word(value: object) -> bool:
    """True for a lowercase word of letters, digits and hyphens: the `kind:` an intake carries and a `base_by_kind` key."""
    return isinstance(value, str) and _KIND_WORD.fullmatch(value) is not None


def base_by_kind_problems(value: object) -> list[str]:
    """Problems with `landing_areas.base_by_kind`: it must map a lowercase word to a valid branch name; absent is fine."""
    if value is None:
        return []
    if is_object_mapping(value) and all(is_kind_word(word) and _branch_ok(branch) for word, branch in value.items()):
        return []
    return ["landing_areas.base_by_kind must map a lowercase word to a valid branch name"]


def resolve_target_branch(
    cartridge: Mapping[str, object], epic_branch: str | None, initiative_branch: str | None, kind: str | None = None
) -> str | None:
    """The initiative value, else `landing_areas.base_by_kind[kind]`, else the epic, else `landing_areas.target_branch`,
    else None; every value given, and every `base_by_kind` entry, is validated."""
    landing = cartridge.get("landing_areas")
    configured = landing.get("target_branch") if is_mapping(landing) else None
    by_kind = landing.get("base_by_kind") if is_mapping(landing) else None
    entries = {word: valid_branch(branch, "base_by_kind") for word, branch in by_kind.items()} if is_mapping(by_kind) else {}
    # Validate all of them even when a higher one wins, so a bad lower value never hides.
    checked = [
        None if value is None else valid_branch(value, where)
        for value, where in (
            (initiative_branch, "initiative"),
            (entries.get(kind) if kind is not None else None, "base_by_kind"),
            (epic_branch, "epic"),
            (configured, "cartridge"),
        )
    ]
    return next((value for value in checked if value is not None), None)


def land_gate_level(land_at: str) -> str:
    """The granularity at which the human approval gate applies: the `land_at` value itself."""
    return _checked(land_at, "gate")


def phase_land_deferred(land_at: str, phase: str, phases: Sequence[str]) -> bool:
    """True only at `initiative` for a phase that is not the last of `phases` (workstore.phases order)."""
    return _checked(land_at, "phase") == INITIATIVE and bool(phases) and phase != phases[-1]


def phase_counts_complete(land_at: str, states: Sequence[tuple[str, bool]]) -> bool:
    """Every (state, merged) is done or dropped, or approved and merged unless `land_at` is `task`; empty is True."""
    merged_counts = _checked(land_at, "phase") != TASK
    return all(s in ("done", "dropped") or (merged_counts and s == "approved" and merged) for s, merged in states)


def need_met(land_at: str, state: str, merged: bool) -> bool:
    """An unmerged approved task is met only above `land_at` task."""
    level = _checked(land_at, "need")
    return state in ("done", "dropped") or (state == "approved" and (merged or level != TASK))


def pr_branch_name(initiative: str) -> str:
    """The pre-template name of an initiative branch. Branches cut before the landing record existed carry it, and
    adopt keeps them under it; a new initiative's branch comes from `initiative_branch_name`."""
    return f"pr/{initiative}"


def phase_merge_ready(land_at: str, task_states: Sequence[str], quarantined: Sequence[bool]) -> bool:
    """`quarantined` holds one flag per task; ready only at `initiative`, never empty, never with a quarantined task."""
    return (
        _checked(land_at, "phase") == INITIATIVE
        and bool(task_states)
        and not any(quarantined)
        and all(s in ("approved", "done", "dropped") for s in task_states)
    )


def pr_stage(phase: str, phases: Sequence[str]) -> str:
    """`ready` for the last of `phases` (so a one-phase initiative), `draft` for the first, else `update`."""
    if phases and phase == phases[-1]:
        return "ready"
    if phases and phase == phases[0]:
        return "draft"
    return "update"


# -- The initiative's one branch and one pull request -------------------------------------------------------------
# One block, `landing_areas.initiative_pr`, sets the branch name, the pull request title and the issue line of the
# body together, all from the same fields of the initiative:
#
#     landing_areas:
#       initiative_pr:
#         branch: "{kind}/{issue}-{name}"        # or a mapping of target branch to template, with `default`
#         kinds: {develop: feature, main: fix}   # `{kind}` per target branch; an initiative's `branch_kind` wins
#         title: "{title}"
#         reference: "Closes #{issue}"
#
# Fields: `id` and `name` (the initiative's slug), `title`, `issue` (the initiative's issue or ticket key), `epic`,
# `epic_issue`, `target` (the resolved parent branch) and `kind`. A template that names a field the initiative does
# not carry is refused by name: a branch that breaks the team's convention is never invented.

DEFAULT_BRANCH_TEMPLATE = "init/{id}"
DEFAULT_TITLE_TEMPLATE = "{title}"
DEFAULT_BRANCH_KIND = "feature"
TEMPLATE_FIELDS = ("id", "name", "title", "issue", "epic", "epic_issue", "target", "kind")
ON_BLOCKED_VALUES = ("hold", "split")
PUSH_INITIATIVE_VALUES = ("at_pr", "early")
PHASE_PRS_VALUES = ("merge", "stacked")
DEFAULT_ON_BLOCKED = "hold"
DEFAULT_PUSH_INITIATIVE = "at_pr"
DEFAULT_PHASE_PRS = "merge"
DEFAULT_PHASE_CAP = 2
DEFAULT_LAND_CAP = 1

_FIELD = re.compile(r"\{([a-z_]+)\}")
_SLUG_DROP = re.compile(r"[^a-z0-9]+")


class TemplateError(ValueError):
    """A landing template is malformed, or names a field the initiative does not carry."""


def _landing(cartridge: Mapping[str, object]) -> Mapping[str, object]:
    landing = cartridge.get("landing_areas")
    return landing if is_mapping(landing) else {}


def _initiative_pr(cartridge: Mapping[str, object]) -> Mapping[str, object]:
    block = _landing(cartridge).get("initiative_pr")
    return block if is_mapping(block) else {}


def branch_slug(text: str) -> str:
    """Lowercase letters, digits and single hyphens: what a title or id contributes to a branch name."""
    return _SLUG_DROP.sub("-", str(text).lower()).strip("-")


def template_fields(template: str) -> tuple[str, ...]:
    """The `{field}` names a template uses, in order, each once."""
    return tuple(dict.fromkeys(_FIELD.findall(template)))


def template_problems(template: object, where: str) -> list[str]:
    """Why `template` cannot be used: not a non-empty string, or it names a field outside `TEMPLATE_FIELDS`."""
    if not isinstance(template, str) or not template.strip():
        return [f"{where} must be a non-empty string, got {template!r}"]
    unknown = [f for f in template_fields(template) if f not in TEMPLATE_FIELDS]
    if unknown:
        return [f"{where} names unknown field(s) {', '.join(unknown)}; the fields are {', '.join(TEMPLATE_FIELDS)}"]
    return []


def render_template(template: str, fields: Mapping[str, object], where: str) -> str:
    """`template` with each `{field}` replaced. A field that is absent or empty raises `TemplateError` naming it."""
    problems = template_problems(template, where)
    if problems:
        raise TemplateError(problems[0])
    missing = [f for f in template_fields(template) if fields.get(f) in (None, "")]
    if missing:
        raise TemplateError(f"{where} {template!r} needs {', '.join(missing)}, which the initiative does not carry")
    return _FIELD.sub(lambda m: str(fields[m.group(1)]), template)


def _branch_template(cartridge: Mapping[str, object], target: str | None) -> str:
    configured = _initiative_pr(cartridge).get("branch")
    if is_mapping(configured):
        chosen = configured.get(target) if target is not None else None
        return cast("str", chosen if chosen is not None else configured.get("default", DEFAULT_BRANCH_TEMPLATE))
    return DEFAULT_BRANCH_TEMPLATE if configured is None else cast("str", configured)


def branch_kind(cartridge: Mapping[str, object], target: str | None, initiative_kind: str | None = None) -> str:
    """The `{kind}` of a branch: the initiative's own `branch_kind`, else `initiative_pr.kinds[<target>]`, else `feature`."""
    if initiative_kind:
        return str(initiative_kind)
    kinds = _initiative_pr(cartridge).get("kinds")
    chosen = kinds.get(target) if is_mapping(kinds) and target is not None else None
    return str(chosen) if chosen else DEFAULT_BRANCH_KIND


class TemplateValues(TypedDict):
    id: str
    name: str
    title: str
    issue: str | None
    epic: object
    epic_issue: str | None
    target: str | None
    kind: str


def template_values(initiative: Mapping[str, object], cartridge: Mapping[str, object], target: str | None,
                    epic_issue: object = None) -> TemplateValues:
    """The fields a template may use, read from an initiative (`id`, `title`, `issue` or `ticket`, `epic`, `branch_kind`)."""
    ident = str(initiative.get("id") or "")
    issue = initiative.get("issue")
    if issue in (None, ""):
        issue = initiative.get("ticket")
    return {
        "id": ident,
        "name": branch_slug(ident),
        "title": str(initiative.get("title") or ident),
        "issue": None if issue in (None, "") else str(issue).lstrip("#"),
        "epic": initiative.get("epic"),
        "epic_issue": None if epic_issue in (None, "") else str(epic_issue).lstrip("#"),
        "target": target,
        "kind": branch_kind(cartridge, target, cast("str | None", initiative.get("branch_kind"))),
    }


def initiative_branch_name(cartridge: Mapping[str, object], initiative: Mapping[str, object], target: str | None,
                           epic_issue: object = None) -> str:
    """The initiative branch: the initiative's own `branch` when it sets one, else the cartridge template rendered
    (default `init/<id>`). The result is checked as a branch name; a missing field or a bad name raises `TemplateError`."""
    own = initiative.get("branch")
    if own:
        name = str(own)
    else:
        name = render_template(_branch_template(cartridge, target), template_values(initiative, cartridge, target, epic_issue),
                               "landing_areas.initiative_pr.branch")
    try:
        return valid_branch(name, "initiative")
    except ValueError as exc:
        raise TemplateError(f"initiative branch {name!r} is not a valid branch name") from exc


def initiative_pr_title(cartridge: Mapping[str, object], initiative: Mapping[str, object], target: str | None,
                        epic_issue: object = None) -> str:
    """The pull request title: `initiative_pr.title` rendered, default the initiative's own title."""
    template = _initiative_pr(cartridge).get("title", DEFAULT_TITLE_TEMPLATE)
    return render_template(cast("str", template), template_values(initiative, cartridge, target, epic_issue), "landing_areas.initiative_pr.title")


def initiative_pr_reference(cartridge: Mapping[str, object], initiative: Mapping[str, object], target: str | None,
                            epic_issue: object = None) -> str | None:
    """The issue line of the pull request body. A configured template (`initiative_pr.reference`, or the flat
    `landing_areas.pr_reference`) is rendered, and a field it lacks raises. With no template the existing issue rule
    applies: `Closes #n` for the initiative's own issue, else `Part of #n` for its epic's, else no line."""
    template = _initiative_pr(cartridge).get("reference", _landing(cartridge).get("pr_reference"))
    values = template_values(initiative, cartridge, target, epic_issue)
    if template is not None:
        return render_template(cast("str", template), values, "landing_areas.initiative_pr.reference")
    if values["issue"] and str(values["issue"]).isdigit():
        return f"Closes #{values['issue']}"
    if values["epic_issue"] and str(values["epic_issue"]).isdigit():
        return f"Part of #{values['epic_issue']}"
    return None


def _one_of(value: object, allowed: Sequence[str], default: str, where: str) -> str:
    if value is None:
        return default
    if isinstance(value, str) and value in allowed:
        return value
    raise ValueError(f"{where} must be one of {', '.join(repr(v) for v in allowed)}, got {value!r}")


def _flag(value: object, default: bool, where: str) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    raise ValueError(f"{where} must be true or false, got {value!r}")


def _cap(value: object, default: int, where: str) -> int:
    if value is None:
        return default
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return value
    raise ValueError(f"{where} must be a whole number of 1 or more, got {value!r}")


def resolve_on_blocked(cartridge: Mapping[str, object], initiative_value: object = None) -> str:
    """`hold` or `split`: the initiative's own value, else `landing_areas.on_blocked`, else `hold`."""
    configured = _one_of(_landing(cartridge).get("on_blocked"), ON_BLOCKED_VALUES, DEFAULT_ON_BLOCKED, "landing_areas.on_blocked")
    return _one_of(initiative_value, ON_BLOCKED_VALUES, configured, "initiative on_blocked")


def resolve_push_initiative(cartridge: Mapping[str, object]) -> str:
    """`at_pr` or `early`: whether a newly cut initiative branch, before any phase merges into it, is pushed at once
    (`early`) or left to its first merge (`at_pr`). Every merge into the branch (a phase, the parent taken forward) is
    pushed before it is recorded whatever this says, so after the first merge the two values behave the same."""
    return _one_of(_landing(cartridge).get("push_initiative"), PUSH_INITIATIVE_VALUES, DEFAULT_PUSH_INITIATIVE,
                   "landing_areas.push_initiative")


def resolve_phase_prs(cartridge: Mapping[str, object]) -> str:
    """`merge` or `stacked`: whether a phase lands by merging into the initiative branch (`merge`) or as a pull request stacked on the phase it needs (`stacked`)."""
    return _one_of(_landing(cartridge).get("phase_prs"), PHASE_PRS_VALUES, DEFAULT_PHASE_PRS, "landing_areas.phase_prs")


def resolve_epic_stack(cartridge: Mapping[str, object], epic_value: object = None) -> bool:
    """Whether an epic's initiatives land as a stack on an epic branch: the epic file's `epic_stack`, else the cartridge's, else off."""
    configured = _flag(_landing(cartridge).get("epic_stack"), False, "landing_areas.epic_stack")
    return _flag(epic_value, configured, "epic epic_stack")


def stack_parent(needs: Sequence[str], members: Mapping[str, Mapping[str, object]], epic_branch: str | None) -> str | None:
    """The branch a stacked initiative forks from and bases its pull request on, with `epic_stack` on.

    `needs` are the initiatives this one needs, in order; `members` maps each initiative of the same epic to
    `{"branch": its initiative branch or None, "landed": bool}`. The first needed member that has a branch and has not
    landed is the parent: that is the stack, and its layers are initiative pull requests, never phases. With none,
    the parent is the epic branch. None when the epic names no branch."""
    for need in needs:
        member = members.get(need) or {}
        if member.get("branch") and not member.get("landed"):
            return str(member["branch"])
    return epic_branch


def stack_unknown(needs: Sequence[str], members: Mapping[str, Mapping[str, object]], unreadable: Mapping[str, str]) -> str | None:
    """Pure. Why `stack_parent` cannot be trusted, or None. `unreadable` maps each initiative whose landing record
    does not read to the reason. A needed initiative met before `stack_parent`'s answer whose record is unreadable may
    be the unlanded layer to fork from, or may have landed: nobody can tell, so the new initiative is held rather than
    cut from the epic branch. A need after the answer does not change it."""
    for need in needs:
        if need in unreadable:
            return f"the landing record of {need}, which it needs, cannot be read ({unreadable[need]}); its base is unknown"
        member = members.get(need) or {}
        if member.get("branch") and not member.get("landed"):
            return None
    return None


def resolve_phase_cap(cartridge: Mapping[str, object]) -> int:
    """How many phase merges run at once: `landing_areas.phase_cap`, default 2."""
    return _cap(_landing(cartridge).get("phase_cap"), DEFAULT_PHASE_CAP, "landing_areas.phase_cap")


def resolve_land_cap(cartridge: Mapping[str, object]) -> int:
    """How many initiative lands run at once per parent branch: `landing_areas.land_cap`, default 1."""
    return _cap(_landing(cartridge).get("land_cap"), DEFAULT_LAND_CAP, "landing_areas.land_cap")


def resolve_land_batch(cartridge: Mapping[str, object]) -> int:
    """How many initiatives the lander may land together on one parent when they change no file in common:
    `landing_areas.land_batch`, default 1, which is one at a time. Each still has its own pull request."""
    return _cap(_landing(cartridge).get("land_batch"), 1, "landing_areas.land_batch")


class LandingSettings(TypedDict):
    land_at: str
    on_blocked: str
    push_initiative: str
    phase_prs: str
    epic_stack: bool
    phase_cap: int
    land_cap: int


def landing_settings(cartridge: Mapping[str, object], initiative: Mapping[str, object] | None = None,
                     epic: Mapping[str, object] | None = None) -> LandingSettings:
    """Every resolved landing setting of one initiative, in one mapping; each value given is validated."""
    own = initiative or {}
    return LandingSettings(
        land_at=resolve_land_at(cartridge, cast("str | None", own.get("land_at"))),
        on_blocked=resolve_on_blocked(cartridge, cast("str | None", own.get("on_blocked"))),
        push_initiative=resolve_push_initiative(cartridge),
        phase_prs=resolve_phase_prs(cartridge),
        epic_stack=resolve_epic_stack(cartridge, cast("bool | None", (epic or {}).get("epic_stack"))),
        phase_cap=resolve_phase_cap(cartridge),
        land_cap=resolve_land_cap(cartridge),
    )


def landing_config_problems(landing: Mapping[str, object]) -> list[str]:
    """Every problem with the landing keys of one `landing_areas` block; empty when it can be used."""
    problems: list[str] = []
    for resolve in (resolve_on_blocked, resolve_push_initiative, resolve_phase_prs, resolve_epic_stack, resolve_phase_cap,
                    resolve_land_cap):
        try:
            resolve({"landing_areas": landing})
        except ValueError as exc:
            problems.append(str(exc))
    problems += base_by_kind_problems(landing.get("base_by_kind"))
    block = landing.get("initiative_pr")
    if block is None:
        return problems
    if not is_mapping(block):
        return [*problems, f"landing_areas.initiative_pr must be a mapping, got {type(block).__name__}"]
    branch = block.get("branch")
    templates: dict[str, object] = dict(branch) if is_mapping(branch) else ({} if branch is None else {"": branch})
    for target, template in templates.items():
        where = f"landing_areas.initiative_pr.branch{'.' + str(target) if target else ''}"
        problems += template_problems(template, where)
    for key in ("title", "reference"):
        if key in block:
            problems += template_problems(block[key], f"landing_areas.initiative_pr.{key}")
    kinds = block.get("kinds")
    if kinds is not None and not (is_mapping(kinds) and all(isinstance(v, str) and branch_slug(v) == v for v in kinds.values())):
        problems.append("landing_areas.initiative_pr.kinds must map a target branch to a lowercase word")
    if "pr_reference" in landing:
        problems += template_problems(landing["pr_reference"], "landing_areas.pr_reference")
    return problems
