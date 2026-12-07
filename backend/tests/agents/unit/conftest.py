"""Local unit-test harness for the Agents API — skills additions.

Mirrors the templates api conftest in miniature: real handler, moto DynamoDB,
Cognito-shaped claims. Run this suite **separately** from ``tests/templates``
(and the other domain suites): each domain's Lambda package puts a top-level
``domain`` package on ``sys.path``, so two domains cannot share one pytest
process — the same constraint the auth/templates split already documents.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

_BACKEND = Path(__file__).resolve().parents[3]
for path in (str(_BACKEND / "src" / "agents" / "api"), str(_BACKEND / "src" / "agents")):
    if path not in sys.path:
        sys.path.insert(0, path)
_LAYER = _BACKEND.parent / "layers" / "shared-utilities" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))

# Shared test helpers beside the tests (c1_schemas, runs_fakes) import by bare name.
_UNIT_DIR = os.path.dirname(os.path.abspath(__file__))
if _UNIT_DIR not in sys.path:
    sys.path.insert(0, _UNIT_DIR)

os.environ.setdefault("AGENTS_TABLE_NAME", "test-agents-table")
os.environ.setdefault("POWERTOOLS_TRACE_DISABLED", "1")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "test")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "agents")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")

TABLE = os.environ["AGENTS_TABLE_NAME"]


def _evict_foreign_domain_modules() -> None:
    """Drop another domain's bare modules if a prior suite imported them."""
    import domain as domain_probe  # noqa: PLC0415

    if "agents" not in str(getattr(domain_probe, "__file__", "")):
        for name in list(sys.modules):
            if name == "domain" or name.startswith(("domain.", "infra", "routes", "models")):
                del sys.modules[name]


@pytest.fixture(scope="session")
def _handler_module():
    _evict_foreign_domain_modules()
    import handler as agents_handler  # noqa: PLC0415

    return agents_handler


@pytest.fixture
def agents_backend():
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        dynamodb.create_table(
            TableName=TABLE,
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
            # GSI2 is the agent-scoped index the real table carries; INV# and
            # COSTFACT# items both project onto it so per-agent reads are a query
            # rather than a scan.
            GlobalSecondaryIndexes=[
                # GSI1 carries user-scoped sessions AND the tenant-wide invocation
                # timeline (GSI1PK=TENANT#{t}#INV). The harness declared only GSI2,
                # so a route reading the timeline failed here with "Invalid index"
                # while working against the real table — the harness has to mirror
                # the deployed key schema or it hides exactly this class of bug.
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
                # The sparse run lookup; RunService finds a run by id here.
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
        yield dynamodb.Table(TABLE)


@pytest.fixture
def lambda_context():
    ctx = MagicMock()
    ctx.function_name = "test"
    ctx.memory_limit_in_mb = 256
    ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:test"
    ctx.aws_request_id = "req-1"
    return ctx


def make_claims(*, tenant="t-1", user="u-1", permissions="", groups=""):
    return {
        "sub": user,
        "custom:tenant_id": tenant,
        "custom:permissions": permissions,
        # Teams ride custom:teams (Cognito groups are never read).
        "custom:teams": groups,
    }


@pytest.fixture
def claims():
    return make_claims


@pytest.fixture
def invoke(_handler_module, lambda_context):
    def _invoke(method, path, *, claims=None, body=None, query=None, headers=None):
        parts = path.strip("/").split("/")
        path_params = None
        if len(parts) == 3 and parts[:2] == ["agents", "skills"]:
            path_params = {"skill_id": parts[2]}
        elif len(parts) == 3 and parts[0] == "agents":
            # /agents/{agent_id}/{sub} — cost-facts, cost, invocations, ...
            path_params = {"agent_id": parts[1]}
        elif len(parts) == 2 and parts[0] == "agents":
            path_params = {"agent_id": parts[1]}
        event = {
            "httpMethod": method,
            "path": path,
            "resource": path,
            "pathParameters": path_params,
            "queryStringParameters": query,
            "headers": {"Content-Type": "application/json", **(headers or {})},
            "body": json.dumps(body) if body is not None else None,
            "isBase64Encoded": False,
            "requestContext": {
                "stage": "v1",
                "requestId": "test-request-id",
                "identity": {"sourceIp": "127.0.0.1"},
                "httpMethod": method,
                "path": path,
                "resourcePath": path,
                "authorizer": {"claims": claims or make_claims()},
            },
            "stageVariables": None,
        }
        resp = _handler_module.handler(event, lambda_context)
        parsed = json.loads(resp["body"]) if resp.get("body") else {}
        return {"statusCode": resp["statusCode"], "body": parsed}

    return _invoke
