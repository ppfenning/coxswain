"""lint_tickets — the static checks from docs/design/work-shape.md §3, plus `cross_repo`.

Pure: plain data in, plain data out, no file I/O, no network, no clock.
`reach`, `coupling`, `contract`, `surface_missing` and `wrong_repo` are refusals; `grant`, `size`, `cross_repo` and `references` are advisory
(`Problem.severity`) — the caller in `initiative_decompose.py` routes on that.
`tree` rows may carry an optional `"imports"` list (paths that file imports),
computed once at the edge, so the coupling rule's import disjunct stays pure.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from graphs.delivery.pytest_marks import only_marked
from graphs.delivery.repo_layout import foreign_repo
from graphs.delivery.repo_layout import repo_key as layout_repo_key

__all__ = [
    "IdeaHeal",
    "Problem",
    "forge_marked",
    "heal_idea_reach",
    "how_proven_files",
    "how_proven_problems",
    "idea_reach_problems",
    "idea_reach_refusal",
    "lint_refusal_text",
    "lint_tickets",
    "refusal_reason",
]

_REFUSAL_RULES = frozenset({"reach", "coupling", "contract", "surface_missing", "wrong_repo"})
_ROOTED_PREFIXES = ("~/", "/")
_RISKY_SINGLE = frozenset({"cox", "uv", "gh", "ruff"})
_RISKY_TWO_WORD = frozenset({"git push"})

# docs/design/validator-reach.md §3, verbatim.
_CORPUS_DENYLIST = ("workspace/", "runs/", "*.usage.json", "ledger.jsonl", "~/.local/state")
_CORPUS_CORRECTION = "route this to `cox stats` or the chair; the build seat sees one repository worktree"

# Top-level directories only one Coxswain repository has. `docs/` and `tests/` exist everywhere and are absent on purpose.
# `coxswain` is the monorepo: every component sits under its `src/`, so one ticket there may name any of them. It is
# last so an old component repository's name (`coxswain-graphs`) still keys to that component's roots, which stay
# for tickets that target an unmigrated component checkout.
_OTHER_REPO_ROOTS: Mapping[str, tuple[str, ...]] = {
    "tools": ("agent_tools/",),
    "graphs": ("harness/", "runner/", "graphs/"),
    "cartridges": ("core/", "providers/", "cartridges/", "skills-plugins/"),
    "plugins": ("coxswain_plugins/",),
    "coxswain": ("src/tools/", "src/graphs/", "src/cartridges/", "devtools/", "crew/"),
}
_PATH_PUNCTUATION = "`,.()\"':;"
_CROSS_REPO_CORRECTION = "paste the code the build needs into the ticket: a build reads only its own repository"
_SURFACE_MISSING_FIX = "add (new) after the path if the task creates it, otherwise correct the path"
_NEW_SUFFIX = " (new)"
_WRONG_REPO_FIX = "move the task to an initiative for that repository"
_DEFAULT_MAX_FILES = 12
_FILE_CAP_FIX = "split the task by directory or by layer, or state in the body why it cannot be split"
_CONTRACT_CORRECTION = (
    "add a contract task in the producer repository that commits a JSON fixture of the interface, "
    "and add its id to this task's needs"
)


@dataclass(frozen=True)
class Problem:
    task: str
    rule: str
    detail: str
    fix: str

    @property
    def severity(self) -> str:
        """`"refusal"` for reach/coupling/contract/surface_missing/wrong_repo, `"advisory"` for grant/size/cross_repo."""
        return "refusal" if self.rule in _REFUSAL_RULES else "advisory"


def _tokens(text: str) -> list[str]:
    return re.findall(r"\S+", text)


# Top-level directories a real absolute path starts with (Linux FHS, macOS, Nix). A rooted token whose first
# segment is none of these (`/v1/chat/completions`, `/rest/api/2/search`) names a route, not a file.
_FS_ROOTS = frozenset({
    "bin", "boot", "etc", "home", "lib", "lib64", "media", "mnt", "nix", "opt", "private", "proc", "root", "run",
    "sbin", "snap", "srv", "sys", "tmp", "Users", "usr", "var", "Volumes",
})


def _is_notation(candidate: str) -> bool:
    """A token that is not a path at all: a bare slash between words
    ("cartridges 1.0 / graphs 1.0"), or a shape with an angle-bracket
    placeholder (`runs/<run>/tasks/...`) — the seat is describing a form,
    not naming a file it means to read."""
    stripped = candidate.strip("`,.()")
    if stripped.startswith("/dev/"):
        return True  # a device (`/dev/null`) is where output goes, not an artifact anyone reads
    if stripped.startswith("/") and stripped.split("/")[1] not in _FS_ROOTS:
        return True  # a URL or API route (`/v1/chat/completions`), not a file: its first segment is no filesystem root
    return stripped in ("/", "~/") or "<" in stripped or ">" in stripped or not re.search(r"[\w.]", stripped)


def _looks_rooted(candidate: str) -> bool:
    """True for `~/...`, `/...`, or `workspace/...` — a rooted prefix followed
    by a real name, not a mid-path segment and not notation."""
    if _is_notation(candidate):
        return False
    stripped = candidate.strip("`,.()")
    return stripped.startswith(_ROOTED_PREFIXES) or stripped.startswith("workspace/")


def _reach_candidates(task: Mapping[str, Any]) -> list[str]:
    body_hits = [t.strip("`,.()") for t in _tokens(str(task.get("body") or "")) if _looks_rooted(t)]
    surface_hits = [s for s in task.get("surfaces") or [] if _looks_rooted(s)]
    return list(dict.fromkeys(body_hits + surface_hits))


def _looks_corpus(candidate: str) -> bool:
    """True if `candidate` names a path under a §3 corpus denylist entry."""
    if _is_notation(candidate):
        return False
    stripped = candidate.strip("`,.()")
    if stripped.startswith("tests/"):  # a repository test path (e.g. the help fixtures under tests/fixtures/help/runs/) is code
        return False
    for pattern in _CORPUS_DENYLIST:
        if pattern.startswith("*"):
            if stripped.endswith(pattern[1:]):
                return True
        elif stripped == pattern or stripped.startswith(pattern) or stripped.endswith("/" + pattern):
            return True
    return False


def _corpus_candidates(task: Mapping[str, Any]) -> list[str]:
    body_hits = [t.strip("`,.()") for t in _tokens(str(task.get("body") or "")) if _looks_corpus(t)]
    surface_hits = [s for s in task.get("surfaces") or [] if _looks_corpus(s)]
    return list(dict.fromkeys(body_hits + surface_hits))


def _inside_by_suffix(path: str, known_paths: set[str]) -> bool:
    """An absolute (or `~/`) spelling of a file the tree already lists —
    an absolute checkout path ending in `graphs/delivery/initiative_decompose.py`
    — names the repository's own file, not something outside it."""
    return any(path.endswith("/" + known) for known in known_paths if known)


