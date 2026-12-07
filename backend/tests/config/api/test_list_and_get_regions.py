"""Unit tests for GET /settings/regions and GET /settings/regions/{satelliteId}."""

from __future__ import annotations

import json
import re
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
PRIMARY_REGION = "us-east-1"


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


def _seed_satellite(satellite_id: str, region: str, account_id: str, **overrides):
    """Insert a satellite record directly into DynamoDB (must be called inside mock_aws).

    Callers pass camelCase kwargs (the API-JSON spelling); the item is stored
    with snake_case business keys — the storage shape the repository writes
    (snake-case backend refactor). Structural keys stay uppercase.
    """
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    table = dynamodb.Table(CONFIG_TABLE)

    def _snake(name: str) -> str:
        return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()

    snake_overrides = {_snake(k): v for k, v in overrides.items()}
    item = {
        "PK": f"TENANT#{TENANT_ID}",
        "SK": f"SATELLITE#region#{region}#account#{account_id}",
        "satellite_id": satellite_id,
        "tenant_id": TENANT_ID,
        "region": region,
        "account_id": account_id,
        "display_name": snake_overrides.get("display_name", ""),
        "type": snake_overrides.get("type", "same-account"),
        "status": snake_overrides.get("status", "active"),
        "managed_by": "app",
        "layer_sync_status": snake_overrides.get("layer_sync_status", "current"),
        "artifact_sync_status": snake_overrides.get("artifact_sync_status", "current"),
        "active_connectors": Decimal(str(snake_overrides.get("active_connectors", 0))),
        "active_pipelines": Decimal(str(snake_overrides.get("active_pipelines", 0))),
        "created_by": USER_ID,
        "created_at": "2025-01-01T00:00:00+00:00",
        "updated_at": "2025-01-01T00:00:00+00:00",
    }
    # Merge any extra attributes (e.g. event_bus_arn, artifact_bucket)
    for k, v in snake_overrides.items():
        if k not in item:
            item[k] = v
    table.put_item(Item=item)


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


def _make_event(method: str, path: str, path_parameters: dict | None = None) -> dict:
    """Build a minimal API Gateway REST event."""
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": path_parameters,
        "queryStringParameters": None,
        "headers": {"Content-Type": "application/json"},
        "body": None,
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
    """Set up environment variables and return a moto context manager for tests."""
    monkeypatch.setenv("CONFIG_TABLE_NAME", CONFIG_TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("PRIMARY_REGION", PRIMARY_REGION)
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "config")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "ConfigService")

    with mock_aws():
        _create_config_table()

        from aws_lambda_powertools.event_handler import APIGatewayRestResolver
        from infra.satellite_repository import SatelliteRepository

        from shared_utilities import register_exception_handlers

        test_resolver = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(test_resolver)

        repo = SatelliteRepository(CONFIG_TABLE)

        import api.routes.get_region as gr
        import api.routes.list_regions as lr

        lr._repository = repo
        gr._repository = repo

        test_resolver.get("/settings/regions")(lr.list_regions)
        test_resolver.get("/settings/regions/<satellite_id>")(gr.get_region)

        yield test_resolver

        lr._repository = None
        gr._repository = None


def _resolve(test_resolver, event: dict) -> dict:
    """Resolve an event and return parsed response."""
    with (
        patch("api.routes.list_regions.get_current_context", return_value=_MockContext()),
        patch("api.routes.get_region.get_current_context", return_value=_MockContext()),
    ):
        response = test_resolver.resolve(event, {})

    status_code = response.get("statusCode", 200)
    body_str = response.get("body", "")
    parsed = (json.loads(body_str) if isinstance(body_str, str) else body_str) if body_str else {}
    return {"statusCode": status_code, "body": parsed}


# ==================================================================
# GET /settings/regions — List regions
# ==================================================================


class TestListRegions:
    """List returns primary region + all satellite regions."""

    def test_list_returns_primary_region_when_no_satellites(self, env):
        event = _make_event("GET", "/settings/regions")
        result = _resolve(env, event)

        assert result["statusCode"] == 200
        items = result["body"]["data"]["items"]
        assert len(items) == 1
        assert items[0]["type"] == "primary"
        assert items[0]["region"] == PRIMARY_REGION
        assert items[0]["status"] == "active"

    def test_list_returns_primary_plus_satellites(self, env):
        _seed_satellite("sat-001", "eu-west-1", "123456789012")
        _seed_satellite("sat-002", "ap-southeast-1", "123456789012")

        event = _make_event("GET", "/settings/regions")
        result = _resolve(env, event)

        assert result["statusCode"] == 200
        items = result["body"]["data"]["items"]
        assert len(items) == 3
        assert items[0]["type"] == "primary"
        assert items[0]["region"] == PRIMARY_REGION

    def test_list_includes_satellite_details(self, env):
        _seed_satellite(
            "sat-003",
            "eu-west-1",
            "111222333444",
            displayName="Europe Ireland",
            status="active",
            activeConnectors=5,
            activePipelines=2,
            layerSyncStatus="current",
            artifactSyncStatus="stale",
        )

        event = _make_event("GET", "/settings/regions")
        result = _resolve(env, event)

        assert result["statusCode"] == 200
        items = result["body"]["data"]["items"]
        assert len(items) == 2
        satellite = items[1]
        assert satellite["satelliteId"] == "sat-003"
        assert satellite["region"] == "eu-west-1"
        assert satellite["displayName"] == "Europe Ireland"
        assert satellite["status"] == "active"
        assert int(satellite["activeConnectors"]) == 5
        assert int(satellite["activePipelines"]) == 2


# ==================================================================
# GET /settings/regions/{satelliteId} — Get satellite details
# ==================================================================


class TestGetRegion:
    """Detail returns full SatelliteRecord."""

    def test_get_existing_satellite_returns_200(self, env):
        _seed_satellite(
            "sat-100",
            "eu-west-1",
            "123456789012",
            displayName="Europe",
            status="active",
            eventBusArn="arn:aws:events:eu-west-1:123456789012:event-bus/ml-dev-satellite-bus",
            artifactBucket="ml-dev-connector-artifacts-123456789012-eu-west-1",
            activeConnectors=3,
            activePipelines=1,
        )

        event = _make_event(
            "GET",
            "/settings/regions/sat-100",
            path_parameters={"satellite_id": "sat-100"},
        )
        result = _resolve(env, event)

        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["satelliteId"] == "sat-100"
        assert data["region"] == "eu-west-1"
        assert data["accountId"] == "123456789012"
        assert data["displayName"] == "Europe"
        assert data["status"] == "active"
        assert int(data["activeConnectors"]) == 3
        assert int(data["activePipelines"]) == 1
        assert "eventBusArn" in data
        assert "artifactBucket" in data


class TestGetRegionNotFound:
    """Non-existent satellite ID returns 404."""

    def test_nonexistent_satellite_returns_404(self, env):
        event = _make_event(
            "GET",
            "/settings/regions/sat-nonexistent",
            path_parameters={"satellite_id": "sat-nonexistent"},
        )
        result = _resolve(env, event)

        assert result["statusCode"] == 404
