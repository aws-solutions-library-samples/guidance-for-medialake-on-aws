"""PIPE_028: a Transform expression that does not parse is refused at save."""

from __future__ import annotations

import pytest
from domain.models import NodeCategory
from domain.transform_expressions import expression_problem
from domain.validation import validate_graph

from tests.pipelines.infra.test_sfn_routing_characterization import _edge, _node


def _transform(expression):
    return _node("t", "transform", NodeCategory.FLOW, {"expression": expression})


@pytest.mark.parametrize("expression", ["$.a", "{'n': $count(items)}", "$inputs.tmdb.title & '!'"])
def test_valid_expressions_pass(expression: str) -> None:
    assert expression_problem(expression) is None


@pytest.mark.parametrize("expression", ["$.a +", "{'n': ", "items[", ")"])
def test_broken_expressions_are_named(expression: str) -> None:
    assert (expression_problem(expression) or "").startswith(
        "has an expression that does not parse"
    )


def test_references_are_left_to_the_middleware() -> None:
    assert expression_problem("{{nodes.a.output.expr}}") is None


def test_missing_expression() -> None:
    assert expression_problem("  ") == "has no expression"


def test_validate_graph_reports_pipe_028() -> None:
    errors = validate_graph([_node("a"), _transform("$.a +")], [_edge("a", "t")]).errors
    assert [e.code for e in errors if e.code == "PIPE_028"] == ["PIPE_028"]
    assert not [
        e
        for e in validate_graph([_node("a"), _transform("$.a")], [_edge("a", "t")]).errors
        if e.code == "PIPE_028"
    ]


def test_the_layer_pins_the_nodes_version() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[4]
    node = (root / "extensions/nodes/transform/1.0.0/src/requirements.txt").read_text()
    layer = (root / "layers/domain-pipelines/pyproject.toml").read_text()
    pin = next(line.strip() for line in node.splitlines() if line.startswith("jsonata-python"))
    assert f'"{pin}"' in layer


@pytest.mark.parametrize(
    "expr", ["$now()", '{"t": $millis()}', "$random() > 0.5", '$eval("1+1")', "$now ( )"]
)
def test_a_blocked_function_is_refused_at_save(expr) -> None:
    """Seen live: these saved fine and only failed when the step ran."""
    problem = expression_problem(expr)
    assert problem and "Transform refuses" in problem


def test_the_blocked_list_matches_the_node() -> None:
    import ast
    from pathlib import Path

    from domain.transform_expressions import BLOCKED_FUNCTIONS

    src = (
        Path(__file__).resolve().parents[3].parent
        / "extensions/nodes/transform/1.0.0/src/handler.py"
    )
    tree = ast.parse(src.read_text())
    node_list = next(
        ast.literal_eval(n.value)
        for n in ast.walk(tree)
        if isinstance(n, ast.AnnAssign) and getattr(n.target, "id", "") == "BLOCKED_FUNCTIONS"
    )
    assert tuple(node_list) == BLOCKED_FUNCTIONS


def test_a_name_that_only_starts_like_one_is_fine() -> None:
    assert expression_problem("$nowish") is None
