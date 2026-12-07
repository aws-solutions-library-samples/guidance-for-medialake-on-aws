"""CloudWatch Log Group Cleanup Lambda for Pre-Deployment Validation.

This Lambda function lists and deletes CloudWatch Log Groups that match
the resource naming pattern, preventing deployment conflicts.

"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import boto3
from botocore.exceptions import ClientError

if TYPE_CHECKING:
    from mypy_boto3_logs import CloudWatchLogsClient

# Configure logging
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


@dataclass
class CleanupResult:
    """Result of the log group cleanup operation.

    Attributes:
        status: Overall status ("success" or "partial_failure")
        deleted_count: Number of successfully deleted log groups
        failed_count: Number of failed deletions
        deleted_log_groups: List of successfully deleted log group names
        failed_log_groups: List of failed deletions with error details
    """

    status: str = "success"
    deleted_count: int = 0
    failed_count: int = 0
    deleted_log_groups: list[str] = field(default_factory=list)
    failed_log_groups: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict:
        """Convert to dictionary for Lambda response."""
        return {
            "status": self.status,
            "deleted_count": self.deleted_count,
            "failed_count": self.failed_count,
            "deleted_log_groups": self.deleted_log_groups,
            "failed_log_groups": self.failed_log_groups,
        }


def get_log_group_patterns() -> list[str]:
    """Construct log group patterns from environment variables.

    Returns patterns that combine the AWS service log-group prefixes
    (``/aws/lambda/``, ``/aws/vendedlogs/states/``, ``/aws/states/``; no
    bare prefix) with both the short prefix (e.g.
    ``<resource-prefix>-<environment>``) and the long prefix, plus the
    legacy ``/aws/lambda/cb-trigger-`` pattern.

    Returns:
        List of log group pattern prefixes to search

    Raises:
        ValueError: If required environment variables are missing
    """
    resource_prefix = os.environ.get("RESOURCE_PREFIX")
    long_prefix = os.environ.get("LONG_PREFIX")
    environment = os.environ.get("ENVIRONMENT")

    if not resource_prefix:
        raise ValueError("RESOURCE_PREFIX environment variable is required")
    if not environment:
        raise ValueError("ENVIRONMENT environment variable is required")

    # Standard CloudWatch Log Group prefixes where orphaned logs live.
    # IMPORTANT: We only target log groups under well-known AWS service
    # prefixes. We do NOT include a bare "" prefix because that would
    # match CDK-generated log group names (e.g.,
    # "<prefix>-dev-PipelineNodeBuildStack-PipelineNodeBuild...") that belong
    # to active stacks and must not be deleted.
    log_group_prefixes = [
        "/aws/lambda/",
        "/aws/vendedlogs/states/",
        "/aws/states/",
    ]

    base_patterns = [f"{resource_prefix}-{environment}"]

    # Add long prefix pattern if different from short prefix
    if long_prefix and long_prefix != resource_prefix:
        base_patterns.append(f"{long_prefix}-{environment}")

    # Combine each base pattern with each log group prefix
    patterns = []
    for prefix in log_group_prefixes:
        for base in base_patterns:
            patterns.append(f"{prefix}{base}")

    # LEGACY: CodeBuildTrigger Lambdas were previously named with a
    # "cb-trigger-" segment BEFORE the resource prefix (e.g.,
    # /aws/lambda/cb-trigger-<prefix>-layer-...). Current trigger Lambdas are
    # named "{project_name}-cb-trigger" and already match the standard
    # {prefix}{resource_prefix}-{env} patterns above. This extra pattern only
    # sweeps orphaned log groups left behind by pre-rename deployments and
    # rollbacks (explicit names cause AlreadyExists on the next CREATE).
    for base in base_patterns:
        patterns.append(f"/aws/lambda/cb-trigger-{base}")

    return patterns


def list_matching_log_groups(
    client: CloudWatchLogsClient,
    pattern: str,
) -> list[str]:
    """List all CloudWatch Log Groups matching the pattern.

    Uses pagination to handle large numbers of log groups.

    Args:
        client: CloudWatch Logs client
        pattern: Log group name prefix to match

    Returns:
        List of matching log group names
    """
    log_groups: list[str] = []
    paginator = client.get_paginator("describe_log_groups")

    # Search for log groups with the pattern prefix
    for page in paginator.paginate(logGroupNamePrefix=pattern):
        for log_group in page.get("logGroups", []):
            log_group_name = log_group.get("logGroupName")
            if log_group_name:
                log_groups.append(log_group_name)

    return log_groups


def delete_log_group(
    client: CloudWatchLogsClient,
    log_group_name: str,
) -> tuple[bool, str | None]:
    """Delete a single CloudWatch Log Group.

    Args:
        client: CloudWatch Logs client
        log_group_name: Name of the log group to delete

    Returns:
        Tuple of (success: bool, error_message: str | None)
    """
    try:
        client.delete_log_group(logGroupName=log_group_name)
        return True, None
    except ClientError as e:
        error_code = e.response.get("Error", {}).get("Code", "Unknown")
        error_message = e.response.get("Error", {}).get("Message", str(e))
        return False, f"{error_code}: {error_message}"
    except Exception as e:
        return False, str(e)


def is_runtime_provisioned(log_group_name: str) -> bool:
    """Return True for a log group owned by the pipeline runtime provisioner.

    Per-pipeline node/trigger Lambdas and per-pipeline Step Functions log groups
    are created by the Deploy Lambda AFTER a deployment, not by CloudFormation.
    They therefore hold live tenant execution history, and — the reason this
    cleanup exists at all — they can never be the source of an ``AlreadyExists``
    conflict on a CloudFormation CREATE, because no CloudFormation resource ever
    declares those names.

    Deleting them would silently destroy exactly the per-step logs, outputs and
    Step Functions history the execution-detail and replay surfaces read, on
    every single deployment. It would also drop the subscription filter that
    feeds the step-lifecycle ingest.

    Discrimination is by the ``-pipe-`` / ``-pipe/`` infix: the runtime
    provisioner names its resources ``{prefix}-{env}-pipe-…`` while every
    CDK-declared pipeline Lambda is ``{prefix}-{env}-pipeline…``. That is the
    same convention the step-logs IAM scoping relies on.
    """
    resource_prefix = os.environ.get("RESOURCE_PREFIX", "")
    environment = os.environ.get("ENVIRONMENT", "")
    if not resource_prefix or not environment:
        return False
    base = f"{resource_prefix}-{environment}-pipe"
    return log_group_name.startswith(
        (
            # Per-pipeline node and trigger Lambdas.
            f"/aws/lambda/{base}-",
            # Per-pipeline Step Functions vended execution history.
            f"/aws/vendedlogs/states/{base}/",
        )
    )


def should_preserve(log_group_name: str) -> tuple[bool, str]:
    """Return ``(preserve, reason)`` for one candidate log group."""
    # The validation stack creates these and CloudFormation owns them; deleting
    # them mid-deploy tears down the deployment running this very Lambda.
    if "-validation" in log_group_name:
        return True, "validation-stack-owned"
    if is_runtime_provisioned(log_group_name):
        return True, "runtime-provisioned pipeline logs"
    return False, ""


def cleanup_log_groups(pattern: str) -> CleanupResult:
    """Clean up all orphaned log groups matching the pattern.

    Two families are preserved (see :func:`should_preserve`):

    * The pre-deployment validation stack's own log groups (anything containing
      ``-validation``) — deleting those mid-deployment causes a cascading
      UPDATE_FAILED rollback on the stack running this Lambda.
    * Runtime-provisioned per-pipeline log groups — they carry live tenant
      execution history and can never cause the CREATE conflict this cleanup
      exists to prevent.

    Args:
        pattern: Log group name prefix to match

    Returns:
        CleanupResult with summary of operations
    """
    result = CleanupResult()
    client: CloudWatchLogsClient = boto3.client("logs")

    # List all matching log groups
    logger.info(f"Searching for log groups with prefix: {pattern}")
    log_groups = list_matching_log_groups(client, pattern)

    if not log_groups:
        logger.info("No matching log groups found")
        return result

    preserved: list[str] = []
    deletable: list[str] = []
    for log_group in log_groups:
        preserve, reason = should_preserve(log_group)
        if preserve:
            preserved.append(f"{log_group} ({reason})")
        else:
            deletable.append(log_group)
    if preserved:
        logger.info(f"Preserving {len(preserved)} log groups: {preserved}")
    log_groups = deletable

    if not log_groups:
        logger.info("No matching log groups remain after exclusions")
        return result

    logger.info(f"Found {len(log_groups)} log groups to delete: {log_groups}")

    # Delete each log group
    for log_group_name in log_groups:
        logger.info(f"Deleting log group: {log_group_name}")
        success, error = delete_log_group(client, log_group_name)

        if success:
            logger.info(f"Successfully deleted: {log_group_name}")
            result.deleted_count += 1
            result.deleted_log_groups.append(log_group_name)
        else:
            logger.error(f"Failed to delete {log_group_name}: {error}")
            result.failed_count += 1
            result.failed_log_groups.append(
                {
                    "name": log_group_name,
                    "error": error or "Unknown error",
                }
            )

    # Set status based on results
    if result.failed_count > 0:
        result.status = "partial_failure"

    return result


def handler(event: dict, context) -> dict:  # noqa: ARG001
    """Lambda handler for log group cleanup.

    This handler is invoked by the Step Function to clean up
    CloudWatch Log Groups before deployment.

    Args:
        event: Step Function input event
        context: Lambda context

    Returns:
        Cleanup result dictionary
    """
    # Not the event itself: a CloudFormation event's ResponseURL is a presigned URL.
    logger.info(
        "Cleanup Lambda invoked",
        extra={
            "request_type": event.get("RequestType"),
            "logical_id": event.get("LogicalResourceId"),
        },
    )

    try:
        # Get the log group patterns (short and long prefix)
        patterns = get_log_group_patterns()
        logger.info(f"Using log group patterns: {patterns}")

        # Perform cleanup for each pattern
        combined_result = CleanupResult()
        for pattern in patterns:
            result = cleanup_log_groups(pattern)
            combined_result.deleted_count += result.deleted_count
            combined_result.failed_count += result.failed_count
            combined_result.deleted_log_groups.extend(result.deleted_log_groups)
            combined_result.failed_log_groups.extend(result.failed_log_groups)

        if combined_result.failed_count > 0:
            combined_result.status = "partial_failure"

        logger.info(
            f"Cleanup complete: {combined_result.deleted_count} deleted, {combined_result.failed_count} failed"
        )

        return combined_result.to_dict()

    except Exception as e:
        logger.error(f"Cleanup failed with error: {e}")
        raise
