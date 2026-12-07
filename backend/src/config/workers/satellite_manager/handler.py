"""Satellite Region Manager — routes to provision/decommission/sync handlers.

Entry point for the Satellite Region Manager Lambda. Routes based on the
``action`` field in the Step Functions input.
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger

logger = Logger()


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Route satellite management actions to the appropriate handler.

    Expected event shape from Step Functions::

        {
            "action": "PROVISION" | "DECOMMISSION" | "SYNC" | "MODEL_RUNTIME",
            ...action-specific fields...
        }

    Falls back to provision.handler for backwards compatibility when
    ``action`` is not specified.
    """
    action = event.get("action", "PROVISION").upper()
    logger.info("Satellite manager invoked with action=%s", action)

    if action == "PROVISION":
        from provision import handler as provision_handler

        return provision_handler(event, context)

    if action == "DECOMMISSION":
        from decommission import handler as decommission_handler

        return decommission_handler(event, context)

    if action == "MODEL_RUNTIME":
        # Deploy or update a runtime-model location's foundation.
        from model_runtime import handler as model_runtime_handler

        return model_runtime_handler(event, context)

    if action == "SYNC":
        # Sync is handled by dedicated layer/artifact sync workers,
        # but can also be triggered through the state machine.
        from provision import handler as provision_handler

        return provision_handler(event, context)

    raise ValueError(f"Unknown satellite manager action: {action}")
