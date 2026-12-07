"""S3 access for the Connector Explorer.

Lists a connected bucket (objects + folders via ``delimiter='/'``), heads objects for
restore/checksum state, and creates folder placeholders. Same-account buckets use the API's own
role; cross-account buckets assume the connector's role with its External ID (reusing the
connector's cross-account access). Clients are injectable for tests.

It reads S3's declared settings (``config``: ``bucketName``, ``bucketRegion``,
``iamRoleArn``).
"""

from __future__ import annotations

import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger

logger = Logger(child=True)


def _settings(connector: dict) -> dict:
    config = connector.get("config")
    return config if isinstance(config, dict) else {}


class S3ExplorerGateway:
    """Builds a (possibly cross-account) S3 client for a connector and browses its bucket."""

    def __init__(self, s3_client: Any = None, sts_client: Any = None) -> None:
        self._s3 = s3_client  # injected in tests; else built per-connector
        self._sts = sts_client

    def _sts_client(self) -> Any:
        if self._sts is None:
            self._sts = boto3.client("sts")
        return self._sts

    def client_for(self, connector: dict) -> Any:
        """Resolve the S3 client for a connector — cross-account assumed role, or same-account."""
        if self._s3 is not None:
            return self._s3
        # A connector without a recorded bucket Region is read from the deployment
        # Region, which is where the platform created or found it.
        region = _settings(connector).get("bucketRegion") or os.environ.get(
            "AWS_REGION", "us-east-1"
        )
        role_arn = _settings(connector).get("iamRoleArn")
        external_id = connector.get("external_id")
        if role_arn:
            kwargs: dict[str, Any] = {
                "RoleArn": role_arn,
                "RoleSessionName": "ml-explorer",
                "DurationSeconds": 900,
            }
            if external_id:
                kwargs["ExternalId"] = external_id
            creds = self._sts_client().assume_role(**kwargs)["Credentials"]
            logger.info(
                "cross-account AssumeRole succeeded",
                extra={"audit": "assume_role", "role_arn": role_arn, "session": "ml-explorer"},
            )
            return boto3.client(
                "s3",
                region_name=region,
                aws_access_key_id=creds["AccessKeyId"],
                aws_secret_access_key=creds["SecretAccessKey"],
                aws_session_token=creds["SessionToken"],
            )
        return boto3.client("s3", region_name=region)

    def list_objects(
        self,
        connector: dict,
        *,
        prefix: str = "",
        token: str | None = None,
        max_keys: int = 200,
        folders_only: bool = False,
    ) -> dict[str, Any]:
        """One page of ``list_objects_v2`` (delimiter='/' for the prefix tree)."""
        s3 = self.client_for(connector)
        kwargs: dict[str, Any] = {
            "Bucket": _settings(connector).get("bucketName", ""),
            "Prefix": prefix,
            "Delimiter": "/",
            "MaxKeys": min(max(max_keys, 1), 1000),
        }
        if token:
            kwargs["ContinuationToken"] = token
        resp = s3.list_objects_v2(**kwargs)
        if folders_only:
            resp = {**resp, "Contents": []}
        return resp

    def head(self, connector: dict, key: str) -> dict[str, Any]:
        """HeadObject for restore state + checksum (best-effort)."""
        s3 = self.client_for(connector)
        return s3.head_object(
            Bucket=_settings(connector).get("bucketName", ""), Key=key, ChecksumMode="ENABLED"
        )

    def create_folder(self, connector: dict, folder_key: str) -> None:
        """Create a folder placeholder (zero-byte object with a trailing slash)."""
        key = folder_key if folder_key.endswith("/") else f"{folder_key}/"
        s3 = self.client_for(connector)
        s3.put_object(Bucket=_settings(connector).get("bucketName", ""), Key=key, Body=b"")