def _under_allowed(path: str, reach_allow: Sequence[str]) -> bool:
    """True if `path` is an allowed prefix or lies below one. The match is on the
    separator, so `/srv/deploy` does not admit `/srv/deploy-other/x`."""
    roots = [prefix.rstrip("/") for prefix in reach_allow]
    return any(root and (path == root or path.startswith(root + "/")) for root in roots)


def _outside_problems(
    task_id: str,
    candidates: Sequence[str],
    known_paths: set[str],
    repo: str,
    reach_allow: Sequence[str],
    skip: Sequence[str],
) -> list[Problem]:
    return [
        Problem(task_id, "reach", f"names {path}, not inside {repo}", "move the artifact into the repository or drop the reference")
        for path in candidates
        if path not in known_paths
        and path not in skip
        and not _inside_by_suffix(path, known_paths)
        and not _under_allowed(path, reach_allow)
    ]


def _reach_problems(
    tasks: Sequence[Mapping[str, Any]],
    tree: Sequence[Mapping[str, Any]],
    repo: str,
    reach_allow: Sequence[str] = (),
) -> list[Problem]:
    known_paths = {str(row.get("path")) for row in tree}
    problems: list[Problem] = []
    for task in tasks:
        corpus_hits = _corpus_candidates(task)
        problems.extend(
            Problem(str(task["id"]), "reach", f"names {path}, out of the build seat's reach", _CORPUS_CORRECTION)
            for path in corpus_hits
        )
        problems.extend(
            _outside_problems(str(task["id"]), _reach_candidates(task), known_paths, repo, reach_allow, corpus_hits)
        )
    return problems


