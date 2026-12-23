"""Property-based tests for satellite registration and querying.

**Satellite Uniqueness**
**Satellite List Completeness**
"""

from __future__ import annotations

import json
import os
import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import boto3
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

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
PRIMARY_REGION = "us-east-1"

# ---------------------------------------------------------------------------
# Hypothesis strategies for valid AWS regions and account IDs
# ---------------------------------------------------------------------------

aws_region_strategy = st.builds(
    lambda prefix, middle, num: f"{prefix}-{middle}-{num}",
    st.sampled_from(["us", "eu", "ap", "sa", "ca", "me", "af"]),
    st.sampled_from(["east", "west", "north", "south", "central", "northeast", "southeast"]),
    st.integers(min_value=1, max_value=9),
)

# [0-9], not \d: Hypothesis draws Unicode digits for \d, which the model refuses.
aws_account_id_strategy = st.from_regex(r"[0-9]{12}", fullmatch=True)


# ---------------------------------------------------------------------------
# Shared helpers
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


def _setup_env():
    os.environ["CONFIG_TABLE_NAME"] = CONFIG_TABLE
    os.environ["AWS_DEFAULT_REGION"] = "us-east-1"
    os.environ["PRIMARY_REGION"] = PRIMARY_REGION
    os.environ["POWERTOOLS_SERVICE_NAME"] = "config"
    os.environ["POWERTOOLS_METRICS_NAMESPACE"] = "ConfigService"
    os.environ["SATELLITE_MANAGER_STATE_MACHINE_ARN"] = ""


def _seed_satellite(region: str, account_id: str, satellite_id: str = "sat-test"):
    """Insert a satellite record directly into DynamoDB."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    table = dynamodb.Table(CONFIG_TABLE)
    table.put_item(
        Item={
            "PK": f"TENANT#{TENANT_ID}",
            "SK": f"SATELLITE#region#{region}#account#{account_id}",
            "satellite_id": satellite_id,
            "tenant_id": TENANT_ID,
            "region": region,
            "account_id": account_id,
            "display_name": "",
            "type": "same-account",
            "status": "active",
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


def _resolve_register(resolver, event: dict) -> dict:
    with (
        patch("shared_utilities.get_current_context", return_value=_MockContext()),
        patch("api.routes.register_satellite.publish_event"),
    ):
        response = resolver.resolve(event, {})
    status_code = response.get("statusCode", 200)
    body_str = response.get("body", "")
    parsed = (json.loads(body_str) if isinstance(body_str, str) else body_str) if body_str else {}
    return {"statusCode": status_code, "body": parsed}


def _resolve_list(resolver, event: dict) -> dict:
    with patch("api.routes.list_regions.get_current_context", return_value=_MockContext()):
        response = resolver.resolve(event, {})
    status_code = response.get("statusCode", 200)
    body_str = response.get("body", "")
    parsed = (json.loads(body_str) if isinstance(body_str, str) else body_str) if body_str else {}
    return {"statusCode": status_code, "body": parsed}


# ==================================================================
# Satellite Uniqueness
# ==================================================================


class TestSatelliteUniqueness:
    """**Satellite Uniqueness**

    *For any* tenant_id, region, and account_id tuple, at most one active
    Satellite_Record SHALL exist. Attempting to register a duplicate tuple
    SHALL result in a 409 conflict error.

    """

    @settings(max_examples=15, deadline=10000)
    @given(region=aws_region_strategy, account_id=aws_account_id_strategy)
    def test_duplicate_registration_returns_409(self, region: str, account_id: str):
        """Registering the same (tenant_id, region, account_id) twice always
        yields 202 on the first attempt and 409 on the second."""
        _setup_env()

        with mock_aws():
            _create_config_table()

            from aws_lambda_powertools.event_handler import APIGatewayRestResolver
            from infra.satellite_repository import SatelliteRepository

            from shared_utilities import register_exception_handlers

            resolver = APIGatewayRestResolver(enable_validation=True)
            register_exception_handlers(resolver)
            repo = SatelliteRepository(CONFIG_TABLE)

            import api.routes.register_satellite as rs

            rs._repository = repo
            resolver.post("/settings/regions")(rs.register_satellite)

            try:
                body = {"region": region, "account_id": account_id}
                event = _make_event("POST", "/settings/regions", body=body)

                result1 = _resolve_register(resolver, event)
                assert result1["statusCode"] == 202, (
                    f"First registration failed for ({region}, {account_id})"
                )

                result2 = _resolve_register(resolver, event)
                assert result2["statusCode"] == 409, (
                    f"Duplicate not rejected for ({region}, {account_id})"
                )
            finally:
                rs._repository = None


# ==================================================================
# Satellite List Completeness
# ==================================================================


class TestSatelliteListCompleteness:
    """**Satellite List Completeness**

    *For any* set of N registered satellites for a tenant, the list endpoint
    SHALL return exactly N satellite records plus the primary region record,
    and every registered satellite SHALL appear in the response.

    """

    @settings(max_examples=10, deadline=15000)
    @given(
        satellite_specs=st.lists(
            st.tuples(aws_region_strategy, aws_account_id_strategy),
            min_size=0,
            max_size=5,
            unique=True,
        )
    )
    def test_list_returns_primary_plus_all_satellites(self, satellite_specs: list[tuple[str, str]]):
        """After seeding N unique satellites, the list endpoint returns
        exactly N + 1 entries (primary + satellites), with primary first."""
        _setup_env()

        with mock_aws():
            _create_config_table()

            from aws_lambda_powertools.event_handler import APIGatewayRestResolver
            from infra.satellite_repository import SatelliteRepository

            from shared_utilities import register_exception_handlers

            resolver = APIGatewayRestResolver(enable_validation=True)
            register_exception_handlers(resolver)
            repo = SatelliteRepository(CONFIG_TABLE)

            import api.routes.list_regions as lr

            lr._repository = repo
            resolver.get("/settings/regions")(lr.list_regions)

            try:
                # Seed satellites directly into DynamoDB
                for idx, (region, account_id) in enumerate(satellite_specs):
                    _seed_satellite(region, account_id, satellite_id=f"sat-prop-{idx}")

                # Verify data is in DynamoDB via repo
                db_items = repo.list_satellites_by_tenant(TENANT_ID)
                assert len(db_items) == len(satellite_specs), (
                    f"DB has {len(db_items)} items, expected {len(satellite_specs)}"
                )

                # List all regions via the API
                list_event = _make_event("GET", "/settings/regions")
                list_result = _resolve_list(resolver, list_event)

                assert list_result["statusCode"] == 200
                items = list_result["body"]["data"]["items"]

                expected_count = len(satellite_specs) + 1
                assert len(items) == expected_count, (
                    f"Expected {expected_count} entries, got {len(items)}"
                )

                # Primary region is always first with type "primary"
                assert items[0]["type"] == "primary"
                assert items[0]["region"] == PRIMARY_REGION

                # Every seeded satellite must appear in the response
                response_tuples = {(entry["region"], entry["accountId"]) for entry in items[1:]}
                for region, account_id in satellite_specs:
                    assert (
                        region,
                        account_id,
                    ) in response_tuples, f"Satellite ({region}, {account_id}) missing from list"
            finally:
                lr._repository = None
