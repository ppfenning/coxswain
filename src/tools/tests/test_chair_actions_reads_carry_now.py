"""No agent_tools module reads `chair_actions` without a `now`: with none there is no window and the whole table loads."""
import ast
from pathlib import Path

_AGENT_TOOLS = Path(__file__).resolve().parent.parent / "agent_tools"
_READER = "read_chair_actions"


def _callee(node: ast.Call) -> str:
    func = node.func
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""


def _named(node: ast.AST) -> bool:
    return (isinstance(node, ast.Name) and node.id == _READER) or (isinstance(node, ast.Attribute) and node.attr == _READER)


def calls_without_now(source: str) -> list[int]:
    """Line numbers of each `read_chair_actions` call that gives no second positional argument and no `now` keyword,
    and of each use of it as a value (a default, an argument, a binding): whoever calls that value later is not seen
    here, so it may omit `now`. A call's own callee, a `def` and an import are not values."""
    tree = ast.parse(source)
    callees = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    bare = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and _callee(node) == _READER
        and len(node.args) < 2
        and all(kw.arg != "now" for kw in node.keywords)
    ]
    values = [node.lineno for node in ast.walk(tree) if _named(node) and id(node) not in callees]
    return sorted(bare + values)


def test_the_scanner_flags_a_call_without_now_or_a_value_use_and_passes_the_rest():
    flagged = [
        "read_chair_actions(runs_dir)\n",
        "x = mod.read_chair_actions(runs_dir)\n",
        "f = read_chair_actions\n",
        "def g(reader=read_chair_actions):\n    return reader(d)\n",
        "h(mod.read_chair_actions)\n",
    ]
    passed = [
        "read_chair_actions(runs_dir, now)\n",
        "mod.read_chair_actions(runs_dir, now=end)\n",
        "def read_chair_actions(runs_dir, now=None):\n    return []\n",
        "from agent_tools.chair_read_stale import read_chair_actions\n",
    ]
    assert [calls_without_now(s) for s in flagged] == [[1]] * len(flagged)
    assert [calls_without_now(s) for s in passed] == [[]] * len(passed)


def test_no_agent_tools_module_calls_read_chair_actions_without_now():
    modules = sorted(_AGENT_TOOLS.glob("*.py"))
    assert modules
    offenders = [
        f"{m.name}:{line}" for m in modules for line in calls_without_now(m.read_text(encoding="utf-8"))
    ]
    assert offenders == []