def idea_reach_problems(
    idea: str,
    tree: Sequence[Mapping[str, Any]],
    repo: str,
    reach_allow: Sequence[str] = (),
) -> list[Problem]:
    """Reach problems for the rooted tokens in idea prose, under the ticket rule's
    rooted, notation, in-tree-suffix and allow tests. The corpus denylist is a ticket rule and is not applied here."""
    known_paths = {str(row.get("path")) for row in tree}
    candidates = list(dict.fromkeys(t.strip("`,.()") for t in _tokens(idea) if _looks_rooted(t)))
    return _outside_problems("idea", candidates, known_paths, repo, reach_allow, ())


def lint_refusal_text(problems: Sequence[Problem]) -> str | None:
    """One line per reach/coupling `Problem`; `None` when there is nothing to refuse."""
    if not problems:
        return None
    return "\n".join(f"{p.task}: {p.rule} — {p.detail} ({p.fix})" for p in problems)


def refusal_reason(problems: Sequence[Problem]) -> str:
    """`lint-refused: <task> <rule>, ...` on the first line, then one detail line per problem."""
    heading = "lint-refused: " + ", ".join(dict.fromkeys(f"{p.task} {p.rule}" for p in problems))
    return heading + "\n" + (lint_refusal_text(problems) or "")


def idea_reach_refusal(
    idea_body: str,
    tree: Sequence[Mapping[str, Any]],
    repo: str,
    reach_allow: Sequence[str] = (),
) -> str | None:
    """The refusal text for an idea that names a path outside the repo; `None` when it names none."""
    problems = idea_reach_problems(idea_body, tree, repo, reach_allow)
    return refusal_reason(problems) if problems else None


@dataclass(frozen=True)
class IdeaHeal:
    text: str
    notes: tuple[str, ...]
    refusal: str | None


_IDEA_PUNCTUATION = "`,.()"


def _phrase(path: str) -> str:
    """`the <last> file` when the last component has a suffix, else `the <last> checkout`. A leading dot is no suffix."""
    last = path.rstrip("/").rpartition("/")[2]
    return f"the {last} file" if "." in last.lstrip(".") else f"the {last} checkout"


def heal_idea_reach(
    idea_body: str,
    tree: Sequence[Mapping[str, Any]],
    repo: str,
    reach_allow: Sequence[str] = (),
) -> IdeaHeal:
    """Rewrite each rooted path `idea_reach_problems` would report as a neutral phrase; whitespace is kept byte for byte.
    `refusal` is set only when no alphanumeric text is left once those paths are removed."""
    known_paths = {str(row.get("path")) for row in tree}
    pieces = re.split(r"(\s+)", idea_body)

    def offends(core: str) -> bool:
        return _looks_rooted(core) and bool(_outside_problems("idea", [core], known_paths, repo, reach_allow, ()))

    cores = [piece.strip(_IDEA_PUNCTUATION) for piece in pieces]
    hits = [core if not piece.isspace() and offends(core) else None for piece, core in zip(pieces, cores)]
    rewritten = [
        piece.replace(core, _phrase(core), 1) if hit is not None else piece
        for piece, core, hit in zip(pieces, cores, hits)
    ]
    paths = tuple(dict.fromkeys(hit for hit in hits if hit is not None))
    notes = tuple(
        f'reach: idea named {path}, rewritten as "{_phrase(path)}" '
        "(the build seat reads one repository, so the path was dropped)"
        for path in paths
    )
    remaining = "".join(piece for piece, hit in zip(pieces, hits) if hit is None)
    refusal = (
        f"lint-refused: idea reach\nidea: reach — nothing left to plan once the paths outside {repo} are rewritten"
        if paths and not any(ch.isalnum() for ch in remaining)
        else None
    )
    return IdeaHeal("".join(rewritten), notes, refusal)


