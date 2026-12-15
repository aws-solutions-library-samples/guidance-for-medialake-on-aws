"""The registry of S3 buckets this deployment owns, and the ARN patterns that name them.

Several services must read or write buckets whose names are unknown at deploy time:
a connector points at any bucket the customer owns, and a pipeline node reads media
from wherever a connector found it. Those grants are wildcards by necessity.

A wildcard that also covers the platform's own buckets is a different thing. It lets
the role reach agent transcripts, webhook bodies, query results and deployable code
through a grant that was only ever meant for customer media, and no per-bucket guard
can see it, because the statement never names the bucket.

So the rule is: **a wildcard S3 grant excludes every platform bucket**, and whatever
a role needs inside a platform bucket it gets from a second statement that names the
bucket and, for object actions, the key prefix. :meth:`PlatformBuckets.arn_patterns`
is the exclusion list; ``constructs.core.s3_grants.outside_platform_buckets`` builds
the statement; ``tests/stacks/test_platform_bucket_wildcard_grants.py`` enforces it
over the synthesized app.

The patterns are exact up to the account, with only the region left open
(``{prefix}-{env}-{name}-{account7}-*``). A looser ``{prefix}-{env}-*`` would be one
pattern instead of fourteen, but a customer may well own a bucket whose name starts
with the same prefix and environment, and a connector on it would then fail with an
access error nothing explains. The open region covers the copies a satellite region
creates under the same name.
"""

from __future__ import annotations

from constants._core import naming_account


class PlatformBuckets:
    """Every general-purpose bucket the deployment creates, by its name segment."""

    #: Keep sorted. The guard test fails when the synthesized app has a bucket that is
    #: not listed here, so a new bucket is protected from wildcards from its first synth.
    NAMES: tuple[str, ...] = (
        "artifacts",
        "derived",
        "display",
        "downloads",
        "infrastructure",
        "logs",
        "modelctl-artifacts",
        "playback-journal",
        "reports",
        "runtime-data",
        "search-kb-source",
        "search-kb-supplemental",
        "ui",
        "uploads",
    )

    #: The CDK bootstrap staging bucket. It holds the code every Lambda is deployed
    #: from, so a role that can write "any bucket" must not be able to write this one.
    BOOTSTRAP_ARN_PATTERN = "arn:aws:s3:::cdk-*"

    @staticmethod
    def arn_patterns(resource_prefix: str, environment: str, account_id: str) -> list[str]:
        """ARN patterns matching every platform bucket and every object in one.

        One pattern per bucket covers both, because ``*`` in an IAM resource pattern
        also matches ``/``: ``…-uploads-1111222-*`` matches the bucket ARN and
        ``…-uploads-1111222-us-east-1/any/key``.

        Raises:
            ValueError: when the account is unresolved, for the same reason
                ``ResourceNames.bucket_name`` refuses it: a pattern without the
                account would not match the bucket names a deploy creates.
        """
        account = naming_account(account_id)
        if not account:
            raise ValueError(
                "Cannot build platform bucket patterns: account_id unresolved. "
                "Set MEDIALAKE_SYNTH_ACCOUNT to a placeholder for a synth with no credentials."
            )
        stem = f"arn:aws:s3:::{resource_prefix}-{environment}-"
        return [f"{stem}{name}-{account[:7]}-*" for name in PlatformBuckets.NAMES] + [
            PlatformBuckets.BOOTSTRAP_ARN_PATTERN
        ]

    @staticmethod
    def arn_template(resource_prefix: str, environment: str, account_id: str) -> str:
        """:meth:`bucket_pattern` with a literal ``{name}`` slot, for run-time generators.

        The per-pipeline role generator fills the slot with a segment to name one bucket,
        and with ``*`` to exclude every platform bucket in one pattern (its inline
        policies share a 10,240-character budget). Passed as one short environment
        variable because the deploy worker's 4 KB environment has no room for the list.
        """
        account = naming_account(account_id)
        if not account:
            raise ValueError("Cannot build the platform bucket template: account_id unresolved.")
        return f"arn:aws:s3:::{resource_prefix}-{environment}-{{name}}-{account[:7]}-*"

    @staticmethod
    def bucket_pattern(name: str, resource_prefix: str, environment: str, account_id: str) -> str:
        """The ARN pattern naming ONE platform bucket and its objects, in any region.

        ``name`` is a segment of :attr:`NAMES`. The pattern ends in ``-*``, so it matches
        the bucket ARN and every object ARN; for a key prefix use :meth:`object_pattern`.
        """
        if name not in PlatformBuckets.NAMES:
            raise ValueError(f"{name!r} is not a platform bucket")
        account = naming_account(account_id)
        if not account:
            raise ValueError("Cannot build a platform bucket pattern: account_id unresolved.")
        return f"arn:aws:s3:::{resource_prefix}-{environment}-{name}-{account[:7]}-*"

    @staticmethod
    def object_pattern(
        name: str, key_prefix: str, resource_prefix: str, environment: str, account_id: str
    ) -> str:
        """The ARN pattern of the objects under ``key_prefix`` of one platform bucket.

        Built as ``{bucket}-{account7}-*/{key_prefix}``: the ``*`` stands for the region and
        cannot reach into the key because a bucket name has no ``/``.
        """
        bucket = PlatformBuckets.bucket_pattern(name, resource_prefix, environment, account_id)
        return f"{bucket}/{key_prefix}"

    @staticmethod
    def compact_arn_patterns(resource_prefix: str, environment: str, account_id: str) -> list[str]:
        """Two patterns that together cover every platform bucket, for a policy short of room.

        ``{prefix}-{env}-*-{account7}-*`` matches every bucket the deployment names with
        ``ResourceNames.bucket_name``, and the bootstrap pattern covers CDK's staging
        bucket. :meth:`arn_patterns` is exact; use this only where the exact list does not
        fit, such as the pipeline permissions boundary at its 6,144-character limit.
        """
        account = naming_account(account_id)
        if not account:
            raise ValueError("Cannot build platform bucket patterns: account_id unresolved.")
        return [
            f"arn:aws:s3:::{resource_prefix}-{environment}-*-{account[:7]}-*",
            PlatformBuckets.BOOTSTRAP_ARN_PATTERN,
        ]
