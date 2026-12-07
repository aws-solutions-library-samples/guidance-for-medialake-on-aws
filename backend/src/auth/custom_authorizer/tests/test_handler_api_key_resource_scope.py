"""API-key ``allowedResources`` is enforced in the request path, not just in a helper.

The scope list was previously copied into principal metadata and never read, so a
key advertised as narrowly scoped could reach every resource its action list
opened. These tests drive the real ``handler.handler`` so the wiring itself is
pinned: the method-ARN path is parsed, matched against the key's globs, and a
non-match becomes a Deny policy before route authorization succeeds.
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

TENANT = "tenant-1"
KEY_ID = "key-123"

# GET /assets/<id> requires assets:read, so the key's action list is satisfied and
# the only thing that can deny is the resource scope.
ALLOWED_ARN = "arn:aws:execute-api:us-east-1:123456789012:api123/prod/GET/assets/a-1"
OTHER_ARN = "arn:aws:execute-api:us-east-1:123456789012:api123/prod/GET/teams/t-1"


def _principal(allowed_resources: list[str]) -> Principal:
    return Principal(
        principal_type=PrincipalType.API_KEY,
        principal_id=KEY_ID,
        tenant_id=TENANT,
        groups=[],
        permissions=["assets:read", "teams:read"],
        auth_strategy=AuthStrategy.API_KEY,
        metadata={"allowed_resources": allowed_resources},
    )


class _FakeApiKeyStrategy:
    """Stands in for APIKeyStrategy so authentication is not under test here."""

    strategy_type = AuthStrategy.API_KEY

    def __init__(self, principal: Principal):
        self._principal = principal

    def can_handle(self, headers):
        return True

    async def authenticate(self, headers, **kwargs):
        return self._principal


class _FakeLambdaContext:
    """Minimal but complete enough for the Powertools logging decorator."""

    function_name = "custom-authorizer"
    function_version = "$LATEST"
    memory_limit_in_mb = 512
    invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:custom-authorizer:live"
    aws_request_id = "req-1"
    log_group_name = "/aws/lambda/custom-authorizer"
    log_stream_name = "stream-1"

    def get_remaining_time_in_millis(self) -> int:
        return 5_000


def _invoke(allowed_resources: list[str], method_arn: str) -> dict:
    event = {
        "type": "REQUEST",
        "methodArn": method_arn,
        "headers": {"Authorization": "ApiKey ml_live_abc123"},
        "requestContext": {"identity": {"sourceIp": "203.0.113.7"}},
    }

    with (
        patch.object(
            handler_mod, "STRATEGIES", [_FakeApiKeyStrategy(_principal(allowed_resources))]
        ),
        patch.object(handler_mod, "_log_audit_event", lambda **_kwargs: None),
        patch(
            "grants_resolver.resolve_grants_context_field",
            lambda **_kwargs: "[]",
        ),
    ):
        return handler_mod.handler(event, _FakeLambdaContext())


def _effect(response: dict) -> str:
    statements = response["policyDocument"]["Statement"]
    assert len(statements) == 1, statements
    return statements[0]["Effect"]


@pytest.mark.parametrize("scopes", [["assets/*"], ["assets/a-1"], []])
def test_in_scope_request_is_allowed(scopes):
    assert _effect(_invoke(scopes, ALLOWED_ARN)) == "Allow"


def test_out_of_scope_request_is_denied_despite_a_satisfied_capability():
    """The key holds teams:read, so only the resource scope can deny this."""
    assert _effect(_invoke(["assets/*"], OTHER_ARN)) == "Deny"


def test_a_narrower_scope_denies_a_sibling_resource():
    assert _effect(_invoke(["assets/a-1"], ALLOWED_ARN)) == "Allow"
    other_asset = ALLOWED_ARN.replace("assets/a-1", "assets/a-2")
    assert _effect(_invoke(["assets/a-1"], other_asset)) == "Deny"


def test_denied_scope_reports_unauthorized_rather_than_the_key_id():
    """A Deny must not leak the resolved key id as the principal."""
    response = _invoke(["assets/*"], OTHER_ARN)
    assert response["principalId"] == "unauthorized"
