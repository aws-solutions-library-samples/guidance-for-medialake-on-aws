"""Harness for the Agents infra adapter tests.

Puts the agents Lambda's package roots on ``sys.path`` the way the runtime has
them (bare ``infra.*`` / ``domain.*`` imports), then provides moto-backed AWS:
the agents DynamoDB table with GSI1-GSI3 as the ISPEC defines, an S3 run store
bucket, an SQS queue and an EventBridge bus. Each domain's Lambda package puts a
top-level ``domain`` package on ``sys.path``, so this suite runs in its own
pytest process (the same constraint the unit suite documents).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

_BACKEND = Path(__file__).resolve().parents[3]
for _path in (str(_BACKEND / "src" / "agents" / "api"), str(_BACKEND / "src" / "agents")):
    if _path not in sys.path:
        sys.path.insert(0, _path)
_LAYER = _BACKEND.parent / "layers" / "shared-utilities" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")

AGENTS_TABLE = "test-agents-table"
TEAMS_TABLE = "test-teams-table"
RUN_STORE_BUCKET = "test-agent-runs"


def _evict_foreign_domain_modules() -> None:
    """Drop another domain's bare modules if a prior suite imported them."""
    try:
        import domain as domain_probe  # noqa: PLC0415
    except ImportError:
        return
    if "agents" not in str(getattr(domain_probe, "__file__", "")):
        for name in list(sys.modules):
            if name == "domain" or name.startswith(("domain.", "infra", "routes", "models")):
                del sys.modules[name]


@pytest.fixture(autouse=True)
def _agents_env(monkeypatch):
    _evict_foreign_domain_modules()
    monkeypatch.setenv("AGENTS_TABLE_NAME", AGENTS_TABLE)
    monkeypatch.setenv("TEAMS_TABLE_NAME", TEAMS_TABLE)
    monkeypatch.setenv("AGENT_RUN_STORE_BUCKET", RUN_STORE_BUCKET)
    monkeypatch.setenv("RECORD_RUN_CONTENT", "true")
    monkeypatch.delenv("SESSION_RETENTION_DAYS", raising=False)
    monkeypatch.delenv("FABRIC_DEFAULT_TENANT", raising=False)


def _create_agents_table(dynamodb):
    """The agents table with GSI1, GSI2 and the sparse GSI3 (ISPEC)."""
    return dynamodb.create_table(
        TableName=AGENTS_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI1PK", "AttributeType": "S"},
            {"AttributeName": "GSI1SK", "AttributeType": "S"},
            {"AttributeName": "GSI2PK", "AttributeType": "S"},
            {"AttributeName": "GSI2SK", "AttributeType": "S"},
            {"AttributeName": "GSI3PK", "AttributeType": "S"},
            {"AttributeName": "GSI3SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI1",
                "KeySchema": [
                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
            {
                "IndexName": "GSI2",
                "KeySchema": [
                    {"AttributeName": "GSI2PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI2SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
            # sparse run index: RUN#{runId} / RUN, INCLUDE projection.
            {
                "IndexName": "GSI3",
                "KeySchema": [
                    {"AttributeName": "GSI3PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI3SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _create_teams_table(dynamodb):
    return dynamodb.create_table(
        TableName=TEAMS_TABLE,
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


@pytest.fixture
def aws(_agents_env):
    """A moto session with the agents + teams tables, run-store bucket, queue, bus."""
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        agents_table = _create_agents_table(dynamodb)
        teams_table = _create_teams_table(dynamodb)
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=RUN_STORE_BUCKET)
        sqs = boto3.client("sqs", region_name="us-east-1")
        queue_url = sqs.create_queue(QueueName="test-run-archiver")["QueueUrl"]
        events = boto3.client("events", region_name="us-east-1")
        events.create_event_bus(Name="test-bus")
        yield {
            "dynamodb": dynamodb,
            "agents_table": agents_table,
            "teams_table": teams_table,
            "s3": s3,
            "sqs": sqs,
            "queue_url": queue_url,
            "events": events,
        }


class FixedClock:
    """A deterministic clock port (``now_iso`` and callable forms)."""

    def __init__(self, value: str = "2026-10-25T00:00:00Z") -> None:
        self._value = value

    def now_iso(self) -> str:
        return self._value

    def now(self) -> str:
        return self._value

    def __call__(self) -> str:
        return self._value
