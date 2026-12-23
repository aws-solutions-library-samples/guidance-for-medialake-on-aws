"""``POST /config/ofrep/v1/evaluate/flags`` is open to every authenticated caller.

The answer is the same for every caller and holds no tenant data, so the route table maps it
to ``None`` (no capability). These tests drive the real ``handler.handler`` with the two kinds
of caller that read it: an ordinary signed-in user holding no permission at all, and a platform
service by SigV4 whose ceiling holds no capability for this route. Both must be allowed. The
admin write (``PATCH /config/release-flags``) is also permission-less at the edge, because its
real gate is in the Config handler, so it is allowed here too: the edge is not the gate.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

_AUTHZ = Path(__file__).resolve().parents[1]
if str(_AUTHZ) not in sys.path:
    sys.path.insert(0, str(_AUTHZ))

import handler as handler_mod  # noqa: E402
from models import AuthStrategy, Principal, PrincipalType  # noqa: E402

from .test_handler_api_key_resource_scope import _effect, _FakeLambdaContext  # noqa: E402
from .test_handler_run_contract import _invoke as _invoke_service  # noqa: E402

_BASE = "arn:aws:execute-api:us-east-1:123456789012:api123/v1"
OFREP = "POST/config/ofrep/v1/evaluate/flags"


class _FakeJwtStrategy:
    """Stands in for the JWT strategy so authentication is not under test here."""

    strategy_type = AuthStrategy.JWT

    def can_handle(self, headers):
        return True

    async def authenticate(self, headers, **kwargs):
        return Principal(
            principal_type=PrincipalType.USER,
            principal_id="user-1",
            tenant_id="tenant-1",
            groups=[],
            permissions=[],
            auth_strategy=AuthStrategy.JWT,
            metadata={},
        )


def _invoke_user(method_path: str) -> dict:
    event = {
        "type": "REQUEST",
        "methodArn": f"{_BASE}/{method_path}",
        "headers": {"Authorization": "Bearer token"},
        "requestContext": {"identity": {"sourceIp": "203.0.113.7"}},
    }
    with (
        patch.object(handler_mod, "STRATEGIES", [_FakeJwtStrategy()]),
        patch.object(handler_mod, "_log_audit_event", lambda **_kwargs: None),
        patch("grants_resolver.resolve_grants_context_field", lambda **_kwargs: "[]"),
    ):
        return handler_mod.handler(event, _FakeLambdaContext())


def test_an_ordinary_user_with_no_permission_may_evaluate_the_flags():
    assert _effect(_invoke_user(OFREP)) == "Allow"


def test_a_service_principal_with_no_capability_for_the_route_may_evaluate_the_flags():
    # "agents-api" holds a ceiling that names no config capability at all.
    assert _effect(_invoke_service("agents-api", OFREP, tenant="t1")) == "Allow"


@pytest.mark.parametrize("method_path", ["GET/config/release-flags", "PATCH/config/release-flags"])
def test_the_admin_routes_are_open_at_the_edge_and_gated_in_the_handler(method_path):
    # The edge maps them to None. The platform.config:update check lives in the Config
    # handler (backend/tests/config/api/test_release_flags_routes.py pins refusal).
    assert _effect(_invoke_user(method_path)) == "Allow"
