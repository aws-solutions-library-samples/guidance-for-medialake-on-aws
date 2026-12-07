"""Core application identity and resource-naming primitives.

Generated from the former monolithic ``constants.py`` (see ``constants/__init__``).
Edit the class here; it is re-exported from the ``constants`` package unchanged.
"""

from __future__ import annotations

import os
from enum import StrEnum

# =============================================================================
# General Application Constants
# =============================================================================


class Application:
    """Application-level constants.

    APPLICATION_FRIENDLY_NAME: Human-readable display name used in UI, emails,
        notifications, and any user-facing text (e.g., "Media Lake").

    APPLICATION_NAME: Machine-friendly identifier used in metric namespaces,
        Cedar/AVP schema namespaces, CloudWatch dimensions, tag values,
        and other programmatic identifiers (e.g., "MediaLake").
    """

    FRIENDLY_NAME = "Media Lake"
    NAME = "MediaLake"

    #: The platform contract version content is evaluated against.
    #:
    #: Catalog content may declare a ``min_platform_version``, and the Templates
    #: Service compares it to this value to decide whether an entry can run here
    #: (eligibility). It is therefore a **published compatibility contract**,
    #: not a build number: bump it deliberately when the platform gains a
    #: capability content is allowed to require, never automatically.
    PLATFORM_VERSION = "2.0.0"


class Environment(StrEnum):
    """Environment names for deployment."""

    DEVELOPMENT = "dev"
    STAGING = "stage"
    PRODUCTION = "prod"


# Default tags to apply to all resources - Project will be added from config
DEFAULT_TAGS: dict[str, str] = {
    "ManagedBy": "CDK",
}


# =============================================================================
# CDK Token Detection
# =============================================================================


def is_unresolved_cdk_token(value: str) -> bool:
    """Return True when ``value`` is an unresolved CDK token.

    CDK exposes ``Stack.account`` and ``Stack.region`` as strings, but when the
    Stack is created without an explicit ``env=cdk.Environment(account=..., region=...)``
    (or with ``account=None``/``region=None``), CDK substitutes unresolved
    tokens like ``"${Token[AWS::AccountId.4]}"`` or ``"${Token[Stack.Region.42]}"``.
    Interpolating those tokens into resource names that are validated client-side
    (S3 bucket names, Cognito domain prefixes, IAM role names with strict
    character requirements) produces validation errors at synth time.

    This helper detects the documented token marker prefix so call sites can
    fall back to a deterministic, account/region-less name and continue
    synthesizing. CDK does the same thing internally — see
    ``aws-cdk-lib.Token.isUnresolved`` — but that helper is JSII-bridged and
    requires a constructed Token object; this string-level check is simpler
    and sufficient for our naming use cases.

    Args:
        value: The string to test (typically ``Stack.of(self).account`` or
            ``Stack.of(self).region``).

    Returns:
        True when the value contains a CDK token marker, False otherwise.
    """
    if not value:
        return False
    return value.startswith("${Token") or "Token[" in value


# =============================================================================
# Resource Naming Patterns
# =============================================================================


#: Opt-in placeholder account for a synth that has no credentials, read by
#: :meth:`ResourceNames.bucket_name` and the auth stack's domain prefix.
#:
#: **Why this exists rather than a silent fallback.** Globally-unique names need the account,
#: and ``Stack.account`` is an unresolved token whenever the stack is environment-agnostic —
#: which is exactly what a credential-less CI synth produces. The obvious fix, giving the
#: stacks a concrete account, is worse than it looks: a concrete account makes every stack
#: environment-SPECIFIC, and CDK then resolves context providers against it. ``CoreStack``
#: builds a real VPC, so its availability-zone lookup becomes an AWS call, and the synth
#: fails with "Need to perform AWS calls for account ..., but no credentials". Verified.
#:
#: So the account for NAMING is separated from the account for the stack's environment. With
#: this set, stacks stay environment-agnostic (no lookups, no credentials) while names are
#: still fully qualified, and the shape a synth validates is the shape a deploy creates.
#:
#: This is not the old fallback under a new name. The old one produced a name with the
#: qualifiers REMOVED, silently, with no opt-in — a name two AWS accounts could both claim.
#: This produces a fully-qualified name, only when an operator explicitly asks for it, and
#: with a value obviously not anyone's account. A real deploy always has a real account, so
#: this branch never fires there.
SYNTH_ACCOUNT_ENV_VAR = "MEDIALAKE_SYNTH_ACCOUNT"


