"""Shared test setup for the Prompt Service test suite.

The Prompt Service Lambda handlers run with ``backend/src/prompts`` (and
``.../prompts/api``) as code roots, so they use bare imports like
``from domain.services import PromptService`` and ``from models import ...``.
This conftest reproduces that layout at test time by inserting those source
directories at the front of ``sys.path`` so the bare names resolve to the
prompts source tree, and sets the fail-fast environment variables.

"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("PROMPTS_TABLE_NAME", "test-prompts-table")
os.environ.setdefault("PROMPT_EXECUTIONS_TABLE_NAME", "test-prompt-executions-table")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

_src = Path(__file__).resolve().parents[2] / "src"
_prompts_src = _src / "prompts"
_prompts_api = _prompts_src / "api"

for _p in (str(_src), str(_prompts_src), str(_prompts_api)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


import boto3  # noqa: E402
import pytest  # noqa: E402
from moto import mock_aws  # noqa: E402

TEST_TENANT_ID = "t-test"
TEST_USER_ID = "u-test"


def _create_prompts_table(ddb):
    return ddb.create_table(
        TableName=os.environ["PROMPTS_TABLE_NAME"],
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI1PK", "AttributeType": "S"},
            {"AttributeName": "GSI1SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI1",
                "KeySchema": [
                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _create_executions_table(ddb):
    return ddb.create_table(
        TableName=os.environ["PROMPT_EXECUTIONS_TABLE_NAME"],
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI1PK", "AttributeType": "S"},
            {"AttributeName": "GSI1SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI1",
                "KeySchema": [
                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def ddb_resource():
    """A mocked DynamoDB resource with the prompts + executions tables created."""
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_prompts_table(ddb)
        _create_executions_table(ddb)
        yield ddb
