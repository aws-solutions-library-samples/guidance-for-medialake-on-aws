"""Unit tests for POST /settings/regions/validate-trust endpoint."""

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

_src = str(Path(__file__).resolve().parents[3] / "src")
_config_src = str(Path(__file__).resolve().parents[3] / "src" / "config")
if _src not in sys.path:
    sys.path.insert(0, _src)
if _config_src not in sys.path:
    sys.path.insert(0, _config_src)

CONFIG_TABLE = "test-config"
TENANT_ID = "tenant-test"
USER_ID = "user-test"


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


class _MockContext:
    tenant_id = TENANT_ID
    user_id = USER_ID
    correlation_id = "test-correlation-id"


def _make_event(method: str, path: str, body: dict | None = None) -> dict:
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


def _seed_registration(
    repo, registration_id="reg-test123", external_id="ml-ext-tenant-test-abc123"
):
    """Seed a pending CrossAccountRegistration in DynamoDB."""
    repo.create_registration(
        {
            "tenantId": TENANT_ID,
            "registrationId": registration_id,
            "targetAccountId": "222222222222",
            "regions": ["us-east-1", "eu-west-1"],
            "enabledServices": ["connectors", "pipelines"],
            "externalId": external_id,
            "templateVersion": "1.0.0",
            "templateGeneratedAt": "2024-01-01T00:00:00+00:00",
            "status": "pending",
        }
    )
    return registration_id


@pytest.fixture
def app_fixture(monkeypatch):
    """Create a resolver backed by moto DynamoDB with the validate_trust route."""
    monkeypatch.setenv("CONFIG_TABLE_NAME", CONFIG_TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "config")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "ConfigService")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("PRIMARY_ACCOUNT_ID", "111111111111")
    monkeypatch.setenv("PRIMARY_REGION", "us-east-1")
    monkeypatch.setenv("SATELLITE_MANAGER_STATE_MACHINE_ARN", "")

    with mock_aws():
        _create_config_table()

        from aws_lambda_powertools.event_handler import APIGatewayRestResolver
        from infra.satellite_repository import SatelliteRepository

        from shared_utilities import register_exception_handlers

        resolver = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(resolver)

        repo = SatelliteRepository(CONFIG_TABLE)

        import api.routes.validate_trust as vt

        vt._repository = repo

        # Register the raw function (unwrapped) on our test resolver
        resolver.post("/settings/regions/validate-trust")(vt.validate_trust)

        yield resolver, repo

        vt._repository = None


def _resolve(resolver, event: dict) -> dict:
    with patch("api.routes.validate_trust.get_current_context", return_value=_MockContext()):
        response = resolver.resolve(event, {})

    status_code = response.get("statusCode", 200)
    body_str = response.get("body", "")
    parsed = (json.loads(body_str) if isinstance(body_str, str) else body_str) if body_str else {}
    return {"statusCode": status_code, "body": parsed}


# ==================================================================
# Tests
# ==================================================================


