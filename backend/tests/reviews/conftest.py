"""Shared test fixtures for reviews tests.

Mirrors the audit-domain conftest: puts ``backend/src/reviews`` on ``sys.path``
so the Lambda-style bare imports (``from domain.models import ...``,
``from infra.repositories import ...``) resolve, and provides a moto-backed
reviews table fixture matching the DataPlaneStack shape (PK/SK + GSI2 + GSI4 +
Streams-style attributes).
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

# ---------------------------------------------------------------------------
# sys.path — reviews domain/infra packaged as bare ``domain`` / ``infra``
# ---------------------------------------------------------------------------

_reviews_src = str(Path(__file__).resolve().parents[2] / "src" / "reviews")
if _reviews_src not in sys.path:
    sys.path.insert(0, _reviews_src)

# The API Lambda's bundle root — route modules use bare imports (``import deps``,
# ``import service``, ``import models``) resolved against ``api/`` at runtime.
_reviews_api_src = str(Path(__file__).resolve().parents[2] / "src" / "reviews" / "api")
if _reviews_api_src not in sys.path:
    sys.path.insert(0, _reviews_api_src)

_backend_src = str(Path(__file__).resolve().parents[2] / "src")
if _backend_src not in sys.path:
    sys.path.insert(0, _backend_src)


TABLE_NAME = "test-reviews"


@pytest.fixture
def lambda_ctx():
    """A minimal Lambda context for the Powertools logging middleware."""
    ctx = MagicMock()
    ctx.function_name = "test-reviews-worker"
    ctx.memory_limit_in_mb = 256
    ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:test"
    ctx.aws_request_id = "req-1"
    return ctx


@pytest.fixture
def reviews_table():
    """A moto-backed reviews table with the DataPlaneStack key schema.

    PK/SK base table, GSI2 (assignee) on GSI2PK/GSI2SK, GSI4 (asset) on
    GSI4PK/GSI4SK — matching ``infra.keys`` and the table construct.
    """
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=TABLE_NAME,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
                {"AttributeName": "GSI2PK", "AttributeType": "S"},
                {"AttributeName": "GSI2SK", "AttributeType": "S"},
                {"AttributeName": "GSI4PK", "AttributeType": "S"},
                {"AttributeName": "GSI4SK", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "GSI2",
                    "KeySchema": [
                        {"AttributeName": "GSI2PK", "KeyType": "HASH"},
                        {"AttributeName": "GSI2SK", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                },
                {
                    "IndexName": "GSI4",
                    "KeySchema": [
                        {"AttributeName": "GSI4PK", "KeyType": "HASH"},
                        {"AttributeName": "GSI4SK", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                },
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield ddb
