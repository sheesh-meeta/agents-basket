import ast
from pathlib import Path

import pytest

import agents_basket
from agents_basket.core import Budget

PACKAGE = Path(agents_basket.__file__).parent


def test_only_one_module_knows_the_agent_framework():
    users = set()
    for file in PACKAGE.rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text())):
            names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else []
            if isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            if any(name.split(".")[0] == "claude_agent_sdk" for name in names):
                users.add(file.relative_to(PACKAGE).as_posix())
    assert users == {"core/claude_runtime.py"}


def test_a_child_spends_from_its_parent():
    parent = Budget(5)
    child = parent.child(2)
    child.charge(1.5)
    assert child.remaining_usd == 0.5
    assert parent.remaining_usd == 3.5


def test_a_child_never_gets_more_than_its_parent_has_left():
    parent = Budget(5)
    child = parent.child(4)
    parent.charge(4)
    assert child.remaining_usd == 1
    assert parent.child(10).limit_usd == 1


def test_a_spent_budget_cannot_be_divided():
    parent = Budget(1)
    parent.charge(1)
    with pytest.raises(ValueError):
        parent.child(1)