class TestValidateTrustSuccess:
    """Successful AssumeRole updates status and starts provisioning."""

    def test_successful_validation_returns_202(self, app_fixture):
        resolver, repo = app_fixture
        reg_id = _seed_registration(repo)

        event = _make_event(
            "POST",
            "/settings/regions/validate-trust",
            body={
                "registration_id": reg_id,
                "trust_role_arn": "arn:aws:iam::222222222222:role/ml-dev-MediaLakeTrustRole",
                "execution_role_arn": "arn:aws:iam::222222222222:role/ml-dev-MediaLakeExecutionRole",
            },
        )

        # Mock the STS AssumeRole call to succeed
        with patch("api.routes.validate_trust._assume_role", return_value={"AccessKeyId": "AKIA"}):
            result = _resolve(resolver, event)

        assert result["statusCode"] == 202
        data = result["body"]["data"]
        assert data["registrationId"] == reg_id
        assert data["status"] == "validating"
        assert "satellites" in data
        assert len(data["satellites"]) == 2  # us-east-1 and eu-west-1

    def test_registration_status_updated_to_validating(self, app_fixture):
        resolver, repo = app_fixture
        reg_id = _seed_registration(repo)

        event = _make_event(
            "POST",
            "/settings/regions/validate-trust",
            body={
                "registration_id": reg_id,
                "trust_role_arn": "arn:aws:iam::222222222222:role/ml-dev-MediaLakeTrustRole",
                "execution_role_arn": "arn:aws:iam::222222222222:role/ml-dev-MediaLakeExecutionRole",
            },
        )

        with patch("api.routes.validate_trust._assume_role", return_value={"AccessKeyId": "AKIA"}):
            _resolve(resolver, event)

        # Verify registration was updated — the repository returns snake_case
        # business keys (snake-case backend refactor).
        reg = repo.get_registration(TENANT_ID, reg_id)
        assert reg["status"] == "validating"
        assert reg["trust_role_arn"] == "arn:aws:iam::222222222222:role/ml-dev-MediaLakeTrustRole"
        assert (
            reg["execution_role_arn"]
            == "arn:aws:iam::222222222222:role/ml-dev-MediaLakeExecutionRole"
        )
        assert "validated_at" in reg

    def test_satellite_records_created_per_region(self, app_fixture):
        resolver, repo = app_fixture
        reg_id = _seed_registration(repo)

        event = _make_event(
            "POST",
            "/settings/regions/validate-trust",
            body={
                "registration_id": reg_id,
                "trust_role_arn": "arn:aws:iam::222222222222:role/ml-dev-MediaLakeTrustRole",
                "execution_role_arn": "arn:aws:iam::222222222222:role/ml-dev-MediaLakeExecutionRole",
            },
        )

        with patch("api.routes.validate_trust._assume_role", return_value={"AccessKeyId": "AKIA"}):
            _resolve(resolver, event)

        # Verify satellite records were created
        satellites = repo.list_satellites_by_tenant(TENANT_ID)
        assert len(satellites) == 2

        regions = {s["region"] for s in satellites}
        assert regions == {"us-east-1", "eu-west-1"}

        for sat in satellites:
            assert sat["status"] == "provisioning"
            assert sat["account_id"] == "222222222222"
            assert (
                sat["provisioning_role_arn"]
                == "arn:aws:iam::222222222222:role/ml-dev-MediaLakeTrustRole"
            )
            assert sat["external_id"] == "ml-ext-tenant-test-abc123"


class TestValidateTrustFailure:
    """Failed AssumeRole returns 403."""

    def test_assume_role_failure_returns_403(self, app_fixture):
        resolver, repo = app_fixture
        reg_id = _seed_registration(repo)

        event = _make_event(
            "POST",
            "/settings/regions/validate-trust",
            body={
                "registration_id": reg_id,
                "trust_role_arn": "arn:aws:iam::222222222222:role/ml-dev-MediaLakeTrustRole",
                "execution_role_arn": "arn:aws:iam::222222222222:role/ml-dev-MediaLakeExecutionRole",
            },
        )

        from botocore.exceptions import ClientError

        error = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "Not authorized"}},
            "AssumeRole",
        )
        with patch("api.routes.validate_trust._assume_role", side_effect=error):
            result = _resolve(resolver, event)

        assert result["statusCode"] == 403
        data = result["body"]["data"]
        assert data["error"] == "CROSS_ACCOUNT_TRUST_FAILED"

    def test_registration_not_found_returns_404(self, app_fixture):
        resolver, repo = app_fixture

        event = _make_event(
            "POST",
            "/settings/regions/validate-trust",
            body={
                "registration_id": "reg-nonexistent",
                "trust_role_arn": "arn:aws:iam::222222222222:role/ml-dev-MediaLakeTrustRole",
                "execution_role_arn": "arn:aws:iam::222222222222:role/ml-dev-MediaLakeExecutionRole",
            },
        )

        result = _resolve(resolver, event)
        assert result["statusCode"] == 404

    def test_missing_fields_returns_400(self, app_fixture):
        resolver, repo = app_fixture

        event = _make_event(
            "POST",
            "/settings/regions/validate-trust",
            body={"registration_id": "reg-test"},
        )

        result = _resolve(resolver, event)
        assert result["statusCode"] == 400
