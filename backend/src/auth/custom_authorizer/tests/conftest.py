"""Pytest configuration and fixtures."""

import os
import sys
from unittest.mock import Mock

import pytest

# The authorizer's runtime modules use Lambda-style bare imports
# (``from models import ...``), so the package directory itself must be on
# sys.path for the suite to import them the same way. Without this the tests
# were only runnable from inside backend/tests/auth, whose conftest happens
# to do the same insertion.
_PACKAGE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PACKAGE_DIR not in sys.path:
    sys.path.insert(0, _PACKAGE_DIR)
# shared_utilities reaches the deployed authorizer as the shared-utilities layer
# (the caller proof verifier lives there); the suite puts the same code on the path.
_SHARED_UTILITIES = os.path.abspath(
    os.path.join(_PACKAGE_DIR, "..", "..", "..", "..", "layers", "shared-utilities", "python")
)
if _SHARED_UTILITIES not in sys.path:
    sys.path.append(_SHARED_UTILITIES)

# The authorizer reads two shared resources that must never be touched from a unit
# test: the API-key HMAC secret (Secrets Manager) and the rate-limit counter table
# (DynamoDB). Both are stubbed below.
#
# This suite is NOT run by scripts/ci/backend-domain-tests.sh (that walks
# backend/tests/<domain>), so a gap here stays invisible in CI — which is how the
# HMAC change originally landed with these tests broken. Run it explicitly:
#   cd backend/src/auth/custom_authorizer && python -m pytest tests
os.environ.setdefault(
    "API_KEY_HMAC_SECRET_ARN",
    "arn:aws:secretsmanager:us-east-1:000000000000:secret:test-api-key-hmac-abc123",
)

#: Deterministic key material. Issuance and verification must key off the SAME
#: value, which is the property the round-trip tests depend on.
_TEST_HMAC_KEY = b"test-hmac-key-not-a-real-secret"


@pytest.fixture(autouse=True)
def _stub_hmac_key(monkeypatch):
    """Serve the HMAC key locally instead of calling Secrets Manager.

    Stubbed at the resolver seam rather than by mocking boto3, so a failure points
    at the hashing contract instead of at a client mock.
    """
    try:
        from strategies import api_key_strategy as _strategy
    except Exception:
        yield
        return

    monkeypatch.setattr(_strategy, "_get_hmac_key", lambda: _TEST_HMAC_KEY, raising=False)
    yield


@pytest.fixture(autouse=True)
def _disable_rate_limiting(monkeypatch):
    """Keep the shared rate-limit counter out of unit tests.

    Without this every strategy test would try to reach DynamoDB through
    ``_validate_rate_limit``. ``test_rate_limiter.py`` drives the limiter directly
    with its own fake table, and overrides this by patching ``_get_table``.
    """
    try:
        import rate_limiter
    except Exception:
        yield
        return

    rate_limiter.reset_for_tests()
    monkeypatch.setattr(rate_limiter, "_get_table", lambda: None, raising=False)
    yield
    rate_limiter.reset_for_tests()


class _NoConfigRows:
    """A config table with no tenant rows: every tenant setting reads as its default (on)."""

    def Table(self, _name):  # noqa: N802 - boto3's name
        return self

    def get_item(self, **_kwargs):
        return {}


@pytest.fixture(autouse=True)
def _tenant_settings_default_on(monkeypatch):
    """Keep the tenant config table out of unit tests: every tenant setting is at its default.

    The API-key strategy and the create/rotate gate read ``api_keys_enabled`` through
    ``tenant_setting_gates``. Without this every test that authenticates a key would try to
    reach DynamoDB (and fail closed). ``test_api_keys_off.py`` installs its own reader.
    """
    try:
        import tenant_setting_gates
        from tenant_settings import TenantSettingsReader
    except Exception:
        yield
        return

    monkeypatch.setattr(
        tenant_setting_gates,
        "_reader",
        TenantSettingsReader(_NoConfigRows(), "config"),
        raising=False,
    )
    yield


@pytest.fixture
def lambda_context():
    """Create a mock Lambda context."""
    context = Mock()
    context.request_id = "test-request-id-123"
    context.invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:CustomAuthorizer"
    context.aws_request_id = "test-request-id-123"
    context.log_group_name = "/aws/lambda/CustomAuthorizer"
    context.log_stream_name = "2025/01/15/[$LATEST]test"
    context.function_name = "CustomAuthorizer"
    context.memory_limit_in_mb = "512"
    context.function_version = "$LATEST"
    return context


@pytest.fixture
def api_gateway_event():
    """Create a mock API Gateway authorizer event."""
    return {
        "type": "TOKEN",
        "methodArn": "arn:aws:execute-api:us-east-1:123456789012:api123/prod/GET/assets/123",
        "headers": {},
        "queryStringParameters": None,
        "requestContext": {
            "accountId": "123456789012",
            "apiId": "api123",
            "stage": "prod",
            "requestId": "test-request-id",
            "identity": {
                "sourceIp": "192.168.1.100",
                "userAgent": "Mozilla/5.0",
            },
        },
    }


@pytest.fixture(autouse=True)
def _clear_grants_memo():
    """The authorizer's in-container grants memo is module state; start each test empty."""

    def clear():
        for name, module in list(sys.modules.items()):
            if name.rsplit(".", 1)[-1] == "grants_resolver" and hasattr(
                module, "clear_grants_memo"
            ):
                module.clear_grants_memo()

    clear()
    yield
    clear()
