"""C8 request shape: the TaskRunRequest the node sends validates against the contract.

contracts/agent-runtime/task-run-request.schema.json is the C8 body of
POST /agents/tasks. The node builds it from the Step Functions payload; this
test feeds a realistic payload through ``build_task_run_request`` and checks
the result against the schema, plus the fields C8 fixes beyond the schema.
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest
from handler import build_task_run_request, idempotency_key

_REPO = Path(__file__).resolve().parents[5]
_SCHEMA = json.loads(
    (_REPO / "contracts" / "agent-runtime" / "task-run-request.schema.json").read_text()
)

_EXEC_ARN = "arn:aws:states:us-east-1:123456789012:execution:m2-dev-pipeline-p1:exec-1"


def _payload(**config) -> dict:
    return {
        "taskToken": "token-abc",
        "context": {
            "tenant_id": "t1",
            "execution_id": "exec-1",
            "execution_arn": _EXEC_ARN,
            "instance_id": "node-7",
            "pipeline_id": "p1",
            "correlation_id": "corr-1",
            "data_bucket": "m2-dev-data",
            "config": {
                "agent_reference": "agent_123",
                "task_prompt": "Review {{asset}}",
                "tools_allowed": ["search_assets", "get_asset"],
                "timeout_seconds": 600,
                **config,
            },
            "variables": {"asset": "the clip"},
        },
        "input": {"upstream": {"title": "Clip"}},
    }


def test_request_validates_against_the_c8_schema():
    request = build_task_run_request(_payload())
    jsonschema.Draft202012Validator(_SCHEMA).validate(request)


def test_request_carries_the_c8_fields():
    request = build_task_run_request(_payload())
    assert request["taskToken"] == "token-abc"
    assert request["executionArn"] == _EXEC_ARN
    assert request["pipelineId"] == "p1"
    assert request["nodeRunId"] == "node-7"
    assert request["agentRef"] == {"agentId": "agent_123"}
    assert request["tenantId"] == "t1"
    assert request["taskInstructions"] == "Review the clip"
    assert request["toolsAllowed"] == ["search_assets", "get_asset"]
    assert request["timeoutSeconds"] == 600
    assert request["correlationId"] == "corr-1"
    assert request["dataBucket"] == "m2-dev-data"
    # Upstream content is a string, marked untrusted by the receiver (C8).
    assert isinstance(request["taskContent"], str)
    assert "Clip" in request["taskContent"]


def test_no_tools_configured_sends_an_empty_list():
    """toolsAllowed is required by C8; empty means the agent's own tools."""
    request = build_task_run_request(_payload(tools_allowed=[]))
    assert request["toolsAllowed"] == []
    jsonschema.Draft202012Validator(_SCHEMA).validate(request)


def test_default_timeout_is_300():
    payload = _payload()
    del payload["context"]["config"]["timeout_seconds"]
    assert build_task_run_request(payload)["timeoutSeconds"] == 300


def test_idempotency_key_is_todays_format_BR17_5():
    assert idempotency_key(_payload()) == "pipeline-exec-1-node-7"


@pytest.mark.parametrize("missing", ["agent_reference"])
def test_missing_agent_reference_is_refused(missing):
    payload = _payload()
    del payload["context"]["config"][missing]
    with pytest.raises(ValueError, match="agent_reference"):
        build_task_run_request(payload)


def test_missing_execution_arn_is_refused():
    """RunService checks the execution belongs to this deployment (C8 trust rule)."""
    payload = _payload()
    del payload["context"]["execution_arn"]
    with pytest.raises(ValueError, match="execution_arn"):
        build_task_run_request(payload)
