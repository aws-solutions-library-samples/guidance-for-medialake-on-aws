"""Contract tests for POST /agents/tasks (plan).

Offline, the task request and answer shapes are checked against the shared
contract schemas, with a request the agent-task node 2.0.0 would send.

Live, against a deployed environment, the route is AWS_IAM: a Cognito user
token is refused before the handler, and so is an unsigned call. The positive
path needs the per-pipeline node role, so it is exercised by the agent-task
node in a pipeline run (live check), not here.

Deployment inputs come from environment variables, never the repository:

  AGENTS_API_BASE    API base URL including /v1
  COGNITO_CLIENT_ID  Cognito app client id
  TEST_USER          Cognito test user
  TEST_PASS          Cognito test user password
  AWS_PROFILE        optional
  AWS_REGION         optional (default us-east-1)

The live tests skip when any required variable is missing.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import jsonschema
import pytest

_CONTRACTS = Path(__file__).resolve().parents[4] / "contracts" / "agent-runtime"
_REQUEST_SCHEMA = json.loads((_CONTRACTS / "task-run-request.schema.json").read_text())
_START_SCHEMA = json.loads((_CONTRACTS / "task-run-start.schema.json").read_text())

#: A request as the agent-task node 2.0.0 builds it.
TASK_RUN_REQUEST = {
    "taskToken": "AQCEAAAAKgAAAAMAAAAA-example",
    "executionArn": "arn:aws:states:us-east-1:123456789012:execution:m2-dev-pipeline-p1:exec-1",
    "pipelineId": "p1",
    "nodeRunId": "n_agent",
    "agentRef": {"agentId": "agent_123"},
    "tenantId": "t1",
    "triggeredBy": None,
    "taskInstructions": "Review the clip and return a verdict.",
    "taskContent": '{"title": "Clip"}',
    "toolsAllowed": [],
    "timeoutSeconds": 300,
    "correlationId": "corr-1",
    "dataBucket": "m2-dev-data",
}

TASK_RUN_START = {
    "runId": "run_01",
    "status": "starting",
    "runtimeArn": "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/m2_dev_workflow_agent",
    "qualifier": "live",
    "runtimeSessionId": "run_01-session-000000000000000000000",
}


def test_the_node_request_validates_against_c8():
    jsonschema.Draft202012Validator(_REQUEST_SCHEMA).validate(TASK_RUN_REQUEST)


@pytest.mark.parametrize("field", _REQUEST_SCHEMA["required"])
def test_each_required_request_field_is_enforced(field):
    body = {k: v for k, v in TASK_RUN_REQUEST.items() if k != field}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.Draft202012Validator(_REQUEST_SCHEMA).validate(body)


def test_the_answer_validates_against_c8():
    jsonschema.Draft202012Validator(_START_SCHEMA).validate(TASK_RUN_START)
    awaiting = {**TASK_RUN_START, "status": "awaiting-approval", "approvalActionId": "act_1"}
    jsonschema.Draft202012Validator(_START_SCHEMA).validate(awaiting)


def test_an_unknown_start_status_is_refused():
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.Draft202012Validator(_START_SCHEMA).validate(
            {**TASK_RUN_START, "status": "running"}
        )


# ---------------------------------------------------------------- live (opt-in)

API_BASE = os.environ.get("AGENTS_API_BASE", "")
AWS_PROFILE = os.environ.get("AWS_PROFILE") or None
AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")
COGNITO_CLIENT_ID = os.environ.get("COGNITO_CLIENT_ID", "")
TEST_USER = os.environ.get("TEST_USER", "")
TEST_PASS = os.environ.get("TEST_PASS", "")

_MISSING = [
    name
    for name, value in (
        ("AGENTS_API_BASE", API_BASE),
        ("COGNITO_CLIENT_ID", COGNITO_CLIENT_ID),
        ("TEST_USER", TEST_USER),
        ("TEST_PASS", TEST_PASS),
    )
    if not value
]
live = pytest.mark.skipif(
    bool(_MISSING), reason="needs a deployed environment; missing: " + ", ".join(_MISSING)
)


@pytest.fixture(scope="module")
def user_token():
    import boto3

    client = boto3.Session(profile_name=AWS_PROFILE, region_name=AWS_REGION).client("cognito-idp")
    answer = client.initiate_auth(
        AuthFlow="USER_PASSWORD_AUTH",
        ClientId=COGNITO_CLIENT_ID,
        AuthParameters={"USERNAME": TEST_USER, "PASSWORD": TEST_PASS},
    )
    return answer["AuthenticationResult"]["AccessToken"]


@live
def test_a_user_token_is_refused_on_the_aws_iam_route(user_token):
    import requests

    response = requests.post(
        f"{API_BASE}/agents/tasks",
        json=TASK_RUN_REQUEST,
        headers={
            "Authorization": f"Bearer {user_token}",
            "Idempotency-Key": "pipeline-exec-1-n_agent",
        },
        timeout=30,
    )
    assert response.status_code == 403


@live
def test_an_unsigned_call_is_refused():
    import requests

    response = requests.post(f"{API_BASE}/agents/tasks", json=TASK_RUN_REQUEST, timeout=30)
    assert response.status_code in (401, 403)