def _owner_of(path: str) -> str | None:
    """The Coxswain repository whose top-level directory `path` starts with, else None."""
    if _is_notation(path):
        return None
    return next((repo for repo, roots in _OTHER_REPO_ROOTS.items() if path.startswith(roots)), None)


def _repo_key(repo: str) -> str | None:
    """The `_OTHER_REPO_ROOTS` key a `--target-repo` value names: `graphs`, `coxswain-graphs`, `~/x/graphs-repo`."""
    segment = repo.rstrip("/").rsplit("/", 1)[-1].lower()
    return next((key for key in _OTHER_REPO_ROOTS if key in segment.replace("_", "-").split("-")), None)


def _own_repos(repo: str, tree: Sequence[Mapping[str, Any]]) -> frozenset[str]:
    """The target named by `repo`, plus every repository whose roots the tree's own paths sit under."""
    from_tree = {_owner_of(str(row.get("path"))) for row in tree}
    return frozenset(key for key in {_repo_key(repo), *from_tree} if key is not None)


def _cross_repo_problems(tasks: Sequence[Mapping[str, Any]], tree: Sequence[Mapping[str, Any]], repo: str) -> list[Problem]:
    """Silent when the target is unknown: "lives in another repository" needs to know which one is this one."""
    known_paths = {str(row.get("path")) for row in tree}
    own = _own_repos(repo, tree)
    if not own:
        return []
    problems: list[Problem] = []
    for task in tasks:
        named = [*_tokens(str(task.get("body") or "")), *(str(s) for s in task.get("surfaces") or [])]
        for path in dict.fromkeys(n.strip(_PATH_PUNCTUATION) for n in named):
            owner = _owner_of(path)
            if owner and owner not in own and path not in known_paths:
                problems.append(Problem(str(task["id"]), "cross_repo", f"names {path}, which lives in {owner}", _CROSS_REPO_CORRECTION))
    return problems


def _is_plain_file_surface(surface: str) -> bool:
    """A path-shaped surface naming an existing file: not notation, not rooted, not `(new)`, not a directory entry."""
    if _is_notation(surface) or surface.startswith(_ROOTED_PREFIXES):
        return False
    if surface.endswith((_NEW_SUFFIX, "/")):
        return False
    return "/" in surface or re.search(r"\.\w+$", surface) is not None


def _surface_missing_problems(tasks: Sequence[Mapping[str, Any]], tree: Sequence[Mapping[str, Any]], repo: str) -> list[Problem]:
    """Silent on an empty tree. A surface another repository owns is `cross_repo`'s or `wrong_repo`'s, so it is skipped here."""
    if not tree:
        return []
    known_paths = {str(row.get("path")) for row in tree}
    own = _own_repos(repo, tree)
    own_key = layout_repo_key(repo)
    problems: list[Problem] = []
    for task in tasks:
        for path in dict.fromkeys(str(s).strip() for s in task.get("surfaces") or []):
            if not _is_plain_file_surface(path) or path in known_paths:
                continue
            owner = _owner_of(path)
            if owner and owner not in own:
                continue
            if own_key is not None and foreign_repo(path, own_key) is not None:
                continue
            problems.append(
                Problem(str(task["id"]), "surface_missing", f"task {task['id']} names {path}, which is not in the repository", _SURFACE_MISSING_FIX)
            )
    return problems


