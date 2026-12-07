"""The entity-view → superseded-author bridge's wiring.

Three facts, and every one of them fails SILENTLY if it is wrong: an event pattern
that never matches, a handler name that points at nothing, and a missing
``events:PutEvents`` all produce a bridge that runs (or does not) and notifies
nobody. Nothing in the product surfaces "a notification that was never sent".

Asserted against the source rather than a synthesized template, following
``test_notifications_test_scheduler.py``'s precedent in this same stack:
``NotificationsStack`` needs a large prop set (bus, tables, WS API, layers,
observability) to build, and what matters here — the rule's source and detail
types, and the handler module — are literals in the file.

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


class TestTheRule:
    def test_it_listens_to_the_entities_source(self):
        assert _event_pattern_arg(_add_rule("EntityViewsBridgeRule"), "source") == [
            "media-lake.entities"
        ]

    def test_it_matches_both_superseding_verbs_and_only_those(self):
        """Publish and rollback both replace whatever was ACTIVE and both ride
        ``superseded_author``. Archive does not supersede anybody — it removes the
        tenant view and readers fall back to the platform default, which is
        not news addressed to one author."""
        assert set(_event_pattern_arg(_add_rule("EntityViewsBridgeRule"), "detail_type")) == {
            "EntityViewPublished",
            "EntityViewRolledBack",
        }

    def test_the_rule_targets_the_bridge_lambda(self):
        rule = _add_rule("EntityViewsBridgeRule")
        targets = [kw.value for kw in rule.keywords if kw.arg == "function"]
        assert targets, "rule has no target"
        assert "_entity_views_bridge_lambda" in ast.dump(targets[0])


class TestTheLambda:
    def test_the_handler_names_the_module_that_exists(self):
        """A typo here is a cold-start import error per event, invisible in product."""
        factory = _function_def("_create_entity_views_bridge_lambda")
        assert "entity_views_bridge_handler.handler" in _string_literals(factory)
        module = (
            Path(__file__).resolve().parents[3]
            / "backend"
            / "src"
            / "notifications"
            / "entity_views_bridge_handler.py"
        )
        assert module.exists(), module

    def test_it_can_publish_back_to_the_bus(self):
        """The bridge's whole output is a ``NotificationRequested`` put. Without the
        grant it processes every event and publishes nothing — and the handler
        deliberately swallows publish failures, so the log is the only symptom."""
        factory = _function_def("_create_entity_views_bridge_lambda")
        assert "events:PutEvents" in _string_literals(factory)

    def test_it_carries_the_bus_name_it_publishes_to(self):
        """The bridges' env comes from ``event_bus_env`` (``self._bus_env``): the classic
        bus name plus, where EventsV2 exists, ``EVENT_BUS_ARN``. A literal name alone
        would keep the bridge on the classic transport."""
        factory = _function_def("_create_entity_views_bridge_lambda")
        splats = [
            ast.unparse(v)
            for d in ast.walk(factory)
            if isinstance(d, ast.Dict)
            for k, v in zip(d.keys, d.values, strict=True)
            if k is None
        ]
        assert "self._bus_env" in splats
        assert "event_bus_env" in ast.unparse(_TREE)

    def test_its_asset_excludes_tests(self):
        """Same asset as the other bridges: the notifications directory. Its own
        tests must not ship in the deployment package."""
        factory = _function_def("_create_entity_views_bridge_lambda")
        assert "**/tests/**" in _string_literals(factory)
