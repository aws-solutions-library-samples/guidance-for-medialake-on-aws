"""Unit tests for satellite health endpoints.

GET /settings/regions/{satelliteId}/health
GET /settings/regions/health

"""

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
    """Insert a satellite record directly into DynamoDB.

    Business attributes are snake_case — the storage shape the repository
    writes (snake-case backend refactor); structural keys stay uppercase.
    """
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    table = dynamodb.Table(CONFIG_TABLE)
    item = {
        "PK": f"TENANT#{TENANT_ID}",
        "SK": f"SATELLITE#region#{region}#account#{account_id}",
        "satellite_id": satellite_id,
        "tenant_id": TENANT_ID,
        "region": region,
        "account_id": account_id,
        "display_name": overrides.get("display_name", ""),
        "type": overrides.get("type", "same-account"),
        "status": overrides.get("status", "active"),
        "managed_by": "app",
        "layer_sync_status": overrides.get("layer_sync_status", "current"),
        "artifact_sync_status": overrides.get("artifact_sync_status", "current"),
        "active_connectors": Decimal(str(overrides.get("active_connectors", 0))),
        "active_pipelines": Decimal(str(overrides.get("active_pipelines", 0))),
        "created_by": USER_ID,
        "created_at": "2025-01-01T00:00:00+00:00",
        "updated_at": "2025-01-01T00:00:00+00:00",
    }
    for k, v in overrides.items():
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
    """Set up environment variables and return a test resolver."""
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

        import api.routes.satellite_health as sh

        sh._repository = repo

        test_resolver.get("/settings/regions/<satellite_id>/health")(sh.get_satellite_health)
        test_resolver.get("/settings/regions/health")(sh.get_aggregate_health)

        yield test_resolver

        sh._repository = None


def _resolve(test_resolver, event: dict) -> dict:
    """Resolve an event and return parsed response."""
    with patch(
        "api.routes.satellite_health.get_current_context",
        return_value=_MockContext(),
    ):
        response = test_resolver.resolve(event, {})

    status_code = response.get("statusCode", 200)
    body_str = response.get("body", "")
    parsed = (json.loads(body_str) if isinstance(body_str, str) else body_str) if body_str else {}
    return {"statusCode": status_code, "body": parsed}


# ==================================================================
# GET /settings/regions/{satelliteId}/health
# ==================================================================


class TestGetSatelliteHealth:
    """Per-satellite health status."""

    def test_active_satellite_is_healthy(self, env):
        _seed_satellite("sat-h1", "eu-west-1", "123456789012", status="active")

        event = _make_event(
            "GET",
            "/settings/regions/sat-h1/health",
            path_parameters={"satellite_id": "sat-h1"},
        )
        result = _resolve(env, event)

        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["satelliteId"] == "sat-h1"
        assert data["band"] == "healthy"
        assert data["lifecycle"] == "active"
        # The three named probe results are gone: none of them was ever executed.
        assert "health" not in data

    def test_degraded_satellite_reports_the_degraded_band(self, env):
        _seed_satellite("sat-h2", "ap-southeast-1", "123456789012", status="degraded")

        event = _make_event(
            "GET",
            "/settings/regions/sat-h2/health",
            path_parameters={"satellite_id": "sat-h2"},
        )
        result = _resolve(env, event)

        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["band"] == "degraded"
        assert data["lifecycle"] == "active"

    def test_failed_satellite_is_an_error_band(self, env):
        _seed_satellite("sat-h3", "us-west-2", "123456789012", status="failed")

        event = _make_event(
            "GET",
            "/settings/regions/sat-h3/health",
            path_parameters={"satellite_id": "sat-h3"},
        )
        result = _resolve(env, event)

        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["band"] == "error"

    def test_nonexistent_satellite_returns_404(self, env):
        event = _make_event(
            "GET",
            "/settings/regions/sat-nope/health",
            path_parameters={"satellite_id": "sat-nope"},
        )
        result = _resolve(env, event)

        assert result["statusCode"] == 404


# ==================================================================
# GET /settings/regions/health
# ==================================================================


class TestGetAggregateHealth:
    """Aggregate health summary across active satellites."""

    def test_no_satellites_returns_empty_summary(self, env):
        event = _make_event("GET", "/settings/regions/health")
        result = _resolve(env, event)

        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["totalActive"] == 0
        # No contributing satellites means no evidence, so the rollup is `unknown`.
        # Reporting `healthy` for a fleet nobody has heard from is the exact failure
        # the canonical vocabulary exists to prevent.
        assert data["band"] == "unknown"
        assert data["counts"] == {
            "healthy": 0,
            "unknown": 0,
            "degraded": 0,
            "error": 0,
        }
        assert data["satellites"] == []

    def test_all_active_satellites_healthy(self, env):
        _seed_satellite("sat-a1", "eu-west-1", "123456789012", status="active")
        _seed_satellite("sat-a2", "ap-southeast-1", "123456789012", status="active")

        event = _make_event("GET", "/settings/regions/health")
        result = _resolve(env, event)

        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["totalActive"] == 2
        assert data["band"] == "healthy"
        assert data["counts"]["healthy"] == 2
        assert len(data["satellites"]) == 2

    def test_mixed_active_and_degraded(self, env):
        _seed_satellite("sat-m1", "eu-west-1", "123456789012", status="active")
        _seed_satellite("sat-m2", "ap-southeast-1", "123456789012", status="degraded")

        event = _make_event("GET", "/settings/regions/health")
        result = _resolve(env, event)

        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["totalActive"] == 2
        # Worst-rank-wins: one degraded satellite degrades the fleet band.
        assert data["band"] == "degraded"
        assert data["counts"]["healthy"] == 1
        assert data["counts"]["degraded"] == 1

    def test_excludes_non_active_statuses(self, env):
        _seed_satellite("sat-e1", "eu-west-1", "123456789012", status="active")
        _seed_satellite("sat-e2", "us-west-2", "222222222222", status="provisioning")
        _seed_satellite("sat-e3", "ap-northeast-1", "333333333333", status="decommissioned")
        _seed_satellite("sat-e4", "eu-central-1", "444444444444", status="failed")

        event = _make_event("GET", "/settings/regions/health")
        result = _resolve(env, event)

        assert result["statusCode"] == 200
        data = result["body"]["data"]
        # Only the "active" satellite should be included
        assert data["totalActive"] == 1
        assert data["band"] == "healthy"
        assert data["counts"]["healthy"] == 1
        assert data["counts"]["degraded"] == 0