def _wrong_repo_problems(tasks: Sequence[Mapping[str, Any]], repo: str) -> list[Problem]:
    """One problem per task and foreign repository. Silent when `repo` is not a known repository."""
    own_key = layout_repo_key(repo)
    if own_key is None:
        return []
    problems: list[Problem] = []
    for task in tasks:
        by_repo: dict[str, list[str]] = {}
        for path in dict.fromkeys(str(s).strip() for s in task.get("surfaces") or []):
            found = foreign_repo(path, own_key)
            if found is not None:
                by_repo.setdefault(found, []).append(path)
        problems.extend(
            Problem(str(task["id"]), "wrong_repo", f"task {task['id']} names {', '.join(paths)}, which belongs to {found}, not this repository", _WRONG_REPO_FIX)
            for found, paths in by_repo.items()
        )
    return problems


def _is_test_surface(path: str) -> bool:
    return "test" in path.lower()


def _by_phase(tasks: Sequence[Mapping[str, Any]]) -> dict[Any, list[Mapping[str, Any]]]:
    groups: dict[Any, list[Mapping[str, Any]]] = {}
    for task in tasks:
        groups.setdefault(task.get("phase"), []).append(task)
    return groups


def _closure(by_id: Mapping[str, Mapping[str, Any]]) -> dict[str, set[str]]:
    """Every task transitively reachable from each task through `needs`."""
    memo: dict[str, set[str]] = {}

    def reach(node: str, seen: frozenset[str]) -> set[str]:
        if node in memo:
            return memo[node]
        result: set[str] = set()
        for need in by_id.get(node, {}).get("needs") or []:
            if need in seen or need not in by_id:
                continue
            result.add(need)
            result |= reach(need, seen | {need})
        memo[node] = result
        return result

    return {task_id: reach(task_id, frozenset({task_id})) for task_id in by_id}


def _shared_test_surface(a: Mapping[str, Any], b: Mapping[str, Any]) -> str | None:
    shared = sorted(set(a.get("surfaces") or []) & set(b.get("surfaces") or []))
    return next((s for s in shared if _is_test_surface(s)), None)


def _imports_of(path: str, tree_by_path: Mapping[str, Mapping[str, Any]]) -> set[str]:
    return set(tree_by_path.get(path, {}).get("imports") or [])


def _mutual_import(a: Mapping[str, Any], b: Mapping[str, Any], tree_by_path: Mapping[str, Mapping[str, Any]]) -> bool:
    """Either side's named module importing the other's is enough to couple them."""
    a_surfaces, b_surfaces = set(a.get("surfaces") or []), set(b.get("surfaces") or [])
    a_imports = {imp for s in a_surfaces for imp in _imports_of(s, tree_by_path)}
    b_imports = {imp for s in b_surfaces for imp in _imports_of(s, tree_by_path)}
    return bool((a_surfaces & b_imports) or (b_surfaces & a_imports))


def _coupling_problems(tasks: Sequence[Mapping[str, Any]], tree: Sequence[Mapping[str, Any]]) -> list[Problem]:
    by_id = {str(task["id"]): task for task in tasks}
    closure = _closure(by_id)
    tree_by_path = {str(row.get("path")): row for row in tree}
    problems: list[Problem] = []
    for group in _by_phase(tasks).values():
        for i, a in enumerate(group):
            for b in group[i + 1 :]:
                shared_test = _shared_test_surface(a, b)
                if shared_test is None and not _mutual_import(a, b, tree_by_path):
                    continue
                a_id, b_id = str(a["id"]), str(b["id"])
                if b_id in closure[a_id] or a_id in closure[b_id]:
                    continue
                detail = f"shares {shared_test} with {b_id}" if shared_test else f"{a_id} and {b_id} import one another"
                problems.append(Problem(a_id, "coupling", detail, "merge, or order with needs"))
    return problems


_LANGUAGE_TAG = re.compile(r"[A-Za-z][A-Za-z0-9_+-]*")


