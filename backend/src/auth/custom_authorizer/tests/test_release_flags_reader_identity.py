"""``release-flags-reader`` reads the release flags and does nothing else.

Every platform function that deploys after the API runs as a role bound to this one
identity, so a function can read the flag list whatever service it belongs to. Being bound
that widely is only safe because the identity is worth exactly one route: its ceiling is
empty, so every route that asks for a capability refuses it, and the edge refuses it on
every other permission-less route too (``/me``, notifications, onboarding and the rest are
open to any caller who is signed in, and this caller is not a person).

These drive the real ``handler.handler`` with the real IAM strategy, as
``test_release_flag_route_open`` does.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

import handler as handler_mod
import route_permissions
from route_permissions import (
    RELEASE_FLAGS_READ_ROUTE,
    RELEASE_FLAGS_READER_SERVICE,
    ROUTE_PERMISSIONS,
    release_flags_reader_may_call,
)
from strategies.iam_strategy import IAMStrategy

from .signed_identity import CONTEXT, IDENTITY_HEADERS, identified
from .test_handler_api_key_resource_scope import _effect, _FakeLambdaContext

_BASE = "arn:aws:execute-api:us-east-1:123456789012:api123/v1"
_ROLE = "ml2-dev-TenantsServiceStack-TenantsApiFnServiceRole-ABC"
OFREP = "POST/config/ofrep/v1/evaluate/flags"
_SIGV4 = "AWS4-HMAC-SHA256 Credential=AKIA.../..., SignedHeaders=host, Signature=x"
#: The reader's ceiling is empty; ``agents-api`` is here as an ordinary service to compare.
_CEILINGS: dict[str, list[str]] = {
    RELEASE_FLAGS_READER_SERVICE: [],
    "agents-api": ["models:read"],
}


def _strategy() -> IAMStrategy:
    with patch.dict("os.environ", {"AUTH_TABLE_NAME": "auth-table"}, clear=False):
        with patch("strategies.iam_strategy.boto3.resource"):
            strategy = IAMStrategy()
    identified(strategy, _ROLE, tuple(_CEILINGS))
    strategy._validate_rate_limit = lambda *_a, **_k: None

    def identity(service_id):
        return MagicMock(
            service_id=service_id,
            allowed_actions=_CEILINGS.get(service_id, []),
            rate_limit={"requestsPerMinute": 1000},
            require_signed_identity=False,
            requires_on_behalf_of=False,
        )

    strategy._get_service_identity = identity
    return strategy


def _invoke(service: str, method_path: str) -> dict:
    event = {
        "type": "REQUEST",
        "methodArn": f"{_BASE}/{method_path}",
        "headers": {
            "Authorization": _SIGV4,
            "X-Source-Service": service,
            "X-Tenant-ID": "t1",
            **IDENTITY_HEADERS,
        },
        "requestContext": {**CONTEXT, "identity": {"sourceIp": "10.0.0.1"}},
    }
    with (
        patch.object(handler_mod, "STRATEGIES", [_strategy()]),
        patch.object(handler_mod, "_log_audit_event", lambda **_kwargs: None),
        patch("grants_resolver.resolve_grants_context_field", lambda **_kwargs: "[]"),
    ):
        return handler_mod.handler(event, _FakeLambdaContext())


def test_the_reader_may_read_the_flags():
    assert _effect(_invoke(RELEASE_FLAGS_READER_SERVICE, OFREP)) == "Allow"


def _open_routes() -> list[str]:
    """Every permission-less route but the flag read, as ``METHOD/path`` with ids filled in."""
    return sorted(
        f"{method}/{path.replace('*', 'x1')}"
        for (method, path), permission in ROUTE_PERMISSIONS.items()
        if permission is None and (method, path) != RELEASE_FLAGS_READ_ROUTE
    )


def test_the_scan_finds_the_open_routes():
    """Guards the guard: an empty list would pass the refusal test below."""
    routes = _open_routes()
    assert len(routes) >= 20
    assert "GET/me" in routes
    assert "PATCH/config/release-flags" in routes


@pytest.mark.parametrize("method_path", _open_routes())
def test_the_reader_is_refused_on_every_other_open_route(method_path):
    assert _effect(_invoke(RELEASE_FLAGS_READER_SERVICE, method_path)) == "Deny"


def test_the_reader_is_refused_on_a_route_that_asks_for_a_capability():
    assert _effect(_invoke(RELEASE_FLAGS_READER_SERVICE, "GET/models")) == "Deny"


def test_another_service_keeps_the_open_routes():
    """The rule names one identity. Every other service is decided as before."""
    assert _effect(_invoke("agents-api", "GET/tenants/member-settings")) == "Allow"
    assert _effect(_invoke("agents-api", OFREP)) == "Allow"


@pytest.mark.parametrize(
    ("method", "path", "allowed"),
    [
        ("POST", "config/ofrep/v1/evaluate/flags", True),
        ("post", "/config/ofrep/v1/evaluate/flags/", True),
        ("GET", "config/ofrep/v1/evaluate/flags", False),
        ("POST", "config/ofrep/v1/evaluate/flags/extra", False),
        ("GET", "me", False),
        ("PATCH", "config/release-flags", False),
        ("POST", "", False),
    ],
)
def test_the_rule_names_one_method_and_one_path(method, path, allowed):
    assert release_flags_reader_may_call(method, path) is allowed


def test_the_one_route_is_a_real_open_route():
    """The reader's route must stay in the table and stay permission-less, or the reader
    is refused everywhere and every service silently reads catalog defaults."""
    assert ROUTE_PERMISSIONS[RELEASE_FLAGS_READ_ROUTE] is None
    assert route_permissions.get_required_permission(*RELEASE_FLAGS_READ_ROUTE) is None
