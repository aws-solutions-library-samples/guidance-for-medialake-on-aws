"""Guard: a node's output reaches the next step through S3, never the Lambda response.

The compiled state machine (``backend/tests/pipelines/infra/test_s3_only_step_io.py``)
selects only control keys from a node's result. This pins the other half: whatever a
handler returns — however large — is written to ``nodes/{instance_id}/output.json``,
and the response Step Functions sees holds only the reference and control scalars.
"""

from __future__ import annotations

import json
from typing import Any

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler

from .conftest import DATA_BUCKET, INSTANCE_ID

#: What a Lambda response may carry (the compiled ResultSelectors read these).
RESPONSE_KEYS = {"payload_uri", "status", "correlation_id", "routed_to"}


def test_a_large_output_goes_to_s3_and_only_its_reference_comes_back(
    s3_client: Any, base_event: dict[str, Any], execution_prefix: str, lambda_context
) -> None:
    big = {"rows": [{"i": i, "text": "x" * 200} for i in range(2000)]}  # ~450 KB

    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
        return NodeOutput(data=big, routing_key="done")

    response = execute(base_event, lambda_context)
    assert set(response) <= RESPONSE_KEYS, set(response) - RESPONSE_KEYS
    assert len(json.dumps(response)) < 2048
    key = f"{execution_prefix}nodes/{INSTANCE_ID}/output.json"
    assert response["payload_uri"] == f"s3://{DATA_BUCKET}/{key}"
    stored = json.loads(s3_client.get_object(Bucket=DATA_BUCKET, Key=key)["Body"].read())
    assert stored["data"] == big


def test_a_plain_dict_return_is_handled_the_same_way(
    s3_client: Any, base_event: dict[str, Any], lambda_context
) -> None:
    @node_handler
    def execute(ctx: NodeContext, inputs: NodeInput) -> dict:
        return {"secret_sauce": "y" * 10_000}

    response = execute(base_event, lambda_context)
    assert set(response) <= RESPONSE_KEYS
    assert "secret_sauce" not in json.dumps(response)
