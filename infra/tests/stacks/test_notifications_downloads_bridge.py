"""The downloads → owner-notification bridge's wiring (asset-downloads plan).

Same three silent-failure facts as the other bridges — the rule's pattern, the handler
module, and ``events:PutEvents`` — checked against the stack source, as
``test_notifications_entity_views_bridge.py`` does. The detail types are also pinned
against the asset domain's own event dataclasses, so a renamed event cannot leave the
rule matching nothing.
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
    """A list-of-strings keyword from the rule's ``EventPattern(...)``."""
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


_EVENTS = (
    Path(__file__).resolve().parents[3] / "backend" / "src" / "assets" / "domain" / "events.py"
)


def test_the_rule_listens_to_the_assets_source() -> None:
    assert _event_pattern_arg(_add_rule("DownloadsBridgeRule"), "source") == ["media-lake.assets"]


def test_the_rule_matches_every_download_event_the_asset_service_emits() -> None:
    emitted = {
        n.value
        for n in ast.walk(ast.parse(_EVENTS.read_text(encoding="utf-8")))
        if isinstance(n, ast.Constant)
        and isinstance(n.value, str)
        and n.value.startswith("Download")
    }
    # The same bridge carries the storage-tiering events the requester should hear about
    # .
    storage = {
        "ArchiveRetrievalCompleted",
        "StorageTierChanged",
        "StorageTierRequestFailed",
        "StorageTierBulkCompleted",
    }
    assert set(_event_pattern_arg(_add_rule("DownloadsBridgeRule"), "detail_type")) == (
        emitted | storage
    )
    assert emitted == {"DownloadRestoreStarted", "DownloadReady", "DownloadFailed"}


def test_the_handler_exists_and_can_publish() -> None:
    literals = _string_literals(_function_def("_create_downloads_bridge_lambda"))
    assert "downloads_bridge_handler.handler" in literals
    assert "events:PutEvents" in literals
    handler = _STACK.parents[1].parent / "backend/src/notifications/downloads_bridge_handler.py"
    assert handler.exists()
