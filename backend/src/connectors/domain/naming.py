"""Canonical names for the AWS resources a connector provisions at runtime.

This is the **single source of truth** for per-connector resource naming. The
connector service creates its per-connector infrastructure (SQS ingestion queue,
two DLQs, EventBridge rule, ingest Lambda, scoped IAM role, scheduled-sync
schedule and CloudWatch alarms) at connector create/delete
time rather than at CDK deploy time. Every one of those names is derived here so
the writer (``api/provisioner.py``), the reader (``api/metrics_gateway.py``), and
and the cross-account rule provisioner (``infra/cross_account_connector.py``) can never
drift — the same guarantee
``keys.py`` provides for DynamoDB keys.

Names follow the project-wide convention ``{resource_prefix}-{environment}-{name}``
(see ``infra/constants.py`` :class:`ResourceNames`), specialised for connectors as::

    {resource_prefix}-{environment}-connector-{short_id}-{suffix}

where ``short_id`` is the first 8 characters of the connector id. IAM policies
that must reference these resources by wildcard use :attr:`service_prefix`
(``{resource_prefix}-{environment}-connector``) followed by ``-*``.

Pure functions only — no AWS imports (domain-layer rule). ``os`` is used solely
by :meth:`ConnectorResourceNames.from_env` to read the same ``RESOURCE_PREFIX`` /
``ENVIRONMENT`` environment variables the rest of the runtime relies on.
"""

from __future__ import annotations

import hashlib
import os
import re

#: S3's limit on a general-purpose bucket name, and the characters a new bucket may use.
MAX_BUCKET_NAME_LENGTH = 63
_BUCKET_NAME = re.compile(r"^[a-z0-9][a-z0-9-]*[a-z0-9]$")

# First 8 characters of the connector id keep resource names short and stable.
SHORT_ID_LENGTH = 8

# Logical component segment inserted after the {prefix}-{environment} stem.
_COMPONENT = "connector"


