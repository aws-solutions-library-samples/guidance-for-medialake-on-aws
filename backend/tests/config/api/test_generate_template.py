"""Unit tests for POST /settings/regions/generate-template endpoint."""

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
_config_api_src = str(Path(__file__).resolve().parents[3] / "src" / "config" / "api")
if _src not in sys.path:
    sys.path.insert(0, _src)
if _config_src not in sys.path:
    sys.path.insert(0, _config_src)
if _config_api_src not in sys.path:
    sys.path.insert(0, _config_api_src)

CONFIG_TABLE = "test-config"
TENANT_ID = "tenant-test"
USER_ID = "user-test"
MEDIA_LAKE_ACCOUNT = "111111111111"
TEMPLATE_BUCKET = "ml-dev-cf-templates"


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


@pytest.fixture
def app(monkeypatch):
    """Create a resolver backed by moto DynamoDB with the generate_template route."""
    monkeypatch.setenv("CONFIG_TABLE_NAME", CONFIG_TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "config")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "ConfigService")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("MEDIA_LAKE_ACCOUNT_ID", MEDIA_LAKE_ACCOUNT)
    monkeypatch.setenv("TEMPLATE_BUCKET", TEMPLATE_BUCKET)
    monkeypatch.setenv("PRIMARY_REGION", "us-east-1")

    with mock_aws():
        _create_config_table()

        # Create the template bucket
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=TEMPLATE_BUCKET)

        from aws_lambda_powertools.event_handler import APIGatewayRestResolver
        from infra.satellite_repository import SatelliteRepository

        from shared_utilities import register_exception_handlers

        resolver = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(resolver)

        repo = SatelliteRepository(CONFIG_TABLE)

        import api.routes.generate_template as gt

        gt._repository = repo

        # The route delegates template generation to the cf_template_generator
        # worker Lambda; stub that client so tests don't invoke a real Lambda.
        monkeypatch.setattr(
            gt,
            "invoke_cf_template_generator",
            lambda payload: {
                "status": "success",
                "template": "AWSTemplateFormatVersion: '2010-09-09'",
                "template_url": "https://ml-dev-cf-templates.s3.amazonaws.com/template.yaml",
                "console_url": (
                    "https://console.aws.amazon.com/cloudformation/home"
                    "#/stacks/create/review?templateURL="
                    "https://ml-dev-cf-templates.s3.amazonaws.com/template.yaml"
                ),
                "external_id": payload["external_id"],
                "expires_at": "2026-01-01T00:00:00Z",
            },
        )

        resolver.post("/settings/regions/generate-template")(gt.generate_template)

        yield resolver

        gt._repository = None


def _resolve(resolver, event: dict) -> dict:
    with patch("shared_utilities.get_current_context", return_value=_MockContext()):
        response = resolver.resolve(event, {})

    status_code = response.get("statusCode", 200)
    body_str = response.get("body", "")
    parsed = (json.loads(body_str) if isinstance(body_str, str) else body_str) if body_str else {}
    return {"statusCode": status_code, "body": parsed}


# ==================================================================
# POST /settings/regions/generate-template
# ==================================================================


class TestGenerateTemplateEndpoint:
    """Valid request returns 202 with template info."""

    def test_valid_request_returns_202(self, app):
        event = _make_event(
            "POST",
            "/settings/regions/generate-template",
            body={
                "target_account_id": "222222222222",
                "regions": ["us-east-1", "eu-west-1"],
            },
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 202
        data = result["body"]["data"]
        assert "registrationId" in data
        assert data["targetAccountId"] == "222222222222"
        assert data["status"] == "pending"
        assert "externalId" in data
        assert data["externalId"].startswith("ml-ext-")
        assert "stackVersion" in data
        assert data["regions"] == ["us-east-1", "eu-west-1"]

    def test_valid_request_returns_template_url(self, app):
        event = _make_event(
            "POST",
            "/settings/regions/generate-template",
            body={
                "target_account_id": "222222222222",
                "regions": ["eu-west-1"],
            },
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 202
        data = result["body"]["data"]
        assert data["templateUrl"] != ""
        assert data["consoleUrl"] != ""
        assert "cloudformation" in data["consoleUrl"]

    def test_with_optional_fields(self, app):
        event = _make_event(
            "POST",
            "/settings/regions/generate-template",
            body={
                "target_account_id": "333333333333",
                "regions": ["ap-southeast-1"],
                "enabled_services": ["connectors"],
                "display_name": "Partner APAC",
            },
        )
        result = _resolve(app, event)

        assert result["statusCode"] == 202
        data = result["body"]["data"]
        assert data["targetAccountId"] == "333333333333"


class TestGenerateTemplateValidation:
    """Invalid inputs return 400."""

    def test_invalid_account_id_returns_400(self, app):
        event = _make_event(
            "POST",
            "/settings/regions/generate-template",
            body={"target_account_id": "12345", "regions": ["us-east-1"]},
        )
        result = _resolve(app, event)
        assert result["statusCode"] == 400

    def test_empty_regions_returns_400(self, app):
        event = _make_event(
            "POST",
            "/settings/regions/generate-template",
            body={"target_account_id": "222222222222", "regions": []},
        )
        result = _resolve(app, event)
        assert result["statusCode"] == 400

    def test_invalid_region_format_returns_400(self, app):
        event = _make_event(
            "POST",
            "/settings/regions/generate-template",
            body={"target_account_id": "222222222222", "regions": ["invalid"]},
        )
        result = _resolve(app, event)
        assert result["statusCode"] == 400

    def test_missing_account_id_returns_400(self, app):
        event = _make_event(
            "POST",
            "/settings/regions/generate-template",
            body={"regions": ["us-east-1"]},
        )
        result = _resolve(app, event)
        assert result["statusCode"] == 400


class TestGenerateTemplateConflict:
    """Duplicate registration returns 409."""

    def test_duplicate_registration_returns_409(self, app):
        body = {
            "target_account_id": "222222222222",
            "regions": ["us-east-1"],
        }
        event = _make_event("POST", "/settings/regions/generate-template", body=body)

        # First request succeeds
        result1 = _resolve(app, event)
        assert result1["statusCode"] == 202

        # Second request returns 409
        result2 = _resolve(app, event)
        assert result2["statusCode"] == 409

    def test_different_accounts_do_not_conflict(self, app):
        event1 = _make_event(
            "POST",
            "/settings/regions/generate-template",
            body={"target_account_id": "222222222222", "regions": ["us-east-1"]},
        )
        event2 = _make_event(
            "POST",
            "/settings/regions/generate-template",
            body={"target_account_id": "333333333333", "regions": ["us-east-1"]},
        )

        result1 = _resolve(app, event1)
        result2 = _resolve(app, event2)

        assert result1["statusCode"] == 202
        assert result2["statusCode"] == 202
