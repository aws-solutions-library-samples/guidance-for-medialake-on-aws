"""The comment → mention-notification bridge's wiring.

Same three silent-failure facts as the entity-view bridge test: an event pattern
that never matches, a handler name pointing at nothing, and a missing
``events:PutEvents`` all produce a bridge that notifies nobody with no product
symptom. Asserted against the source AST (the stack needs a large prop set to
synthesize; the rule source/detail-type and handler module are literals).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_STACK = Path(__file__).resolve().parents[2] / "stacks" / "notifications_stack.py"
_TREE = ast.parse(_STACK.read_text(encoding="utf-8"))


def _add_rule(rule_id: str) -> ast.Call:
    """The ``self._subscribe("<id>Subscription", ...)`` call node.

    Every consumer is a ``BufferedSubscription`` (rule -> ManagedQueue -> Lambda,
    Durable Event Handoff); the construct id keeps the old rule's stem, so callers
    may still name it ``"<X>Rule"``.
    """
    construct_id = rule_id.removesuffix("Rule") + "Subscription"
    for node in ast.walk(_TREE):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_subscribe"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == construct_id
        ):
            return node
    pytest.fail(f"no _subscribe({construct_id!r}) in notifications_stack.py")


def _event_pattern_arg(rule: ast.Call, name: str) -> list[str]:
    for keyword in rule.keywords:
        if keyword.arg != "event_pattern":
            continue
        pattern = keyword.value
        assert isinstance(pattern, ast.Call)
        for inner in pattern.keywords:
            if inner.arg == name:
                return [
                    element.value
                    for element in inner.value.elts  # type: ignore[union-attr]
                    if isinstance(element, ast.Constant)
                ]
    pytest.fail(f"EventPattern has no {name!r}")


def _function_def(name: str) -> ast.FunctionDef:
    for node in ast.walk(_TREE):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    pytest.fail(f"no {name}() in notifications_stack.py")


def _string_literals(node: ast.AST) -> set[str]:
    return {
        n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    }


class TestTheRule:
    def test_it_listens_to_the_comments_source(self):
        assert _event_pattern_arg(_add_rule("CommentMentionBridgeRule"), "source") == [
            "media-lake.comments"
        ]

    def test_it_matches_comment_created_only(self):
        assert set(_event_pattern_arg(_add_rule("CommentMentionBridgeRule"), "detail_type")) == {
            "CommentCreated"
        }

    def test_the_rule_targets_the_bridge_lambda(self):
        rule = _add_rule("CommentMentionBridgeRule")
        targets = [kw.value for kw in rule.keywords if kw.arg == "function"]
        assert targets, "rule has no target"
        assert "_comment_mention_bridge_lambda" in ast.dump(targets[0])


class TestTheLambda:
    def test_the_handler_names_the_module_that_exists(self):
        factory = _function_def("_create_comment_mention_bridge_lambda")
        assert "comment_mention_bridge_handler.handler" in _string_literals(factory)
        module = (
            Path(__file__).resolve().parents[3]
            / "backend"
            / "src"
            / "notifications"
            / "comment_mention_bridge_handler.py"
        )
        assert module.exists(), module

    def test_it_can_publish_back_to_the_bus(self):
        factory = _function_def("_create_comment_mention_bridge_lambda")
        assert "events:PutEvents" in _string_literals(factory)
