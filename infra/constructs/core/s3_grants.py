"""S3 grants on buckets whose names are unknown at deploy time.

See ``constants._services.platform_buckets`` for the rule this implements.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from aws_cdk import aws_iam as iam

from constants import PlatformBuckets


def outside_platform_buckets(
    actions: Sequence[str],
    *,
    resource_prefix: str,
    environment: str,
    account_id: str,
    conditions: Mapping[str, Any] | None = None,
    sid: str | None = None,
    compact: bool = False,
) -> iam.PolicyStatement:
    """Allow ``actions`` on any bucket or object **except** the platform's own.

    Use this wherever a statement would otherwise say ``arn:aws:s3:::*``,
    ``arn:aws:s3:::*/*`` or ``*``: a connector bucket, a customer's source bucket, any
    bucket a caller names at run time. The statement is an ``Allow`` with
    ``NotResource``, so it grants nothing on a platform bucket and, unlike a ``Deny``,
    takes nothing away either: a second statement that names a platform bucket and
    prefix still works beside it.

    ``NotResource`` covers bucket and object ARNs alike, so one statement can carry
    bucket-level and object-level actions together.

    ``compact`` swaps the exact 15 patterns for two (``PlatformBuckets.compact_arn_patterns``)
    where the policy is short of room, such as a permissions boundary.
    """
    patterns = (
        PlatformBuckets.compact_arn_patterns(resource_prefix, environment, account_id)
        if compact
        else PlatformBuckets.arn_patterns(resource_prefix, environment, account_id)
    )
    return iam.PolicyStatement(
        sid=sid,
        effect=iam.Effect.ALLOW,
        actions=list(actions),
        not_resources=patterns,
        conditions=dict(conditions) if conditions else None,
    )
