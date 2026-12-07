"""Unit tests for PATCH /settings/regions/{satelliteId} — update satellite endpoint."""

from __future__ import annotations

import json
import sys
from decimal import Decimal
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


def _seed_satellite(satellite_id: str = "sat-abc123", status: str = "active"):
    """Insert a satellite record directly into DynamoDB."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    table = dynamodb.Table(CONFIG_TABLE)
    table.put_item(
        Item={
            "PK": f"TENANT#{TENANT_ID}",
            "SK": "SATELLITE#region#eu-west-1#account#222222222222",
            "satellite_id": satellite_id,
            "tenant_id": TENANT_ID,
            "region": "eu-west-1",
            "account_id": "222222222222",
            "display_name": "Europe Ireland",
            "description": "Original description",
            "type": "same-account",
            "status": status,
            "managed_by": "app",
            "layer_sync_status": "current",
            "artifact_sync_status": "current",
            "active_connectors": Decimal("0"),
            "active_pipelines": Decimal("0"),
            "created_by": USER_ID,
            "created_at": "2025-01-01T00:00:00+00:00",
            "updated_at": "2025-01-01T00:00:00+00:00",
        }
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
def env(monkeypatch):
    """Create a resolver backed by moto DynamoDB with the update route."""
    monkeypatch.setenv("CONFIG_TABLE_NAME", CONFIG_TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "config")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "ConfigService")

    with mock_aws():
        _create_config_table()

        from aws_lambda_powertools.event_handler import APIGatewayRestResolver
        from infra.satellite_repository import SatelliteRepository

        from shared_utilities import register_exception_handlers

        resolver = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(resolver)

        repo = SatelliteRepository(CONFIG_TABLE)

        import api.routes.update_satellite as us

        us._repository = repo

        resolver.patch("/settings/regions/<satellite_id>")(us.update_satellite)

        yield resolver

        us._repository = None


def _resolve(resolver, event: dict) -> dict:
    """Resolve an event and return parsed response."""
    with patch(
        "api.routes.update_satellite.get_current_context",
        return_value=_MockContext(),
    ):
        response = resolver.resolve(event, {})

    status_code = response.get("statusCode", 200)
    body_str = response.get("body", "")
    parsed = (json.loads(body_str) if isinstance(body_str, str) else body_str) if body_str else {}
    return {"statusCode": status_code, "body": parsed}


# ==================================================================
# PATCH /settings/regions/{satelliteId} — Update satellite
# ==================================================================


class TestUpdateSatelliteSuccess:
    """PATCH updates displayName and description, returns 200."""

    def test_update_display_name_returns_200(self, env):
        _seed_satellite()

        event = _make_event(
            "PATCH",
            "/settings/regions/sat-abc123",
            body={"display_name": "Updated Name"},
        )
        result = _resolve(env, event)

        assert result["statusCode"] == 200
        assert result["body"]["data"]["displayName"] == "Updated Name"

    def test_update_description_returns_200(self, env):
        _seed_satellite()

        event = _make_event(
            "PATCH",
            "/settings/regions/sat-abc123",
            body={"description": "New description"},
        )
        result = _resolve(env, event)

        assert result["statusCode"] == 200
        assert result["body"]["data"]["description"] == "New description"

    def test_update_both_fields_returns_200(self, env):
        _seed_satellite()

        event = _make_event(
            "PATCH",
            "/settings/regions/sat-abc123",
            body={"display_name": "New Name", "description": "New desc"},
        )
        result = _resolve(env, event)

        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["displayName"] == "New Name"
        assert data["description"] == "New desc"

    def test_update_persists_to_dynamodb(self, env):
        _seed_satellite()

        event = _make_event(
            "PATCH",
            "/settings/regions/sat-abc123",
            body={"display_name": "Persisted Name"},
        )
        _resolve(env, event)

        # Verify directly in DynamoDB
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        table = dynamodb.Table(CONFIG_TABLE)
        resp = table.get_item(
            Key={
                "PK": f"TENANT#{TENANT_ID}",
                "SK": "SATELLITE#region#eu-west-1#account#222222222222",
            }
        )
        # Verify directly in DynamoDB — business attributes are stored
        # snake_case (snake-case backend refactor).
        assert resp["Item"]["display_name"] == "Persisted Name"

    def test_update_sets_updated_at(self, env):
        _seed_satellite()

        event = _make_event(
            "PATCH",
            "/settings/regions/sat-abc123",
            body={"display_name": "Timestamped"},
        )
        result = _resolve(env, event)

        assert result["statusCode"] == 200
        # updatedAt should be different from the seed value
        assert result["body"]["data"]["updatedAt"] != "2025-01-01T00:00:00+00:00"


class TestUpdateSatelliteNotFound:
    """Return 404 for non-existent satellite."""

    def test_update_nonexistent_satellite_returns_404(self, env):
        event = _make_event(
            "PATCH",
            "/settings/regions/sat-nonexistent",
            body={"display_name": "Nope"},
        )
        result = _resolve(env, event)

        assert result["statusCode"] == 404


class TestUpdateSatelliteValidation:
    """Validation: at least one field required, field constraints enforced."""

    def test_empty_body_returns_400(self, env):
        _seed_satellite()

        event = _make_event(
            "PATCH",
            "/settings/regions/sat-abc123",
            body={},
        )
        result = _resolve(env, event)

        assert result["statusCode"] == 400

    def test_no_body_returns_400(self, env):
        _seed_satellite()

        event = _make_event("PATCH", "/settings/regions/sat-abc123")
        result = _resolve(env, event)

        assert result["statusCode"] == 400
