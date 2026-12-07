"""RuntimeGateway.invoke_runtime test: live qualifier, {runId}.

Uses a botocore ``Stubber`` for the AgentCore ``bedrock-agentcore`` client so no
real call is made, and asserts the exact call shape (Q2 A): the ``live``
qualifier and the payload ``{ runId }`` and nothing else.
"""

from __future__ import annotations

import json

import boto3
import infra.runtime_gateway as rg  # noqa: E402
import pytest
from botocore.stub import Stubber


def test_invoke_payload_is_run_id_only():
    assert rg.RuntimeGateway.invoke_payload("run-9") == {"runId": "run-9"}
    with pytest.raises(ValueError):
        rg.RuntimeGateway.invoke_payload("")


def test_invoke_targets_live_payload_runid_C8():
    client = boto3.client("bedrock-agentcore", region_name="us-east-1")
    stubber = Stubber(client)
    expected_params = {
        "agentRuntimeArn": "arn:aws:bedrock-agentcore:us-east-1:111122223333:runtime/wf",
        "qualifier": "live",
        "runtimeSessionId": "s" * 40,
        "payload": json.dumps({"runId": "run-9"}).encode("utf-8"),
    }
    stubber.add_response(
        "invoke_agent_runtime",
        {"statusCode": 200, "contentType": "application/json"},
        expected_params,
    )

    gateway = rg.RuntimeGateway(region="us-east-1")
    with stubber:
        result = gateway.invoke_runtime(
            runtime_arn="arn:aws:bedrock-agentcore:us-east-1:111122223333:runtime/wf",
            runtime_session_id="s" * 40,
            run_id="run-9",
            client=client,
        )
    assert result["statusCode"] == 200
    # The default qualifier is the 'live' endpoint.
    assert rg.LIVE_QUALIFIER == "live"
