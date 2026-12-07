"""Custom resource tags for runtime-provisioned AWS resources.

Users can define a key/value ``tags`` map in the infrastructure config
(``base-config.json`` or the per-environment override). CDK applies those
tags to every stack at synth time; for resources created at RUNTIME by
provisioners (pipeline node Lambdas, Step Functions state machines,
connector SQS queues, EventBridge rules, IAM roles, ...), the tags are
delivered to every Lambda as a JSON-encoded environment variable
(``MEDIALAKE_CUSTOM_TAGS``, injected by ``infra/app.py``) and merged into
the boto3 ``Tags`` parameters by this module.

S3 objects are intentionally never tagged.

Usage:
    from shared_utilities.custom_tags import merge_custom_tags

    tags = merge_custom_tags({"PipelineId": pipeline_id, "ManagedBy": "PipelineProvisioner"})
    lambda_client.create_function(..., Tags=tags)
    sfn.create_state_machine(..., tags=[{"key": k, "value": v} for k, v in tags.items()])
"""

from __future__ import annotations

import json
import os

from aws_lambda_powertools import Logger

__all__ = ["CUSTOM_TAGS_ENV_VAR", "get_custom_resource_tags", "merge_custom_tags"]

logger = Logger(child=True)

#: Environment variable carrying the JSON-encoded custom tags dict.
#: Must match ``EnvVars.CUSTOM_RESOURCE_TAGS`` in ``infra/constants``.
CUSTOM_TAGS_ENV_VAR = "MEDIALAKE_CUSTOM_TAGS"


def get_custom_resource_tags() -> dict[str, str]:
    """Return the user-configured custom resource tags for this deployment.

    Reads the JSON-encoded dict from the ``MEDIALAKE_CUSTOM_TAGS`` environment
    variable. Returns an empty dict when the variable is absent, empty, or
    malformed (malformed values are logged and ignored so a bad tag config can
    never break provisioning).
    """
    raw = os.environ.get(CUSTOM_TAGS_ENV_VAR, "")
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning(
            "Ignoring malformed custom tags environment variable",
            extra={"env_var": CUSTOM_TAGS_ENV_VAR},
        )
        return {}
    if not isinstance(parsed, dict):
        logger.warning(
            "Ignoring custom tags environment variable: expected a JSON object",
            extra={"env_var": CUSTOM_TAGS_ENV_VAR},
        )
        return {}
    return {str(key): str(value) for key, value in parsed.items()}


def merge_custom_tags(tags: dict[str, str]) -> dict[str, str]:
    """Merge system tags over the user-configured custom tags.

    System tags (``tags``) always win on key collisions so user config can
    never override identifiers like ``PipelineId`` or ``ManagedBy`` that
    downstream tooling (cost attribution, cleanup sweepers) depends on.

    Args:
        tags: System tags for the resource being created.

    Returns:
        A new dict: custom tags first, overlaid by the system tags.
    """
    return {**get_custom_resource_tags(), **tags}
