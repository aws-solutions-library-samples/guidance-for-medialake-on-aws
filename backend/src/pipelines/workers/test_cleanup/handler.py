"""Test cleanup worker.

Runs on a 5-minute EventBridge schedule. Uses the Resource Groups Tagging
API to find Lambda functions, Step Functions state machines, and
EventBridge rules tagged ``mlake:test=true`` whose ``mlake:ttl`` has
elapsed, and deletes them using the provisioner role.

This Lambda is best-effort: any per-resource delete error is logged and
the scan continues. It emits a single CloudWatch metric per run
(``TestResourcesCleaned``).

"""

from __future__ import annotations

import os
import time
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# ---------------------------------------------------------------------------
# Environment variables
# ---------------------------------------------------------------------------

REGION = os.environ.get("AWS_REGION", "us-east-1")

# Tag keys used to identify and TTL-bound ephemeral test resources.
TEST_TAG_KEY = "mlake:test"
TTL_TAG_KEY = "mlake:ttl"


def _now_epoch() -> int:
    """Return the current time as seconds since the epoch."""
    return int(time.time())


def _get_tagging_client(override: Any = None) -> Any:
    """Return the Resource Groups Tagging API client."""
    if override is not None:
        return override
    return boto3.client("resourcegroupstaggingapi", region_name=REGION)


def _get_lambda_client(override: Any = None) -> Any:
    if override is not None:
        return override
    return boto3.client("lambda", region_name=REGION)


def _get_sfn_client(override: Any = None) -> Any:
    if override is not None:
        return override
    return boto3.client("stepfunctions", region_name=REGION)


def _get_events_client(override: Any = None) -> Any:
    if override is not None:
        return override
    return boto3.client("events", region_name=REGION)


def _extract_ttl(tags: list[dict[str, str]]) -> int | None:
    """Return the ``mlake:ttl`` tag value as an integer, or ``None``."""
    for tag in tags:
        if tag.get("Key") == TTL_TAG_KEY:
            try:
                return int(tag.get("Value", ""))
            except (TypeError, ValueError):
                return None
    return None


def _find_expired_resources(
    tagging_client: Any,
    resource_type_filters: list[str] | None = None,
) -> list[dict[str, Any]]:
    """List resources tagged ``mlake:test=true`` whose TTL has elapsed.

    Returns a list of ``{"arn": str, "ttl": int}`` dicts.
    """
    if resource_type_filters is None:
        resource_type_filters = [
            "lambda:function",
            "states:stateMachine",
            "events:rule",
        ]

    expired: list[dict[str, Any]] = []
    now = _now_epoch()

    paginator = tagging_client.get_paginator("get_resources")
    pages = paginator.paginate(
        TagFilters=[{"Key": TEST_TAG_KEY, "Values": ["true"]}],
        ResourceTypeFilters=resource_type_filters,
    )

    for page in pages:
        for mapping in page.get("ResourceTagMappingList", []):
            arn = mapping.get("ResourceARN", "")
            tags = mapping.get("Tags", [])
            ttl = _extract_ttl(tags)
            if ttl is None:
                # Without a TTL we conservatively skip — a missing TTL
                # means the caller forgot to set one, not that the
                # resource is safe to delete right now.
                continue
            if ttl >= now:
                continue
            expired.append({"arn": arn, "ttl": ttl})

    return expired


def _delete_lambda(lambda_client: Any, arn: str) -> None:
    """Delete a Lambda function by ARN, tolerating missing functions."""
    lambda_client.delete_function(FunctionName=arn)


def _delete_state_machine(sfn_client: Any, arn: str) -> None:
    """Delete a Step Functions state machine by ARN."""
    sfn_client.delete_state_machine(stateMachineArn=arn)


def _delete_events_rule(events_client: Any, arn: str) -> None:
    """Delete an EventBridge rule by ARN.

    EventBridge requires removing all targets before the rule itself
    can be deleted.
    """
    # Rule ARN shape: arn:aws:events:{region}:{account}:rule/{bus}/{name}
    # or arn:aws:events:{region}:{account}:rule/{name} (default bus).
    rule_segment = arn.split(":rule/", 1)[-1]
    if "/" in rule_segment:
        bus_name, rule_name = rule_segment.split("/", 1)
    else:
        bus_name, rule_name = "default", rule_segment

    # Remove targets first — EventBridge refuses to delete a rule with
    # targets attached.
    target_ids: list[str] = []
    paginator = events_client.get_paginator("list_targets_by_rule")
    for page in paginator.paginate(Rule=rule_name, EventBusName=bus_name):
        for target in page.get("Targets", []):
            target_ids.append(target["Id"])

    if target_ids:
        events_client.remove_targets(
            Rule=rule_name,
            EventBusName=bus_name,
            Ids=target_ids,
        )

    events_client.delete_rule(Name=rule_name, EventBusName=bus_name)


def _classify(arn: str) -> str:
    """Classify an ARN by AWS service for dispatch to the right deleter."""
    if ":lambda:" in arn and ":function:" in arn:
        return "lambda"
    if ":states:" in arn and ":stateMachine:" in arn:
        return "sfn"
    if ":events:" in arn and ":rule/" in arn:
        return "events"
    return "unknown"


def _delete_one(
    arn: str,
    *,
    lambda_client: Any,
    sfn_client: Any,
    events_client: Any,
) -> bool:
    """Dispatch a delete based on the ARN's service.

    Returns ``True`` when the resource was deleted (or was already gone),
    ``False`` when the delete raised an unexpected error.
    """
    kind = _classify(arn)
    try:
        if kind == "lambda":
            _delete_lambda(lambda_client, arn)
        elif kind == "sfn":
            _delete_state_machine(sfn_client, arn)
        elif kind == "events":
            _delete_events_rule(events_client, arn)
        else:
            logger.warning("Unknown resource type, skipping", extra={"arn": arn})
            return False
        return True
    except Exception as exc:  # noqa: BLE001 — best-effort cleanup
        err_name = type(exc).__name__
        # Any "already deleted" / "not found" error is treated as success.
        if err_name in {
            "ResourceNotFoundException",
            "NoSuchEntity",
            "StateMachineDoesNotExist",
            "ResourceNotFound",
        }:
            logger.info("Resource already deleted", extra={"arn": arn})
            return True
        logger.exception("Failed to delete test resource", extra={"arn": arn})
        return False


@background_middleware(logger, tracer, metrics)
def handler(
    event: dict[str, Any],  # noqa: ARG001 — scheduled event
    context: LambdaContext,  # noqa: ARG001
) -> dict[str, Any]:
    """Lambda entry point for the test cleanup worker."""
    tagging_client = _get_tagging_client()
    lambda_client = _get_lambda_client()
    sfn_client = _get_sfn_client()
    events_client = _get_events_client()

    expired = _find_expired_resources(tagging_client)
    logger.info("Test cleanup scan complete", extra={"candidates": len(expired)})

    deleted = 0
    failed = 0
    for entry in expired:
        ok = _delete_one(
            entry["arn"],
            lambda_client=lambda_client,
            sfn_client=sfn_client,
            events_client=events_client,
        )
        if ok:
            deleted += 1
        else:
            failed += 1

    metrics.add_metric(name="TestResourcesCleaned", unit=MetricUnit.Count, value=deleted)
    metrics.add_metric(name="TestResourcesCleanupFailed", unit=MetricUnit.Count, value=failed)

    return {
        "candidates": len(expired),
        "deleted": deleted,
        "failed": failed,
    }
