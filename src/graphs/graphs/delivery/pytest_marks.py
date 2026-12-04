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


def _assigned(body: list[ast.stmt]) -> frozenset[str]:
    """The marks a `pytestmark = ...` assignment of `body` sets."""
    return frozenset(
        name
        for statement in body
        if isinstance(statement, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "pytestmark" for target in statement.targets)
        for name in _mark_names(statement.value)
    )


def _decorated(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> frozenset[str]:
    return frozenset(name for decorator in node.decorator_list for name in _mark_names(decorator))


def _tests(body: list[ast.stmt], inherited: frozenset[str]) -> dict[str, frozenset[str]]:
    """Each test of `body` with the marks it carries: `test_` functions, and the `test_` methods of `Test` classes as
    `Class.test_name`, which inherit the marks of the class's decorators and of its own `pytestmark`."""
    found: dict[str, frozenset[str]] = {}
    for statement in body:
        if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef) and statement.name.startswith("test_"):
            found[statement.name] = inherited | _decorated(statement)
        elif isinstance(statement, ast.ClassDef) and statement.name.startswith("Test"):
            marks = inherited | _decorated(statement) | _assigned(statement.body)
            found |= {f"{statement.name}.{name}": own for name, own in _tests(statement.body, marks).items()}
    return found


def _module_tests(source: str) -> dict[str, frozenset[str]]:
    tree = ast.parse(source)
    return _tests(tree.body, _assigned(tree.body))


def unmarked_tests(source: str, mark: str) -> frozenset[str]:
    """The tests of `source`, module-level functions and the methods of `Test` classes (named `Class.test_name`), that
    do not carry `mark`: not from the module's `pytestmark`, the class's decorator or `pytestmark`, nor a decorator of
    their own."""
    return frozenset(name for name, marks in _module_tests(source).items() if mark not in marks)


def only_marked(source: str, mark: str) -> bool:
    """True when `source` has a test and every test carries `mark`. A module that does not parse is not marked."""
    try:
        tests = _module_tests(source)
    except SyntaxError:
        return False
    return bool(tests) and all(mark in marks for marks in tests.values())
