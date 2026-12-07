"""DynamoDB adapter for storage roots (``domain/storage_roots.py``).

One row per root, ``PK TENANT#{t}#ROOT#{rootId}``, ``SK ROOT``, in the assets table. The
write is conditioned on ``config_rev``, so of two workers applying events for one root at
once only the newer revision lands and a redelivered event is a no-op. Reads are strongly
consistent: a root decides whether intake is accepted and which bucket a Location names.

Managed roots are not stored. :meth:`get` builds them from the deployment's bucket names
(``MANAGED_DERIVED_BUCKET``, ``MANAGED_MEDIA_ASSETS_BUCKET``); a deployment that does not
set one has no such root.
"""

from __future__ import annotations

import os

import boto3
from botocore.exceptions import ClientError
from domain.storage_roots import (
    MANAGED_BUCKET_ENV,
    MANAGED_ROOT_IDS,
    StorageRoot,
    managed_root,
)
from infra import keys
from infra.repositories import _clean, _strip_keys

_dynamodb = None


def _get_dynamodb():
    global _dynamodb
    if _dynamodb is None:
        _dynamodb = boto3.resource("dynamodb")
    return _dynamodb


class StorageRootRepository:
    def __init__(self, table_name: str) -> None:
        self._table = _get_dynamodb().Table(table_name)

    def get(self, tenant_id: str, root_id: str) -> StorageRoot | None:
        """The tenant's root, or ``None``. A managed root exists for every tenant."""
        if root_id in MANAGED_ROOT_IDS:
            bucket = os.environ.get(MANAGED_BUCKET_ENV[root_id], "")
            if not bucket:
                return None
            region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION", "")
            return managed_root(root_id, tenant_id, bucket=bucket, region=region)
        item = self._table.get_item(
            Key={"PK": keys.root_pk(tenant_id, root_id), "SK": keys.sk_root()},
            ConsistentRead=True,
        ).get("Item")
        return StorageRoot.from_item(_strip_keys(item)) if item else None

    def put_if_newer(self, root: StorageRoot) -> bool:
        """Store ``root`` unless one at the same or a newer ``config_rev`` is held.

        Returns ``False`` when the held root is as new or newer (nothing written).
        """
        if root.root_id in MANAGED_ROOT_IDS:
            raise ValueError(f"{root.root_id!r} is a managed root and is not stored")
        item = {
            "PK": keys.root_pk(root.tenant_id, root.root_id),
            "SK": keys.sk_root(),
            **root.as_item(),
        }
        try:
            self._table.put_item(
                Item=_clean(item),
                ConditionExpression="attribute_not_exists(PK) OR config_rev < :rev",
                ExpressionAttributeValues={":rev": root.config_rev},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
        return True
