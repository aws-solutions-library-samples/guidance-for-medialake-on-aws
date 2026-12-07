"""AWS Secrets Manager adapter for Integration Service credential storage.

Encapsulates ALL Secrets Manager interactions. No other component in the
Integration Service touches Secrets Manager directly.

Secret path format: {stack-prefix}/{tenantId}/integration/{integrationId}
where stack-prefix = {RESOURCE_PREFIX}-{ENVIRONMENT}.

"""

from __future__ import annotations

import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

from shared_utilities.config_utils import get_env

logger = Logger(child=True)

#: Tags that must survive any retry: ``tenant_id`` is what a tenant-scoped IAM
#: condition keys on, and ``integration_id`` ties the secret back to its record.
_MANDATORY_TAG_KEYS = frozenset({"tenant_id", "integration_id"})


class SecretNotFoundError(Exception):
    """Raised when a secret does not exist in Secrets Manager."""

    def __init__(self, secret_id: str) -> None:
        self.secret_id = secret_id
        super().__init__(f"Secret not found: {secret_id}")


class SecretAlreadyExistsError(Exception):
    """Raised when attempting to create a secret that already exists."""

    def __init__(self, secret_name: str) -> None:
        self.secret_name = secret_name
        super().__init__(f"Secret already exists: {secret_name}")


