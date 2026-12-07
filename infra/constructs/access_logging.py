"""Shared helper for enabling partitioned S3 server access logging.

Resolves cdk-nag AwsSolutions-S1 for data / artifact buckets by pointing their
server access logs at the centralized logs bucket (created in CoreStack). Logs
are partitioned two ways:

* **By source** — each bucket writes under
  ``s3-access/<stack>/<construct-id>/`` so one destination bucket cleanly
  separates every source bucket's logs.
* **By date** — the destination uses S3 *partitioned* object keys
  (``[DestinationPrefix]/[YYYY]/[MM]/[DD]/...``) via
  ``TargetObjectKeyFormat.partitioned_prefix`` so logs are queryable by day
  (Athena partition-friendly) instead of one flat prefix.

The logs bucket is resolved by deterministic name
(``CentralizedLogsBucket.from_ssm_lookup``) — no CloudFormation export or
cross-stack construct reference, matching the SSM-only convention.

Access logging is **on by default** and controlled per environment via
``config.s3_access_logging.enabled`` (opt-out).
"""

from __future__ import annotations

import jsii
from aws_cdk import IAspect, Stack
from aws_cdk import aws_s3 as s3

from constants import S3, ResourceNames
from constructs import IConstruct

from .data.centralized_logs_bucket import CentralizedLogsBucket


def access_logging_kwargs(
    scope,
    *,
    construct_id: str,
    environment: str,
    resource_prefix: str,
    enabled: bool,
    logs_bucket: s3.IBucket | None = None,
) -> dict:
    """Return s3.Bucket kwargs that enable partitioned access logging.

    Returns an empty dict when ``enabled`` is False, so callers can splat it
    unconditionally::

        s3.Bucket(self, "X", **access_logging_kwargs(self, construct_id="X",
            environment=env, resource_prefix=prefix, enabled=cfg.enabled))

    Args:
        scope: construct scope used to resolve the logs bucket by name.
        construct_id: the source bucket's construct id (used in the partition).
        environment: deployment environment (dev, ...).
        resource_prefix: resource prefix (e.g. "m2").
        enabled: whether access logging should be configured.
        logs_bucket: optional already-resolved logs bucket; looked up when omitted.
    """
    if not enabled:
        return {}

    if logs_bucket is None:
        logs_bucket = CentralizedLogsBucket.from_ssm_lookup(
            scope,
            f"{construct_id}AccessLogsBucket",
            environment,
            resource_prefix,
        )

    stack_name = Stack.of(scope).stack_name
    # Per-source partition under the standard S3-access prefix.
    prefix = f"{S3.LogPrefixes.S3_ACCESS}{stack_name}/{construct_id}/"

    return {
        "server_access_logs_bucket": logs_bucket,
        "server_access_logs_prefix": prefix,
        # Date-partitioned destination keys → [prefix]/[YYYY]/[MM]/[DD]/...
        "target_object_key_format": s3.TargetObjectKeyFormat.partitioned_prefix(
            partition_date_source=s3.PartitionDateSource.DELIVERY_TIME
        ),
    }


@jsii.implements(IAspect)
class ServerAccessLoggingAspect:
    """Apply partitioned S3 server access logging to every bucket in a scope.

    On-by-default resolution of cdk-nag AwsSolutions-S1 without touching each
    bucket construct: the aspect visits every ``CfnBucket`` and, unless it
    already has a logging configuration (e.g. the centralized logs bucket, or a
    bucket that configures its own logging), points its server access logs at
    the centralized logs bucket.

    Partitioning:

    * by source — ``s3-access/<stack>/<logical-id>/`` keeps each source bucket's
      logs separate;
    * by date — ``TargetObjectKeyFormat.partitioned_prefix`` (delivery time) so
      keys are ``.../[YYYY]/[MM]/[DD]/...`` and Athena-partition friendly.

    The destination is referenced by deterministic name (no export). The logs
    bucket must exist at deploy time — it is created in CoreStack, which every
    other stack deploys after.
    """

    def __init__(self, environment: str, resource_prefix: str) -> None:
        self._environment = environment
        self._resource_prefix = resource_prefix
        self._logs_bucket_name: str | None = None

    def _logs_name(self, stack: Stack) -> str:
        if self._logs_bucket_name is None:
            self._logs_bucket_name = ResourceNames.bucket_name(
                "logs",
                self._environment,
                self._resource_prefix,
                account_id=stack.account,
                region=stack.region,
            )
        return self._logs_bucket_name

    def visit(self, node: IConstruct) -> None:  # noqa: N802 (jsii interface)
        if not isinstance(node, s3.CfnBucket):
            return
        # Already has logging configured (logs bucket, CloudFront/UI log buckets,
        # or an explicit opt-out) — leave it untouched.
        if node.logging_configuration is not None:
            return

        stack = Stack.of(node)
        logs_name = self._logs_name(stack)

        # Never make the centralized logs bucket log to itself.
        if node.bucket_name == logs_name:
            return

        prefix = f"{S3.LogPrefixes.S3_ACCESS}{stack.stack_name}/{node.node.id}/"
        node.logging_configuration = s3.CfnBucket.LoggingConfigurationProperty(
            destination_bucket_name=logs_name,
            log_file_prefix=prefix,
            target_object_key_format=s3.CfnBucket.TargetObjectKeyFormatProperty(
                partitioned_prefix=s3.CfnBucket.PartitionedPrefixProperty(
                    partition_date_source="DeliveryTime"
                )
            ),
        )


__all__ = ["access_logging_kwargs", "ServerAccessLoggingAspect"]
