"""Webhook signing secrets — owned by the webhooks domain, stored in Secrets Manager.

Name: ``{prefix}-{env}/{tenantId}/webhook/{endpointId}/{ref}``. Values are either
generated here (shown to the caller once) or provided once by the user (a provider
such as TwelveLabs issues the secret). Rotation writes a new ``AWSCURRENT`` version, so
the previous value stays readable as ``AWSPREVIOUS`` through the endpoint's grace
window. Every secret is registered for teardown (AGENTS.md "Runtime resource
registration").
"""

from __future__ import annotations

import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

logger = Logger(child=True)

__all__ = ["SecretStore"]

SERVICE = "webhooks"


class SecretStore:
    def __init__(self, client: Any | None = None, *, table_name: str | None = None) -> None:
        self._client = client
        self._prefix = os.environ.get("WEBHOOKS_SECRET_PREFIX") or (
            f"{os.environ['RESOURCE_PREFIX']}-{os.environ['ENVIRONMENT']}"
        )
        self._table = table_name or os.environ.get("WEBHOOKS_TABLE", "")
        self._kms_key = os.environ.get("WEBHOOKS_SECRET_KMS_KEY_ID", "")

    def _sm(self) -> Any:
        if self._client is None:
            self._client = boto3.client("secretsmanager")
        return self._client

    def name(self, tenant_id: str, endpoint_id: str, ref: str) -> str:
        return f"{self._prefix}/{tenant_id}/webhook/{endpoint_id}/{ref}"

    def create(self, *, tenant_id: str, endpoint_id: str, ref: str, value: str) -> str:
        name = self.name(tenant_id, endpoint_id, ref)
        kwargs: dict[str, Any] = {
            "Name": name,
            "SecretString": json.dumps({"value": value}),
            "Description": f"Webhook endpoint {endpoint_id} secret '{ref}'",
            "Tags": [
                {"Key": "tenant_id", "Value": tenant_id},
                {"Key": "endpoint_id", "Value": endpoint_id},
                {"Key": "media_lake_service", "Value": SERVICE},
            ],
        }
        if self._kms_key:
            kwargs["KmsKeyId"] = self._kms_key
        try:
            arn = self._sm().create_secret(**kwargs)["ARN"]
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceExistsException":
                raise
            # Re-creating after a delete-with-recovery, or a retried request: take over
            # the existing secret by writing the new value as current.
            arn = self._sm().describe_secret(SecretId=name)["ARN"]
            self.rotate(arn, value)
        self._register(tenant_id=tenant_id, endpoint_id=endpoint_id, name=name, arn=arn)
        return arn

    def rotate(self, secret_arn: str, value: str) -> None:
        self._sm().put_secret_value(
            SecretId=secret_arn,
            SecretString=json.dumps({"value": value}),
            VersionStages=["AWSCURRENT"],
        )

    def delete(self, *, tenant_id: str, secret_arn: str, name: str) -> None:
        try:
            self._sm().delete_secret(SecretId=secret_arn, ForceDeleteWithoutRecovery=True)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceNotFoundException":
                raise
        self._deregister(tenant_id=tenant_id, name=name)

    def _registry(self) -> Any:
        from shared_utilities.runtime_registry import RuntimeResourceRegistry  # noqa: PLC0415

        return RuntimeResourceRegistry(table_name=self._table)

    def _register(self, *, tenant_id: str, endpoint_id: str, name: str, arn: str) -> None:
        if not self._table:
            return
        try:
            from shared_utilities.runtime_registry import ResourceType  # noqa: PLC0415

            self._registry().register(
                tenant_id=tenant_id,
                service=SERVICE,
                resource_type=ResourceType.SECRET,
                physical_id=name,
                arn=arn,
                parent_entity_id=endpoint_id,
            )
        except Exception:  # noqa: BLE001 — bookkeeping must not fail the request
            logger.exception(
                "Could not record webhook secret for teardown", extra={"secret_name": name}
            )

    def _deregister(self, *, tenant_id: str, name: str) -> None:
        if not self._table:
            return
        try:
            from shared_utilities.runtime_registry import ResourceType  # noqa: PLC0415

            self._registry().deregister(
                tenant_id=tenant_id,
                service=SERVICE,
                resource_type=ResourceType.SECRET,
                physical_id=name,
            )
        except Exception:  # noqa: BLE001
            logger.exception("Could not deregister webhook secret", extra={"secret_name": name})