class SecretsGateway:
    """AWS Secrets Manager adapter for credential storage."""

    def __init__(self, client: Any | None = None) -> None:
        self._client = client or boto3.client("secretsmanager")
        # STACK_PREFIX (injected by IntegrationService) wins; otherwise the
        # prefix is composed from RESOURCE_PREFIX + ENVIRONMENT, both REQUIRED.
        # There is deliberately no hardcoded fallback — a wrong prefix would
        # scope every tenant secret under a path nothing else can read.
        stack_prefix = os.environ.get("STACK_PREFIX")
        if not stack_prefix:
            stack_prefix = (
                f"{get_env('RESOURCE_PREFIX', required=True)}"
                f"-{get_env('ENVIRONMENT', required=True)}"
            )
        self._stack_prefix_value = stack_prefix

    @property
    def _stack_prefix(self) -> str:
        return self._stack_prefix_value

    def _secret_path(self, tenant_id: str, integration_id: str) -> str:
        """Build tenant-scoped secret path.

        Format: {stack-prefix}/{tenantId}/integration/{integrationId}
        """
        return f"{self._stack_prefix}/{tenant_id}/integration/{integration_id}"

    # ------------------------------------------------------------------
    # Tagging / encryption
    # ------------------------------------------------------------------

    @staticmethod
    def _deployment_tags() -> dict[str, str]:
        """The platform's standard deployment tags for a runtime-created secret.

        Secrets are created by this Lambda at request time, NOT by CloudFormation,
        so the stack-level tags CDK applies (``media_lake_resource_prefix``,
        ``media_lake_env`` and any operator ``tags``) never reach them. The
        construct serializes that same tag set into ``INTEGRATION_RESOURCE_TAGS`` so a
        runtime secret carries identical deployment tags to every other resource.
        Malformed JSON is ignored rather than fatal — a tag problem must never stop
        a credential being stored.
        """
        raw = os.environ.get("INTEGRATION_RESOURCE_TAGS", "")
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
        except ValueError:
            logger.warning("INTEGRATION_RESOURCE_TAGS is not valid JSON — skipping deployment tags")
            return {}
        if not isinstance(parsed, dict):
            return {}
        return {str(k): str(v) for k, v in parsed.items() if k}

    @staticmethod
    def _kms_key_id() -> str:
        """Operator-supplied CMK for integration secrets, or "" for the AWS-managed key.

        Set at deploy time (``INTEGRATIONS_CMK_ARN``). When empty, Secrets Manager
        uses the AWS-managed ``aws/secretsmanager`` key, which is the default so a
        deployment that supplies no key still works.
        """
        return os.environ.get("INTEGRATIONS_CMK_ARN", "").strip()

    def _secret_tags(
        self,
        tenant_id: str,
        integration_id: str,
        integration_type: str | None,
        integration_provider: str | None = None,
    ) -> list[dict[str, str]]:
        """Deployment tags + the tenant/integration identity tags.

        ``tenant_id`` is the security-relevant one: it is what lets a consumer's
        IAM policy be conditioned on ``secretsmanager:ResourceTag/tenant_id`` so a
        role can be scoped to one tenant's secrets instead of the whole path
        prefix. ``integration_provider`` (e.g. ``tams``) narrows a grant that cannot
        name integration ids: a live-source pipeline role reads only its tenant's
        ``storage_connector`` secrets of provider ``tams``, which
        ``integration_type`` alone cannot say because S3 storage integrations share
        that type.
        """
        tags = self._deployment_tags()
        tags["tenant_id"] = tenant_id
        tags["integration_id"] = integration_id
        if integration_type:
            tags["integration_type"] = integration_type
        if integration_provider:
            tags["integration_provider"] = integration_provider
        return [{"Key": k, "Value": v} for k, v in tags.items()]

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def create_secret(
        self,
        tenant_id: str,
        integration_id: str,
        credentials: dict,
        integration_type: str | None = None,
        integration_provider: str | None = None,
    ) -> str:
        """Create a new secret in Secrets Manager.

        Args:
            tenant_id: Tenant identifier for path scoping.
            integration_id: Integration identifier.
            credentials: Credential key-value pairs to store.
            integration_type: Integration type, recorded as a tag for inventory.
            integration_provider: Integration provider, recorded as a tag that
                IAM grants may be conditioned on.

        Returns:
            The ARN of the newly created secret.

        Raises:
            SecretAlreadyExistsError: If a secret with this path already exists.
        """
        secret_name = self._secret_path(tenant_id, integration_id)

        kwargs: dict[str, Any] = {
            "Name": secret_name,
            "SecretString": json.dumps(credentials),
            "Description": (f"Integration credentials for {integration_id} (tenant: {tenant_id})"),
            "Tags": self._secret_tags(
                tenant_id, integration_id, integration_type, integration_provider
            ),
        }
        kms_key_id = self._kms_key_id()
        if kms_key_id:
            kwargs["KmsKeyId"] = kms_key_id

        try:
            response = self._client.create_secret(**kwargs)
        except ClientError as exc:
            code = exc.response["Error"]["Code"]
            if code == "ResourceExistsException":
                raise SecretAlreadyExistsError(secret_name) from exc
            # A tag Secrets Manager refuses (an operator-supplied tag with an illegal
            # key/value, or too many tags) would otherwise fail the whole call and
            # lose the credential — contradicting the guarantee stated above that a
            # tagging problem never stops a secret being stored. Retry once WITHOUT
            # tags and record that the secret is untagged; unrelated errors still
            # propagate untouched.
            if code == "ValidationException" and kwargs.get("Tags"):
                # Retry with the MANDATORY identity tags only. Dropping every tag
                # would leave the secret without ``tenant_id``, which is exactly the
                # tag a tenant-scoped IAM condition keys on — an untagged
                # secret would fall outside that policy, so "never block storage"
                # must not become "store it unprotected". If an identity tag is
                # itself what Secrets Manager rejected, the error propagates.
                identity_tags = [tag for tag in kwargs["Tags"] if tag["Key"] in _MANDATORY_TAG_KEYS]
                dropped = [
                    tag["Key"] for tag in kwargs["Tags"] if tag["Key"] not in _MANDATORY_TAG_KEYS
                ]
                logger.warning(
                    "Secrets Manager rejected the resource tags; retrying with identity tags only",
                    extra={
                        "secret_name": secret_name,
                        "tenant_id": tenant_id,
                        "dropped_tag_keys": dropped,
                        "error": str(exc),
                    },
                )
                kwargs["Tags"] = identity_tags
                try:
                    response = self._client.create_secret(**kwargs)
                except ClientError as retry_exc:
                    if retry_exc.response["Error"]["Code"] == "ResourceExistsException":
                        raise SecretAlreadyExistsError(secret_name) from retry_exc
                    # A second failure means an identity tag (or something else) is
                    # the problem — do not degrade further.
                    raise
            else:
                raise

        arn = response["ARN"]
        logger.info(
            "Secret created",
            extra={
                "secret_name": secret_name,
                "tenant_id": tenant_id,
                "integration_id": integration_id,
                "customer_managed_key": bool(kms_key_id),
            },
        )
        self._register_for_teardown(
            tenant_id=tenant_id,
            integration_id=integration_id,
            secret_name=secret_name,
            arn=arn,
        )
        return arn

    def _register_for_teardown(
        self,
        *,
        tenant_id: str,
        integration_id: str,
        secret_name: str,
        arn: str,
    ) -> None:
        """Record the secret so the DeprovisionStack sweeper deletes it.

        Integration secrets are created by application code, so CloudFormation
        cannot remove them. They matter beyond the leak: the name is deterministic
        (``{stack_prefix}/{tenant}/integration/{id}``) and a plain ``DeleteSecret``
        keeps the name reserved for 7-30 days, so redeploying the same environment
        collides on it. The sweeper deletes with ``ForceDeleteWithoutRecovery`` for
        exactly that reason.

        Best-effort by design: a credential that was successfully stored must not
        be rejected because a bookkeeping write failed.
        """
        table_name = os.environ.get("INTEGRATIONS_TABLE_NAME", "")
        if not table_name:
            return
        try:
            from shared_utilities.runtime_registry import (  # noqa: PLC0415
                ResourceType,
                RuntimeResourceRegistry,
            )

            RuntimeResourceRegistry(table_name=table_name).register(
                tenant_id=tenant_id,
                service="integrations",
                resource_type=ResourceType.SECRET,
                physical_id=secret_name,
                arn=arn,
                parent_entity_id=integration_id,
            )
        except Exception:  # noqa: BLE001 — never fail a stored credential
            logger.exception(
                "Could not record the integration secret for teardown",
                extra={"secret_name": secret_name, "tenant_id": tenant_id},
            )

    def get_secret_value(
        self,
        secret_arn: str,
        version_stage: str = "AWSCURRENT",
    ) -> dict:
        """Retrieve credential values by ARN and version stage.

        Args:
            secret_arn: The ARN of the secret.
            version_stage: Version stage label (AWSCURRENT or AWSPREVIOUS).

        Returns:
            Parsed credential dictionary.

        Raises:
            SecretNotFoundError: If the secret does not exist.
        """
        try:
            response = self._client.get_secret_value(
                SecretId=secret_arn,
                VersionStage=version_stage,
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ResourceNotFoundException":
                raise SecretNotFoundError(secret_arn) from exc
            raise

        return json.loads(response["SecretString"])

    def update_secret(
        self,
        secret_arn: str,
        credentials: dict,
    ) -> str:
        """Update an existing secret's value.

        Args:
            secret_arn: The ARN of the secret to update.
            credentials: New credential key-value pairs.

        Returns:
            The new version ID of the secret.

        Raises:
            SecretNotFoundError: If the secret does not exist.
        """
        try:
            response = self._client.put_secret_value(
                SecretId=secret_arn,
                SecretString=json.dumps(credentials),
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ResourceNotFoundException":
                raise SecretNotFoundError(secret_arn) from exc
            raise

        version_id = response["VersionId"]
        logger.info(
            "Secret updated",
            extra={"secret_arn": secret_arn, "version_id": version_id},
        )
        return version_id

    def rotate_secret(
        self,
        secret_arn: str,
        new_credentials: dict,
    ) -> tuple[str, str]:
        """Rotate credentials: stage new as AWSCURRENT, previous as AWSPREVIOUS.

        Uses put_secret_value with explicit staging labels so that the
        previous version is automatically moved to AWSPREVIOUS by Secrets
        Manager.

        Args:
            secret_arn: The ARN of the secret to rotate.
            new_credentials: New credential key-value pairs.

        Returns:
            Tuple of (new_version_id, version_stage).

        Raises:
            SecretNotFoundError: If the secret does not exist.
        """
        try:
            response = self._client.put_secret_value(
                SecretId=secret_arn,
                SecretString=json.dumps(new_credentials),
                VersionStages=["AWSCURRENT"],
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ResourceNotFoundException":
                raise SecretNotFoundError(secret_arn) from exc
            raise

        version_id = response["VersionId"]
        version_stage = "AWSCURRENT"
        logger.info(
            "Secret rotated",
            extra={
                "secret_arn": secret_arn,
                "new_version_id": version_id,
                "version_stage": version_stage,
            },
        )
        return version_id, version_stage

    def delete_secret(
        self,
        secret_arn: str,
        recovery_window_days: int = 30,
    ) -> None:
        """Schedule secret deletion with a recovery window.

        Args:
            secret_arn: The ARN of the secret to delete.
            recovery_window_days: Days before permanent deletion (default 30).

        Raises:
            SecretNotFoundError: If the secret does not exist.
        """
        try:
            self._client.delete_secret(
                SecretId=secret_arn,
                RecoveryWindowInDays=recovery_window_days,
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ResourceNotFoundException":
                raise SecretNotFoundError(secret_arn) from exc
            raise

        logger.info(
            "Secret scheduled for deletion",
            extra={
                "secret_arn": secret_arn,
                "recovery_window_days": recovery_window_days,
            },
        )
        # DELIBERATELY NOT deregistered here. DeleteSecret only SCHEDULES
        # deletion: for the length of the recovery window the secret still
        # exists and still holds its name. Dropping the registry row now would
        # mean a teardown inside that window has no record of it, so the sweeper
        # could not force-delete it and the secret would outlive the deployment
        # with its deterministic name still reserved. A row that outlives its
        # secret is harmless by comparison — the sweeper treats not-found as
        # already deleted.
