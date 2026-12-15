"""The collection grant bridge's wiring.

An event pattern that never matches, a handler name pointing at nothing, or a rule that
also matches revocations each produce a bridge that is silently wrong. Asserted against
the stack source AST (the rule source/detail-type and handler module are literals).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_STACK = Path(__file__).resolve().parents[2] / "stacks" / "notifications_stack.py"
_TREE = ast.parse(_STACK.read_text(encoding="utf-8"))
_CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"


def _subscription() -> ast.Call:
    for node in ast.walk(_TREE):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_subscribe"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "CollectionGrantsBridgeSubscription"
        ):
            return node
    pytest.fail("no _subscribe('CollectionGrantsBridgeSubscription') in notifications_stack.py")


def _pattern(name: str) -> list[str]:
    for keyword in _subscription().keywords:
        if keyword.arg == "event_pattern":
            for inner in keyword.value.keywords:  # type: ignore[attr-defined]
                if inner.arg == name:
                    return [e.value for e in inner.value.elts]  # type: ignore[attr-defined]
    pytest.fail(f"EventPattern has no {name!r}")


def _function_literals(name: str) -> set[str]:
    for node in ast.walk(_TREE):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return {
                n.value
                for n in ast.walk(node)
                if isinstance(n, ast.Constant) and isinstance(n.value, str)
            }
    pytest.fail(f"no {name}() in notifications_stack.py")


def test_the_rule_matches_the_collections_source_and_only_the_grant() -> None:
    assert _pattern("source") == ["media-lake.collections"]
    # Revocation is deliberately not notified.
    assert _pattern("detail_type") == ["CollectionGranted"]


def test_the_handler_exists_and_can_expand_teams() -> None:
    literals = _function_literals("_create_collection_grants_bridge_lambda")
    assert "collection_grants_bridge_handler.handler" in literals
    assert "execute-api:Invoke" in literals
    handler = _STACK.parents[2] / "backend/src/notifications/collection_grants_bridge_handler.py"
    assert handler.exists()


def test_the_subscription_is_registered_in_the_consumer_contract() -> None:
    import json

    registry = json.loads((_CONTRACTS / "consumers.json").read_text(encoding="utf-8"))
    entry = next(c for c in registry["consumers"] if c["id"] == "notifications-collection-grants")
    assert entry["consumes"]["events"] == ["collection-granted"]
    assert (_STACK.parents[2] / entry["path"]).is_file()


@pytest.mark.parametrize(
    "factory",
    ["_create_collection_grants_bridge_lambda", "_create_comment_mention_bridge_lambda"],
)
def test_an_in_process_delivering_bridge_names_the_notifications_table(factory: str) -> None:
    # These bridges call delivery.deliver, which reads preferences from and writes to the
    # notifications table. Without NOTIFICATIONS_TABLE_NAME every record failed on a
    # zero-length TableName and no grantee was ever notified (Collections deploy validation).
    assert "NOTIFICATIONS_TABLE_NAME" in _function_literals(factory)