class ConnectorResourceNames:
    """Builds per-connector AWS resource names from a resource prefix + environment.

    Construct with an explicit prefix/environment, or use :meth:`from_env` to read
    ``RESOURCE_PREFIX`` / ``ENVIRONMENT`` from the Lambda environment (the common
    case at runtime).
    """

    def __init__(self, resource_prefix: str, environment: str) -> None:
        self._resource_prefix = resource_prefix
        self._environment = environment

    @classmethod
    def from_env(cls) -> ConnectorResourceNames:
        """Build from the ``RESOURCE_PREFIX`` / ``ENVIRONMENT`` environment variables.

        Both variables are REQUIRED — there is deliberately no fallback. A
        silently-wrong prefix would make every reconstructed resource name
        point at resources that do not exist (see the liveness-probe bug this
        replaced), so a missing variable fails loudly at construction time.

        Raises:
            RuntimeError: If ``RESOURCE_PREFIX`` or ``ENVIRONMENT`` is unset/empty.
        """
        resource_prefix = os.environ.get("RESOURCE_PREFIX")
        environment = os.environ.get("ENVIRONMENT")
        missing = [
            name
            for name, value in (
                ("RESOURCE_PREFIX", resource_prefix),
                ("ENVIRONMENT", environment),
            )
            if not value
        ]
        if missing:
            raise RuntimeError(
                "ConnectorResourceNames.from_env() requires environment variables "
                f"{', '.join(missing)} to be set (no fallback exists — a wrong "
                "prefix would reconstruct nonexistent resource names). "
                "Ensure the Lambda's CDK definition injects them."
            )
        return cls(resource_prefix=resource_prefix, environment=environment)

    @staticmethod
    def short_id(connector_id: str) -> str:
        """Return the first 8 characters of a connector id used in resource names."""
        return connector_id[:SHORT_ID_LENGTH]

    @property
    def resource_prefix(self) -> str:
        """The resource prefix this builder was constructed with."""
        return self._resource_prefix

    @property
    def environment(self) -> str:
        """The environment this builder was constructed with."""
        return self._environment

    @property
    def service_prefix(self) -> str:
        """``{resource_prefix}-{environment}-connector`` — the stem for IAM wildcards."""
        return f"{self._resource_prefix}-{self._environment}-{_COMPONENT}"

    def base(self, connector_id: str) -> str:
        """``{resource_prefix}-{environment}-connector-{short_id}``."""
        return f"{self.service_prefix}-{self.short_id(connector_id)}"

    # -- Per-connector resource names ---------------------------------------

    def ingestion_queue(self, connector_id: str) -> str:
        """SQS ingestion queue name."""
        return f"{self.base(connector_id)}-ingestion"

    def dlq_tier1(self, connector_id: str) -> str:
        """SQS DLQ (Tier 1 — retryable delivery failures) name."""
        return f"{self.base(connector_id)}-dlq"

    def dlq_tier2(self, connector_id: str) -> str:
        """SQS DLQ (Tier 2 — Lambda DLQ) name."""
        return f"{self.base(connector_id)}-lambda-dlq"

    def eventbridge_rule(self, connector_id: str) -> str:
        """EventBridge rule name (S3 events -> SQS)."""
        return f"{self.base(connector_id)}-rule"

    def ingest_lambda(self, connector_id: str) -> str:
        """Per-connector ingest Lambda function name."""
        return f"{self.base(connector_id)}-ingest"

    def poll_lambda(self, connector_id: str) -> str:
        """Per-connector worker Lambda of a ``poll`` connector (no queue; Scheduler ticks it)."""
        return f"{self.base(connector_id)}-poll"

    def worker_function(self, connector_id: str, name: str) -> str:
        """An extra worker function a type declares: ``…-{short_id}-fn-{name}``."""
        return f"{self.base(connector_id)}-fn-{name}"

    def worker_function_queue(self, connector_id: str, name: str) -> str:
        """The queue that feeds a declared worker function (same name as the function)."""
        return f"{self.base(connector_id)}-fn-{name}"

    def worker_function_dlq(self, connector_id: str, name: str) -> str:
        """The dead-letter queue of a declared worker function's queue."""
        return f"{self.base(connector_id)}-fn-{name}-dlq"

    def tick_schedule(self, connector_id: str) -> str:
        """EventBridge Scheduler schedule that ticks a ``poll`` connector's worker."""
        return f"{self.base(connector_id)}-tick"

    def hooks_queue(self, connector_id: str) -> str:
        """FIFO queue the webhooks ingress sends a connector's store notifications to.

        The ingress refuses to send to any other name for this connector, so this and
        ``webhooks.domain`` must agree.
        """
        return f"{self.base(connector_id)}-hooks.fifo"

    def hooks_dlq(self, connector_id: str) -> str:
        """FIFO dead-letter queue behind :meth:`hooks_queue`."""
        return f"{self.base(connector_id)}-hooks-dlq.fifo"

    def webhook_key_secret(self, tenant_id: str, connector_id: str) -> str:
        """Secrets Manager name of the key the store sends as ``x-api-key``.

        ``{resource_prefix}-{environment}/{tenant_id}/connector/{connector_id}/webhook-key``:
        the path form the deprovision sweeper is already granted
        (``{resource_prefix}-{environment}/*``), with the full connector id because the
        webhooks ingress matches the secret ARN against it.
        """
        return (
            f"{self._resource_prefix}-{self._environment}/{tenant_id}/{_COMPONENT}/"
            f"{connector_id}/webhook-key"
        )

    def landing_bucket(self, connector_id: str, *, account_id: str, region: str) -> str:
        """The S3 bucket a copying connector lands its files in.

        ``{prefix}-{env}-connector-{short_id}-x{h}``, lower case, where ``h`` is the first
        7 hex characters of the SHA-256 of ``{account_id}:{region}:{connector_id}``.

        It starts with ``{prefix}-{env}-``, so :func:`is_media_lake_bucket` hides it from
        the bucket picker. It never has the form ``{prefix}-{env}-{name}-{account7}-…`` that
        the platform-bucket exclusion patterns match
        (``infra/constants/_services/platform_buckets.py``): its last part is ``x`` and 7
        hex characters, which can never equal ``-{7 digits}-``. A landing bucket that
        matched would be unreadable by pipelines.

        Raises:
            ValueError: for an empty id, account or Region, a name S3 does not allow, or
                a name longer than 63 characters.
        """
        if not connector_id or not account_id or not region:
            raise ValueError("connector_id, account_id and region are required")
        digest = hashlib.sha256(f"{account_id}:{region}:{connector_id}".encode()).hexdigest()
        name = f"{self.base(connector_id)}-x{digest[:7]}".lower()
        if len(name) > MAX_BUCKET_NAME_LENGTH:
            raise ValueError(
                f"landing bucket name {name!r} is {len(name)} characters; "
                f"S3 allows {MAX_BUCKET_NAME_LENGTH}"
            )
        if not _BUCKET_NAME.match(name):
            raise ValueError(f"landing bucket name {name!r} is not a valid S3 bucket name")
        return name

    def role(self, connector_id: str) -> str:
        """Scoped IAM execution role name for the ingest Lambda."""
        return f"{self.base(connector_id)}-role"

    def policy(self, connector_id: str) -> str:
        """Inline IAM policy name attached to the connector role."""
        return f"{self.base(connector_id)}-policy"

    def scheduled_sync(self, connector_id: str) -> str:
        """EventBridge Scheduler schedule name for full sync."""
        return f"{self.base(connector_id)}-sync"

    def error_alarm(self, connector_id: str) -> str:
        """CloudWatch alarm name for ingest Lambda errors."""
        return f"{self.base(connector_id)}-error-alarm"

    def dlq_depth_alarm(self, connector_id: str) -> str:
        """CloudWatch alarm name for DLQ depth."""
        return f"{self.base(connector_id)}-dlq-depth-alarm"

    def ingest_log_group_wildcard(self, connector_id: str) -> str:
        """Log-group name wildcard for the ingest Lambda: ``/aws/lambda/{base}-*``.

        Used in the connector role policy to scope ``logs:*`` to this connector's
        function log group(s).
        """
        return f"/aws/lambda/{self.base(connector_id)}-*"