def naming_account(account_id: str) -> str:
    """The account to use in a globally-unique name, or ``""`` when there is none.

    Prefers a real account. Falls back to :data:`SYNTH_ACCOUNT_ENV_VAR` only when the real
    one is an unresolved token, so setting it can never override a genuine account.
    """
    if account_id and not is_unresolved_cdk_token(account_id):
        return account_id
    placeholder = os.environ.get(SYNTH_ACCOUNT_ENV_VAR, "").strip()
    if placeholder and not is_unresolved_cdk_token(placeholder):
        return placeholder
    return ""


class ResourceNames:
    """Standard naming patterns for resources.

    Naming convention: {resource_prefix}-{environment}-{name}
    Example: mlake-dev-assets, mlake-prod-notifications
    """

    @staticmethod
    def format(
        name: str,
        environment: str,
        resource_prefix: str,
    ) -> str:
        """Format a resource name using standard pattern.

        Pattern: {resource_prefix}-{environment}-{name}

        Args:
            name: Specific name for the resource (e.g., 'assets', 'notifications')
            environment: Deployment environment (dev, staging, prod)
            resource_prefix: Resource prefix from config

        Returns:
            Formatted resource name
        """
        return f"{resource_prefix}-{environment}-{name}"

    @staticmethod
    def safe_name(
        name: str,
        environment: str,
        resource_prefix: str,
        max_length: int = 63,
    ) -> str:
        """Format a resource name, truncating and adding a 4-digit suffix if needed.

        If the formatted name exceeds *max_length*, the name portion is truncated
        so that the total length (including a ``-XXXX`` random suffix) fits within
        the limit.  The suffix ensures uniqueness after truncation.

        Args:
            name: Specific name for the resource
            environment: Deployment environment
            resource_prefix: Resource prefix from config
            max_length: Maximum allowed length for the final name (default 63)

        Returns:
            Formatted resource name guaranteed to be ≤ *max_length* characters
        """
        import hashlib

        full = ResourceNames.format(name, environment, resource_prefix)
        if len(full) <= max_length:
            return full

        # Deterministic 4-digit suffix derived from the full (untruncated) name
        digest = hashlib.sha256(full.encode()).hexdigest()
        suffix = digest[:4]  # 4 hex chars
        # Truncate, strip trailing hyphens, append suffix
        truncated = full[: max_length - 5].rstrip("-")
        return f"{truncated}-{suffix}"

    @staticmethod
    def lambda_name(
        name: str,
        environment: str,
        resource_prefix: str,
    ) -> str:
        """Format a Lambda function name.

        Args:
            name: Lambda function name (e.g., 'assets-api', 'processor')
            environment: Deployment environment
            resource_prefix: Resource prefix from config

        Returns:
            Formatted Lambda function name
        """
        return ResourceNames.format(f"lambda-{name}", environment, resource_prefix)

    @staticmethod
    def bucket_name(
        name: str,
        environment: str,
        resource_prefix: str,
        account_id: str = "",
        region: str = "",
    ) -> str:
        """Format an S3 bucket name, account- and region-qualified. One shape, always.

        Pattern: ``{prefix}-{env}-{name}-{account7}-{region}``.

        **The account and region are not decoration — the S3 namespace is GLOBAL.** A bucket
        name is unique across every AWS account on earth, so two customers deploying this
        platform with the same ``resource_prefix`` and ``environment`` claim the same name,
        and the loser gets ``BucketAlreadyExists`` for a bucket it cannot see, cannot inspect
        and cannot delete. The same is true of one account deploying to two regions.

        **This used to fall back to ``{prefix}-{env}-s3-{name}``** — dropping BOTH the account
        and the region — whenever either value arrived as an unresolved CDK token, which is
        what ``Stack.account`` is when ``CDK_DEFAULT_ACCOUNT`` is unset. That fallback could
        not do the job it was there for: it is reached exactly when the account is unknown,
        and it responds by removing the only two things that make the name unique. Note it
        discarded a region it often had — the region comes from config, not from credentials,
        so it was usually resolvable even when the account was not.

        It is a REFUSAL now rather than a fallback, and the reason it costs nothing is worth
        stating: you cannot deploy without credentials, and the CDK CLI sets
        ``CDK_DEFAULT_ACCOUNT`` whenever it can resolve them. So a name missing its account
        could only ever be produced by a synth that could never have deployed. The fallback
        therefore protected no deployment — its only effect was to let a synth-only gate pass
        on names that differ from the ones a deploy creates, which is a gate validating a
        template nobody will apply.

        Args:
            name: Bucket name suffix (e.g., 'assets', 'logs')
            environment: Deployment environment
            resource_prefix: Resource prefix from config
            account_id: AWS account ID (first 7 chars used for uniqueness)
            region: AWS region (e.g., 'us-east-1')

        Returns:
            Globally unique S3 bucket name.

        Raises:
            ValueError: When the account or region is missing or is an unresolved CDK token.
                Pass ``CDK_DEFAULT_ACCOUNT`` (any placeholder will do for a synth-only run —
                the shape is what is being validated, not the identity).
        """
        # CDK tokens render as strings like "${Token[AWS.AccountId.5]}". Interpolating one
        # into a bucket name produces an invalid name (S3 allows lowercase alphanumerics,
        # hyphens and dots only), and slicing one to 7 characters produces a name that is
        # invalid AND meaningless — which is why this cannot simply use the token.
        resolved_account = naming_account(account_id)
        missing = [
            label
            for label, value in (("account_id", resolved_account), ("region", region))
            if not value or is_unresolved_cdk_token(value)
        ]
        if missing:
            raise ValueError(
                f"Cannot name S3 bucket {resource_prefix}-{environment}-{name}: "
                f"{' and '.join(missing)} unresolved. The S3 namespace is GLOBAL, so a name "
                "without the account and region collides with every other deployment sharing "
                f"this prefix and environment — across AWS accounts, not just within one. "
                "For a deploy, this means no credentials: the CDK CLI sets "
                "CDK_DEFAULT_ACCOUNT once it can resolve them. For a synth with no "
                f"credentials, set {SYNTH_ACCOUNT_ENV_VAR} to a placeholder — that keeps the "
                "stacks environment-agnostic (so no context lookup needs an AWS call) while "
                "still producing a fully-qualified name to validate."
            )
        return f"{resource_prefix}-{environment}-{name}-{resolved_account[:7]}-{region}"

    @staticmethod
    def table_name(
        name: str,
        environment: str,
        resource_prefix: str,
    ) -> str:
        """Format a DynamoDB table name.

        Args:
            name: Table name (e.g., 'assets', 'notifications')
            environment: Deployment environment
            resource_prefix: Resource prefix from config

        Returns:
            Formatted DynamoDB table name
        """
        return ResourceNames.format(name, environment, resource_prefix)

    @staticmethod
    def layer_name(
        name: str,
        environment: str,
        resource_prefix: str,
    ) -> str:
        """Format a Lambda Layer name.

        Args:
            name: Layer name (e.g., 'shared-utilities', 'auth')
            environment: Deployment environment
            resource_prefix: Resource prefix from config

        Returns:
            Formatted Lambda Layer name
        """
        return ResourceNames.format(f"layer-{name}", environment, resource_prefix)

    @staticmethod
    def codebuild_project_name(
        name: str,
        environment: str,
        resource_prefix: str,
    ) -> str:
        """Format a CodeBuild project name.

        Args:
            name: Project name (e.g., 'layer-builder', 'connector-builder')
            environment: Deployment environment
            resource_prefix: Resource prefix from config

        Returns:
            Formatted CodeBuild project name
        """
        return ResourceNames.format(f"build-{name}", environment, resource_prefix)

    @staticmethod
    def ecr_repository_name(
        name: str,
        environment: str,
        resource_prefix: str,
    ) -> str:
        """Format an ECR repository name.

        ECR repository names must be lowercase; the standard
        ``{resource_prefix}-{environment}-{name}`` pattern already produces a
        lowercase name for the conventional prefixes/environments, but we
        lowercase defensively so callers can pass mixed-case ``name`` values.

        Args:
            name: Repository name (e.g., 'pipeline-nodes', 'interface-agent').
            environment: Deployment environment (dev, staging, prod).
            resource_prefix: Resource prefix from config.

        Returns:
            Formatted, lowercase ECR repository name.
        """
        return ResourceNames.format(name, environment, resource_prefix).lower()

    @staticmethod
    def api_name(
        name: str,
        environment: str,
        resource_prefix: str,
    ) -> str:
        """Format an API Gateway name.

        Args:
            name: API name (e.g., 'rest', 'websocket')
            environment: Deployment environment
            resource_prefix: Resource prefix from config

        Returns:
            Formatted API Gateway name
        """
        return ResourceNames.format(f"api-{name}", environment, resource_prefix)

    @staticmethod
    def event_bus_name(
        name: str,
        environment: str,
        resource_prefix: str,
    ) -> str:
        """Format an EventBridge event bus name.

        Args:
            name: Event bus name (e.g., 'notifications', 'workflows')
            environment: Deployment environment
            resource_prefix: Resource prefix from config

        Returns:
            Formatted EventBridge event bus name
        """
        return ResourceNames.format(f"bus-{name}", environment, resource_prefix)

    @staticmethod
    def queue_name(
        name: str,
        environment: str,
        resource_prefix: str,
    ) -> str:
        """Format an SQS queue name.

        Args:
            name: Queue name (e.g., 'processor', 'notifications')
            environment: Deployment environment
            resource_prefix: Resource prefix from config

        Returns:
            Formatted SQS queue name
        """
        return ResourceNames.format(f"queue-{name}", environment, resource_prefix)

    @staticmethod
    def opensearch_domain_name(
        name: str,
        environment: str,
        resource_prefix: str,
    ) -> str:
        """Format an OpenSearch domain name.

        Args:
            name: Domain name suffix (e.g., 'search')
            environment: Deployment environment
            resource_prefix: Resource prefix from config

        Returns:
            Formatted OpenSearch domain name
        """
        return ResourceNames.format(name, environment, resource_prefix)

    @staticmethod
    def secret_name(
        name: str,
        environment: str,
        resource_prefix: str,
    ) -> str:
        """Format a Secrets Manager secret name.

        Args:
            name: Secret name (e.g., 'api-key', 'db-credentials')
            environment: Deployment environment
            resource_prefix: Resource prefix from config

        Returns:
            Formatted Secrets Manager secret name
        """
        return ResourceNames.format(f"secret-{name}", environment, resource_prefix)

    @staticmethod
    def vector_bucket_name(
        environment: str,
        resource_prefix: str,
    ) -> str:
        """Format an S3 Vector Bucket name.

        S3 Vector Bucket names have a 63-character maximum.  Uses ``safe_name``
        to truncate and append a deterministic 4-digit suffix when needed.

        Args:
            environment: Deployment environment
            resource_prefix: Resource prefix from config

        Returns:
            Formatted S3 Vector Bucket name (≤ 63 characters)
        """
        return ResourceNames.safe_name("s3-vectors", environment, resource_prefix, max_length=63)

    @staticmethod
    def satellite_resource_name(
        purpose: str,
        account_id: str,
        region: str,
        environment: str,
        resource_prefix: str,
    ) -> str:
        """Format a satellite resource name with account and region qualifiers.

        Pattern: {resource_prefix}-{environment}-{purpose}-{accountId}-{region}

        Args:
            purpose: Resource purpose (e.g., 'connector-artifacts', 'pipeline-io',
                     'satellite-bus', 'satellite-fwd-dlq', 'satellite-redrive')
            account_id: 12-digit AWS account ID of the satellite
            region: AWS region of the satellite (e.g., 'eu-west-1')
            environment: Deployment environment (dev, staging, prod)
            resource_prefix: Resource prefix from config (e.g., 'ml')

        Returns:
            Formatted satellite resource name
        """
        return f"{resource_prefix}-{environment}-{purpose}-{account_id}-{region}"
