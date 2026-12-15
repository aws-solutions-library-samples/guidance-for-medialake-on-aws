"""The integration-authorization → tenant-administrator bridge's wiring.

Every fact here fails SILENTLY if it is wrong: an event pattern that never matches, a
handler name that points at nothing, a missing ``PLATFORM_API_BASE_URL`` (the
administrator lookup then fails every record into the dead-letter queue), or a missing
``execute-api:Invoke``. Nothing in the product surfaces "a notice that was never sent".

Asserted against the source rather than a synthesized template, as
``test_notifications_entity_views_bridge.py`` does: ``NotificationsStack`` needs a large
prop set to build, and what matters is literal in the file.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_STACK = Path(__file__).resolve().parents[2] / "stacks" / "notifications_stack.py"
_TREE = ast.parse(_STACK.read_text(encoding="utf-8"))
_FACTORY = "_create_integration_authorization_bridge_lambda"


def _subscription() -> ast.Call:
    for node in ast.walk(_TREE):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_subscribe"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "IntegrationAuthorizationBridgeSubscription"
        ):
            return node
    pytest.fail("no _subscribe('IntegrationAuthorizationBridgeSubscription', ...)")


def _pattern(name: str) -> list[str]:
    for keyword in _subscription().keywords:
        if keyword.arg == "event_pattern":
            for inner in keyword.value.keywords:  # type: ignore[attr-defined]
                if inner.arg == name:
                    return [e.value for e in inner.value.elts]  # type: ignore[attr-defined]
    pytest.fail(f"EventPattern has no {name!r}")


def _function_def(name: str) -> ast.FunctionDef:
    for node in ast.walk(_TREE):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    pytest.fail(f"no {name}() in notifications_stack.py")


def _strings(node: ast.AST) -> set[str]:
    return {
        n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    }


class TestTheRule:
    def test_it_listens_to_the_connectors_source(self):
        assert _pattern("source") == ["media-lake.connectors"]

    def test_it_matches_the_reconnect_notice_and_nothing_else(self):
        assert _pattern("detail_type") == ["IntegrationReconnectRequired"]

    def test_the_rule_targets_the_bridge_lambda(self):
        targets = [kw.value for kw in _subscription().keywords if kw.arg == "function"]
        assert targets, "rule has no target"
        assert "_integration_authorization_bridge_lambda" in ast.dump(targets[0])


class TestTheLambda:
    def test_the_handler_names_the_module_that_exists(self):
        assert "integration_authorization_bridge_handler.handler" in _strings(
            _function_def(_FACTORY)
        )
        module = (
            Path(__file__).resolve().parents[3]
            / "backend"
            / "src"
            / "notifications"
            / "integration_authorization_bridge_handler.py"
        )
        assert module.exists(), module

    def test_it_can_reach_the_administrator_lookup(self):
        """The base URL is what the directory client needs, and the invoke grant is what
        lets the call reach API Gateway; the authorizer narrows it to the service ceiling."""
        factory = _function_def(_FACTORY)
        strings = _strings(factory)
        assert "PLATFORM_API_BASE_URL" in strings
        assert "execute-api:Invoke" in strings
        assert any(s.endswith("GET/permissions/tenant-admins") for s in strings)

    def test_it_reads_no_table_it_does_not_own(self):
        """The owner rule: administrators come from the Permissions service, not from
        the Users, Permissions and Teams tables."""
        strings = _strings(_function_def(_FACTORY))
        assert not {"USERS_TABLE_NAME", "PERMISSIONS_TABLE_NAME", "TEAMS_TABLE_NAME"} & strings
        assert not any("dynamodb:" in s for s in strings)

    def test_it_writes_the_inbox_and_carries_the_bus(self):
        factory = _function_def(_FACTORY)
        assert "events:PutEvents" in _strings(factory)
        assert "NOTIFICATIONS_TABLE_NAME" in _strings(factory)
        splats = [
            ast.unparse(v)
            for d in ast.walk(factory)
            if isinstance(d, ast.Dict)
            for k, v in zip(d.keys, d.values, strict=True)
            if k is None
        ]
        assert "self._bus_env" in splats

    def test_its_asset_excludes_tests(self):
        assert "**/tests/**" in _strings(_function_def(_FACTORY))