def _named_commands(body: str) -> list[str]:
    """One entry per backtick span, or per line of a fenced block with its language tag dropped."""
    commands: list[str] = []
    for span in re.findall(r"`([^`]+)`", body):
        lines = [line.strip() for line in span.splitlines() if line.strip()]
        if len(lines) > 1 and _LANGUAGE_TAG.fullmatch(lines[0]):
            lines = lines[1:]
        commands.extend(lines)
    return commands


def _risky_command(command: str) -> str | None:
    parts = command.split()
    if not parts:
        return None
    two_word = " ".join(parts[:2])
    if two_word in _RISKY_TWO_WORD:
        return two_word
    return parts[0] if parts[0] in _RISKY_SINGLE else None


def _grant_problems(tasks: Sequence[Mapping[str, Any]], grants: Sequence[str]) -> list[Problem]:
    allowed = set(grants or [])
    problems: list[Problem] = []
    for task in tasks:
        for command in _named_commands(str(task.get("body") or "")):
            risky = _risky_command(command)
            if risky and risky not in allowed:
                problems.append(
                    Problem(str(task["id"]), "grant", f"names `{risky}`, which is not granted", "name only pytest, git status, git diff")
                )
    return problems


def _size_problems(tasks: Sequence[Mapping[str, Any]]) -> list[Problem]:
    problems: list[Problem] = []
    for task in tasks:
        words = len(str(task.get("body") or "").split())
        if words > 700:
            problems.append(Problem(str(task["id"]), "size", f"body is {words} words", "point at a spec file in the repository"))
    return problems


def _file_cap_problems(tasks: Sequence[Mapping[str, Any]], cap: int) -> list[Problem]:
    """A task naming more surfaces than `cap` is flagged; `(new)` entries count, and the body never clears it."""
    return [
        Problem(str(task["id"]), "size", f"names {n} files, over the cap of {cap}", _FILE_CAP_FIX)
        for task in tasks
        if (n := len(task.get("surfaces") or [])) > cap
    ]


def _contract_flaws(contract: Mapping[str, Any], producer_repos: set[Any]) -> list[str]:
    has_json = any(str(s).removesuffix(_NEW_SUFFIX).endswith(".json") for s in contract.get("surfaces") or [])
    wrong_repo = bool(producer_repos) and contract.get("repo") not in producer_repos
    return [
        *(["has no .json surface"] if not has_json else []),
        *(["is not in the producer repository"] if wrong_repo else []),
    ]


def _interface_problems(name: str, group: Sequence[Mapping[str, Any]]) -> list[Problem]:
    if len({t.get("repo") for t in group if t.get("repo")}) < 2:
        return []
    contracts = [t for t in group if t.get("side") == "contract"]
    producers = [t for t in group if t.get("side") == "producer"]
    consumers = [t for t in group if t.get("side") == "consumer"]
    if not contracts:
        detail = f"interface {name} has no contract task: the consumer has no contract to parse"
        return [Problem(str(t["id"]), "contract", detail, _CONTRACT_CORRECTION) for t in consumers]
    contract_id = str(contracts[0]["id"])
    unlinked = [
        Problem(
            str(t["id"]),
            "contract",
            f"interface {name}: needs does not list contract task {contract_id}",
            f"add {contract_id} to this task's needs",
        )
        for t in [*producers, *consumers]
        if contract_id not in (t.get("needs") or [])
    ]
    producer_repos = {t.get("repo") for t in producers}
    flawed = [(c, _contract_flaws(c, producer_repos)) for c in contracts]
    malformed = [
        Problem(
            str(c["id"]),
            "contract",
            f"interface {name}: contract task " + " and ".join(flaws),
            "give the contract task a `.json` fixture surface in the producer repository",
        )
        for c, flaws in flawed
        if flaws
    ]
    return [*unlinked, *malformed]


def _contract_problems(tasks: Sequence[Mapping[str, Any]]) -> list[Problem]:
    names = dict.fromkeys(i for t in tasks if (i := t.get("interface")))
    return [
        p for name in names for p in _interface_problems(str(name), [t for t in tasks if t.get("interface") == name])
    ]


