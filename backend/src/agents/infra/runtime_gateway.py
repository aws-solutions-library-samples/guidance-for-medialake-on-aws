"""AgentCore Runtime adapter for the Agents Service.

Invokes a runtime's ``live`` endpoint with ``{ runId }`` and builds
the AgentCore Memory namespaces.

"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger

logger = Logger(child=True)

_MEMORY_ID_ENV = "INTERFACE_AGENT_MEMORY_ID"
_INTERFACE_RUNTIME_ARN_ENV = "INTERFACE_AGENT_RUNTIME_ARN"
_REGION_ENV = "AWS_REGION"

# Minimum length AgentCore requires for a runtime session id (>= 33 chars).
MIN_RUNTIME_SESSION_ID_LENGTH = 33

# invoke_runtime: the agent-task node invokes the IAM-inbound runtime
# on the ``live`` qualifier with the payload ``{ runId }`` only. Everything else
# (task text, grant, tenant, actor) comes from the context fetch; taskToken,
# tenantId and instructions are no longer sent to the runtime.
#
LIVE_QUALIFIER = "live"


class RuntimeGateway:
    """Adapter over the Bedrock AgentCore control + runtime APIs."""

    def __init__(
        self,
        memory_id: str | None = None,
        interface_runtime_arn: str | None = None,
        region: str | None = None,
    ) -> None:
        self._memory_id = memory_id or os.environ.get(_MEMORY_ID_ENV, "")
        self._interface_runtime_arn = interface_runtime_arn or os.environ.get(
            _INTERFACE_RUNTIME_ARN_ENV, ""
        )
        self._region = region or os.environ.get(_REGION_ENV, "us-east-1")

    # ------------------------------------------------------------------
    # invoke_runtime — agent-task node -> IAM-inbound runtime
    # ------------------------------------------------------------------

    @staticmethod
    def invoke_payload(run_id: str) -> dict[str, str]:
        """The runtime payload: ``{ runId }`` and nothing else.

        Everything else — task text, grant, tenant, actor — comes from the run-contract
        context fetch, so taskToken, tenantId and instructions are never sent.
        """
        if not run_id:
            raise ValueError("invoke_runtime needs a runId")
        return {"runId": run_id}

    def invoke_runtime(
        self,
        *,
        runtime_arn: str,
        runtime_session_id: str,
        run_id: str,
        qualifier: str = LIVE_QUALIFIER,
        client: Any = None,
    ) -> dict[str, Any]:
        """Invoke the IAM-inbound runtime for a task run (``invoke_runtime``).

        Targets the ``live`` qualifier with the payload ``{ runId }``,
        signed with the node role. The client is injectable for tests (botocore
        ``Stubber``); otherwise a ``bedrock-agentcore`` client is created.
        """
        import json

        agentcore = client
        if agentcore is None:
            import boto3

            agentcore = boto3.client("bedrock-agentcore", region_name=self._region)
        return agentcore.invoke_agent_runtime(
            agentRuntimeArn=runtime_arn,
            qualifier=qualifier,
            runtimeSessionId=runtime_session_id,
            payload=json.dumps(self.invoke_payload(run_id)).encode("utf-8"),
        )

    # ------------------------------------------------------------------
    # Memory namespace (tenant-first, one helper)
    # ------------------------------------------------------------------

    @staticmethod
    def memory_namespace(tenant_id: str, agent_id: str, strategy: str, user_id: str) -> str:
        """Build the hierarchical memory namespace for tenant/user isolation.

        Every namespace/actor composite leads with tenant:
        /medialake/{tenant_id}/{agent_id}/{strategy}/{user_id}/
        """
        return f"/medialake/{tenant_id}/{agent_id}/{strategy}/{user_id}/"

    @staticmethod
    def memory_actor_id(tenant_id: str, user_id: str) -> str:
        """Build the actor_id for AgentCore Memory.

        actor_id = TENANT#{t}#USER#{u}
        """
        return f"TENANT#{tenant_id}#USER#{user_id}"

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def memory_id(self) -> str:
        """The AgentCore Memory resource ID."""
        return self._memory_id

    @property
    def interface_runtime_arn(self) -> str:
        """The Interface Agent Runtime ARN."""
        return self._interface_runtime_arn
