"""Business logic for the sync_to_agentcore worker.

Pure orchestration entry point; AgentCore SDK calls live in the infra adapter.

"""

from aws_lambda_powertools import Logger

logger = Logger()


def sync_agent_to_agentcore(event: dict) -> dict:
    """Sync an agent definition to AgentCore based on its lifecycle event.

    Args:
        event: EventBridge event with a ``detail-type`` of AgentCreated,
            AgentUpdated, or AgentDeleted.

    Returns:
        A small status dict for observability.
    """
    detail_type = event.get("detail-type", "")
    logger.info("Received agent lifecycle event", extra={"detail_type": detail_type})
    # Implementation wired in subsequent tasks (runtime_gateway provisioning).
    return {"status": "accepted", "detail_type": detail_type}
