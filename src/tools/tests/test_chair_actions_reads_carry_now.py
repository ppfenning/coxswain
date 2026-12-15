"""No agent_tools module reads `chair_actions` without a `now`: with none there is no window and the whole table loads."""
import ast
from pathlib import Path

_AGENT_TOOLS = Path(__file__).resolve().parent.parent / "agent_tools"
_READER = "read_chair_actions"


def _callee(node: ast.Call) -> str:
    func = node.func
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""


def calls_without_now(source: str) -> list[int]:
    """Line numbers of each `read_chair_actions` call that gives no second positional argument and no `now` keyword."""
    return [
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and _callee(node) == _READER
        and len(node.args) < 2
        and all(kw.arg != "now" for kw in node.keywords)
    ]


def test_a_call_with_one_positional_argument_is_flagged():
    assert calls_without_now("read_chair_actions(runs_dir)\n") == [1]
    assert calls_without_now("x = mod.read_chair_actions(runs_dir)\n") == [1]


def test_a_call_with_now_positional_or_keyword_is_not_flagged():
    assert calls_without_now("read_chair_actions(runs_dir, now)\n") == []
    assert calls_without_now("mod.read_chair_actions(runs_dir, now=end)\n") == []
    assert calls_without_now("read_chair_actions(runs_dir, now, window_days)\n") == []


def test_a_definition_or_a_mention_is_not_a_call():
    assert calls_without_now("def read_chair_actions(runs_dir, now=None):\n    return []\n") == []
    assert calls_without_now("f = read_chair_actions\n") == []


def test_no_agent_tools_module_calls_read_chair_actions_without_now():
    modules = sorted(_AGENT_TOOLS.glob("*.py"))
    assert modules
    offenders = [
        f"{m.name}:{line}" for m in modules for line in calls_without_now(m.read_text(encoding="utf-8"))
    ]
    assert offenders == []
