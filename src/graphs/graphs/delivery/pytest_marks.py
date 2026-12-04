"""Which pytest marks a test module carries: the one reader, shared by `smoke/plan.py` and the decompose lint.

A module's own `pytestmark` (a mark, a call of one, or a list or tuple of them) and each test's decorators both count.
Pure: source text in, names out.
"""

from __future__ import annotations

import ast

__all__ = ["only_marked", "unmarked_tests"]


def _mark_names(node: ast.expr) -> set[str]:
    """The `pytest.mark.<name>` marks `node` carries: one mark, a call of one, or a list or tuple of them."""
    if isinstance(node, ast.List | ast.Tuple):
        return {name for element in node.elts for name in _mark_names(element)}
    target = node.func if isinstance(node, ast.Call) else node
    if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Attribute) and target.value.attr == "mark":
        return {target.attr}
    return set()


def unmarked_tests(source: str, mark: str) -> frozenset[str]:
    """The module-level test functions of `source` that do not carry `mark`, neither from the module's `pytestmark` nor
    from a decorator of their own."""
    tree = ast.parse(source)
    module = {name for statement in tree.body if isinstance(statement, ast.Assign)
              and any(isinstance(target, ast.Name) and target.id == "pytestmark" for target in statement.targets)
              for name in _mark_names(statement.value)}
    if mark in module:
        return frozenset()
    return frozenset(statement.name for statement in tree.body
                     if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef) and statement.name.startswith("test_")
                     and mark not in {name for decorator in statement.decorator_list for name in _mark_names(decorator)})


def only_marked(source: str, mark: str) -> bool:
    """True when `source` has a test and every test carries `mark`. A module that does not parse is not marked."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    has_test = any(isinstance(s, ast.FunctionDef | ast.AsyncFunctionDef) and s.name.startswith("test_") for s in tree.body)
    return has_test and not unmarked_tests(source, mark)
