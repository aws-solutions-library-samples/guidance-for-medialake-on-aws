"""Unit tests for POST /settings/regions — satellite registration endpoint."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

# Ensure backend/src and backend/src/config are importable
_src = str(Path(__file__).resolve().parents[3] / "src")
_config_src = str(Path(__file__).resolve().parents[3] / "src" / "config")
if _src not in sys.path:
    sys.path.insert(0, _src)
if _config_src not in sys.path:
    sys.path.insert(0, _config_src)

CONFIG_TABLE = "test-config"
TENANT_ID = "tenant-test"
USER_ID = "user-test"


# ---------------------------------------------------------------------------
# DynamoDB table setup
# ---------------------------------------------------------------------------


def _create_config_table():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    dynamodb.create_table(
        TableName=CONFIG_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


# ---------------------------------------------------------------------------
# Mock context
# ---------------------------------------------------------------------------


class _MockContext:
    tenant_id = TENANT_ID
    user_id = USER_ID
    correlation_id = "test-correlation-id"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_event(
    method: str,
    path: str,
    body: dict | None = None,
) -> dict:
    """Build a minimal API Gateway REST event."""
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": None,
        "queryStringParameters": None,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body) if body else None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "test-request-id",
            "identity": {},
            "resourcePath": path,
            "httpMethod": method,
            "accountId": "123456789012",
            "apiId": "test-api",
        },
        "stageVariables": None,
    }


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def app(monkeypatch):
    """Create a resolver backed by moto DynamoDB with the register_satellite route."""
    monkeypatch.setenv("CONFIG_TABLE_NAME", CONFIG_TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "config")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "ConfigService")
    monkeypatch.setenv("SATELLITE_MANAGER_STATE_MACHINE_ARN", "")

    with mock_aws():
        _create_config_table()

        from aws_lambda_powertools.event_handler import APIGatewayRestResolver
        from infra.satellite_repository import SatelliteRepository

        from shared_utilities import register_exception_handlers

        resolver = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(resolver)

        repo = SatelliteRepository(CONFIG_TABLE)

        # Import the route module and wire it up
        import api.routes.register_satellite as rs

        rs._repository = repo

        # Register the route on our test resolver
        resolver.post("/settings/regions")(rs.register_satellite)

        yield resolver

        rs._repository = None


def _resolve(resolver, event: dict) -> dict:
    """Resolve an event and return parsed response."""
    with (
        patch("shared_utilities.get_current_context", return_value=_MockContext()),
        patch("api.routes.register_satellite.publish_event") as mock_publish,
    ):
        response = resolver.resolve(event, {})

    status_code = response.get("statusCode", 200)
    body_str = response.get("body", "")
    parsed = (json.loads(body_str) if isinstance(body_str, str) else body_str) if body_str else {}
    return {"statusCode": status_code, "body": parsed, "mock_publish": mock_publish}


# ==================================================================
# POST /settings/regions — Registration
# ==================================================================


class TestRegisterSatellite:
    """Valid registration returns 202 with satellite ID and status."""

    def test_register_valid_satellite_returns_202(self, app):
        event = _make_event(
            "POST",
            "/settings/regions",
            body={"region": "eu-west-1", "account_id": "123456789012"},
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 202
        data = result["body"]["data"]
        assert "satelliteId" in data
        assert data["region"] == "eu-west-1"
        assert data["accountId"] == "123456789012"
        assert data["status"] == "provisioning"

    def test_register_with_display_name(self, app):
        event = _make_event(
            "POST",
            "/settings/regions",
            body={
                "region": "ap-southeast-1",
                "account_id": "111122223333",
                "display_name": "Singapore",
            },
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 202
        assert result["body"]["data"]["region"] == "ap-southeast-1"


class TestRegisterSatelliteValidation:
    """Invalid region/account returns 400."""

    def test_invalid_region_returns_400(self, app):
        event = _make_event(
            "POST",
            "/settings/regions",
            body={"region": "invalid-region", "account_id": "123456789012"},
        )
        result = _resolve(app, event)
        assert result["statusCode"] == 400

    def test_invalid_account_id_returns_400(self, app):
        event = _make_event(
            "POST",
            "/settings/regions",
            body={"region": "eu-west-1", "account_id": "12345"},
        )
        result = _resolve(app, event)
        assert result["statusCode"] == 400

    def test_missing_region_returns_400(self, app):
        event = _make_event(
            "POST",
            "/settings/regions",
            body={"account_id": "123456789012"},
        )
        result = _resolve(app, event)
        assert result["statusCode"] == 400

    def test_missing_account_id_defaults_to_same_account(self, app):
        """account_id is optional: a missing/empty value means SAME-ACCOUNT
        registration — the route resolves the current account (Lambda ARN or
        STS) and proceeds. This used to be a 400; the contract changed when
        same-account registration became the default flow."""
        event = _make_event(
            "POST",
            "/settings/regions",
            body={"region": "eu-west-1"},
        )
        result = _resolve(app, event)
        assert result["statusCode"] == 202


class TestRegisterSatelliteDuplicate:
    """Duplicate (tenant_id, region, account_id) returns 409."""

    def test_duplicate_registration_returns_409(self, app):
        body = {"region": "eu-west-1", "account_id": "123456789012"}
        event = _make_event("POST", "/settings/regions", body=body)

        # First registration succeeds
        result1 = _resolve(app, event)
        assert result1["statusCode"] == 202

        # Second registration returns 409
        result2 = _resolve(app, event)
        assert result2["statusCode"] == 409

    def test_an_active_record_still_returns_409(self, app):
        import api.routes.register_satellite as rs

        body = {"region": "eu-west-1", "account_id": "123456789012"}
        event = _make_event("POST", "/settings/regions", body=body)
        assert _resolve(app, event)["statusCode"] == 202
        rs._repository.update_satellite_status(*self._key(rs), "active")
        assert _resolve(app, event)["statusCode"] == 409

    @pytest.mark.parametrize("old_status", ["decommissioned", "failed"])
    def test_a_decommissioned_or_failed_region_can_be_registered_again(self, app, old_status):
        import api.routes.register_satellite as rs

        body = {"region": "eu-west-1", "account_id": "123456789012"}
        event = _make_event("POST", "/settings/regions", body=body)
        first = _resolve(app, event)
        assert first["statusCode"] == 202
        rs._repository.update_satellite_status(*self._key(rs), old_status)

        second = _resolve(app, event)

        assert second["statusCode"] == 202
        new_id = second["body"]["data"]["satelliteId"]
        assert new_id != first["body"]["data"]["satelliteId"]
        stored = rs._repository.get_satellite(*self._key(rs))
        assert stored["satellite_id"] == new_id
        assert stored["status"] == "provisioning"

    @staticmethod
    def _key(rs) -> tuple[str, str, str]:
        (row,) = [
            s for s in rs._repository._table.scan()["Items"] if s["SK"].startswith("SATELLITE#")
        ]
        return row["tenant_id"], row["region"], row["account_id"]


class TestRegisterSatelliteEvent:
    """SatelliteRegistered event emitted on success."""

    def test_emits_satellite_registered_event(self, app):
        event = _make_event(
            "POST",
            "/settings/regions",
            body={"region": "eu-west-1", "account_id": "123456789012"},
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 202
        result["mock_publish"].assert_called_once()

        published_event = result["mock_publish"].call_args[0][0]
        assert published_event.detail_type == "SatelliteRegistered"
        assert published_event.source == "media-lake.config"
        assert published_event.region == "eu-west-1"
        assert published_event.account_id == "123456789012"
        assert published_event.satellite_type == "same-account"
