"""Media Lake LangGraph specialist: the AgentCore Runtime container entrypoint (1.0.0).

An IAM-inbound runtime (task, child and external-agent runs) on the Agent
Fabric run contract. AgentCore invokes ``POST /invocations`` with ``{ runId }``;
``task_run.handle`` does the run. Chat streams are routed to the JWT-inbound AG-UI
runtime and refused here.

Environment (set by the agents stack):
    API_ENDPOINT                      the agents REST API, for the C2 routes (SigV4).
    AGENTS_RUNTIME_CLIENT_ID          the machine client (C2 context token).
    AGENTS_RUNTIME_CLIENT_SECRET_ARN  its secret's ARN (read into memory only).
    AGENTS_TOKEN_URL                  the Cognito token endpoint.
    AGENTS_RUNTIME_TOKEN_SCOPE        the machine client's scope.
    RUN_STORE_BUCKET                  large event payloads, under agent-runs/{tenant}/{run}/.
    RECORD_RUN_CONTENT                ``false`` keeps digests only.
"""

from __future__ import annotations

import logging
import os
from typing import Any

import runtime_io
import task_run
from bedrock_agentcore import BedrockAgentCoreApp

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = BedrockAgentCoreApp()
MACHINE_TOKENS = runtime_io.MachineTokenSource()
_S3: Any = None


def _s3():
    global _S3
    if _S3 is None:
        import boto3

        _S3 = boto3.client("s3", region_name=runtime_io.REGION)
    return _S3


def offload_for(context: dict[str, Any]):
    """Write a large event payload under the run's own prefix."""
    bucket = os.environ.get("RUN_STORE_BUCKET", "")
    tenant_id = context.get("tenantId") or ""
    if not bucket or not tenant_id:
        return None
    counter = {"n": 0}

    def _offload(body: bytes) -> str:
        if os.environ.get("RECORD_RUN_CONTENT", "true").lower() != "true":
            return ""  # not recorded: the event keeps its digest and no body
        counter["n"] += 1
        key = f"agent-runs/{tenant_id}/{context['runId']}/events/{counter['n']}.json"
        _s3().put_object(Bucket=bucket, Key=key, Body=body, ContentType="application/json")
        return key

    return _offload


@app.entrypoint
def invoke(payload: dict[str, Any], context=None):  # noqa: ARG001 — AgentCore passes it
    """One run. A chat (AG-UI) input is not served by this runtime."""
    run_id = str((payload or {}).get("runId") or "")
    if (payload or {}).get("messages") is not None:
        return {"type": "error", "error_code": "CHAT_NOT_SERVED", "runId": run_id}
    return task_run.handle(
        payload or {},
        transport=runtime_io.SigV4Transport(),
        token=MACHINE_TOKENS.token,
        model=task_run.bedrock_converse,
        offload_for=offload_for,
    )


if __name__ == "__main__":
    app.run()