_HOW_PROVEN = re.compile(r"^\W*How this is proven\b.*$", re.IGNORECASE | re.MULTILINE)
_PY_PATH = re.compile(r"(?P<path>[\w./-]+\.py)\b`?(?P<new> \(new\))?")
_HOW_PROVEN_FIX = (
    "add a line starting How this is proven that names a smoke case under smoke/ the phase smoke selects, "
    "or a unit test file"
)


def forge_marked(source: str) -> bool:
    """True when every test of a smoke module carries the forge mark, so the phase smoke selects none of them."""
    return only_marked(source, "forge")


def _names_a_case(path: str) -> bool:
    return path.startswith("smoke/") or posixpath.basename(path).startswith("test_")


def _how_proven_paths(body: str) -> list[tuple[str, bool]]:
    """The `.py` paths of a body's How this is proven line, each with whether it is marked `(new)`; none without a line."""
    line = _HOW_PROVEN.search(body)
    return [] if line is None else [(m.group("path"), m.group("new") is not None) for m in _PY_PATH.finditer(line.group(0))]


def how_proven_files(tasks: Sequence[Mapping[str, Any]]) -> frozenset[str]:
    """The existing test files the How this is proven lines of `tasks` name: the ones a caller reads into `sources`."""
    return frozenset(
        path
        for task in tasks
        for path, new in _how_proven_paths(str(task.get("body") or ""))
        if not new and _names_a_case(path)
    )


def _how_proven_detail(body: str, sources: Mapping[str, str]) -> str | None:
    if _HOW_PROVEN.search(body) is None:
        return "the body has no line starting How this is proven"
    paths = _how_proven_paths(body)
    named = [(path, new) for path, new in paths if _names_a_case(path)]
    if not named:
        return "How this is proven names no smoke case or test file"
    missing = [path for path, new in named if not new and path not in sources]
    forge = [path for path, new in named if path.startswith("smoke/") and path in sources and forge_marked(sources[path])]
    return (
        f"How this is proven names {missing[0]}, which does not exist" if missing
        else f"How this is proven names {forge[0]}, which the phase smoke does not select (forge mark)" if forge
        else None
    )


def how_proven_problems(tasks: Sequence[Mapping[str, Any]], sources: Mapping[str, str]) -> list[Problem]:
    """A task whose body lacks a How this is proven line, or whose line names a test file that is absent from `sources`
    (path to source of each existing test file) or a smoke case with only forge-marked tests."""
    details = [(task, _how_proven_detail(str(task.get("body") or ""), sources)) for task in tasks]
    return [Problem(str(task["id"]), "how_proven", detail, _HOW_PROVEN_FIX) for task, detail in details if detail]


def lint_tickets(
    tasks: Sequence[Mapping[str, Any]],
    tree: Sequence[Mapping[str, Any]],
    grants: Sequence[str],
    repo: str,
    *,
    reach_allow: Sequence[str] = (),
    texts: Mapping[str, str] | None = None,
    max_files_per_task: int = _DEFAULT_MAX_FILES,
    sources: Mapping[str, str] | None = None,
) -> list[Problem]:
    # ticket_references imports Problem from this module, so it is imported here to avoid a cycle.
    from graphs.delivery.ticket_references import references_problems

    fixed_tasks = list(tasks)
    return [
        *(how_proven_problems(fixed_tasks, sources) if sources is not None else []),
        *_reach_problems(fixed_tasks, tree, repo, reach_allow),
        *_coupling_problems(fixed_tasks, tree),
        *_grant_problems(fixed_tasks, grants),
        *_size_problems(fixed_tasks),
        *_file_cap_problems(fixed_tasks, max_files_per_task),
        *references_problems(fixed_tasks, tree, texts or {}),
        *_cross_repo_problems(fixed_tasks, tree, repo),
        *_surface_missing_problems(fixed_tasks, tree, repo),
        *_wrong_repo_problems(fixed_tasks, repo),
        *_contract_problems(fixed_tasks),
    ]