def is_media_lake_bucket(
    bucket_name: str,
    *,
    resource_prefix: str,
    environment: str,
) -> bool:
    """Return ``True`` when a bucket was deployed by Media Lake / the CDK app.

    Every bucket the platform deploys — whether declared in a CDK stack
    (assets, logs, config, the Uploads intake bucket, …) or provisioned at
    runtime — is named with the project-wide stem
    ``{resource_prefix}-{environment}-…`` (see
    :meth:`ResourceNames.bucket_name` in ``infra/constants/_core.py``, which
    produces ``{prefix}-{env}-{name}-{account7}-{region}``). A customer's own
    bucket, by contrast, carries an arbitrary name the customer chose.

    Classifying on that stem — rather than on an S3 tag — keeps the connector
    bucket-discovery path a single ``ListAllMyBuckets`` call: a tag-based check
    would need an extra ``GetBucketTagging`` per bucket (N calls, added latency,
    a new IAM grant, and a throttling surface) for a signal the name already
    carries unambiguously. The stem is also deterministic for cross-account
    satellite buckets, where a tag read would require assuming a role with
    tagging permission in every satellite.

    The match is anchored to the full ``{resource_prefix}-{environment}-``
    stem (both segments, trailing hyphen included) so a customer bucket that
    merely happens to start with the resource prefix — e.g. a ``prefix`` of
    ``ml`` against a customer bucket named ``ml-marketing-assets`` — is NOT
    excluded. Comparison is case-insensitive because S3 bucket names are always
    lowercase while a configured ``resource_prefix``/``environment`` need not be.

    Args:
        bucket_name: The S3 bucket name to classify.
        resource_prefix: This deployment's resource prefix (``RESOURCE_PREFIX``).
        environment: This deployment's environment (``ENVIRONMENT``).

    Returns:
        ``True`` if the bucket is Media Lake-owned and must be hidden from the
        connector bucket picker; ``False`` otherwise. When either
        ``resource_prefix`` or ``environment`` is empty the function returns
        ``False`` (it cannot build a meaningful stem, so it excludes nothing
        rather than risk hiding every bucket).
    """
    if not bucket_name or not resource_prefix or not environment:
        return False
    stem = f"{resource_prefix}-{environment}-".lower()
    return bucket_name.lower().startswith(stem)
