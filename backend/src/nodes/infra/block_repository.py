"""DynamoDB repository for blocks — a ``BLOCK#``-prefixed sort-key family on the
nodes table, beside ``PRESET#``. No new table, no new GSI.

    PK = ``SYSTEM#NODES`` (system) | ``TENANT#{tenantId}#NODES`` (tenant)
    SK = ``BLOCK#{blockId}``

One partition query lists a scope's blocks (``begins_with(SK, 'BLOCK#')``); a
tenant read consults its own partition first and then the shared one, so system
blocks are visible everywhere and a tenant's own are only visible to it — the
same boundary presets draw.

Tombstones, not deletes: every member a block places records
``source_block_id``, and a hard delete would leave those instances pointing at
nothing. See ``PresetRepository.delete_tenant_preset`` for the reasoning; it is
the same here.
"""

from __future__ import annotations

import os
import re
import uuid
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.blocks import Block, BlockOrigin

from infra.preset_repository import system_partition, tenant_partition
from shared_utilities.dynamo_utils import floats_to_decimal, strip_dynamo_keys
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)

_dynamodb = boto3.resource("dynamodb")
_ENTITY = "Block"


class BlockConflictError(Exception):
    """Raised on a duplicate id or an optimistic-lock failure."""


def block_sk(block_id: str) -> str:
    return f"BLOCK#{block_id}"


def generate_block_id(name: str) -> str:
    """Kebab-case id from the display name plus a short suffix, like presets."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "block"
    return f"{slug}-{uuid.uuid4().hex[:8]}"


class BlockRepository:
    def __init__(self, table_name: str | None = None) -> None:
        self._table_name = table_name or os.environ["NODES_TABLE_NAME"]
        self._table = _dynamodb.Table(self._table_name)

    # -- reads -----------------------------------------------------------------

    def get_block(
        self, block_id: str, *, tenant_id: str = "", include_deleted: bool = False
    ) -> Block | None:
        """Tenant partition first (when a tenant is given), then shared."""
        if tenant_id:
            item = self._get_item(tenant_partition(tenant_id), block_sk(block_id))
            if item is not None:
                block = Block.model_validate(strip_dynamo_keys(item))
                return block if include_deleted or not block.deleted else None
        item = self._get_item(system_partition(), block_sk(block_id))
        if item is None:
            return None
        block = Block.model_validate(strip_dynamo_keys(item))
        return block if include_deleted or not block.deleted else None

    def list_blocks(self, *, tenant_id: str = "", include_deprecated: bool = False) -> list[Block]:
        """System blocks plus the caller tenant's own; tombstones excluded."""
        blocks = self._query_blocks(system_partition())
        if tenant_id:
            blocks += self._query_blocks(tenant_partition(tenant_id))
        if not include_deprecated:
            blocks = [b for b in blocks if not b.deprecated]
        blocks.sort(key=lambda b: (b.origin != BlockOrigin.SYSTEM, b.name.lower()))
        return blocks

    # -- writes ----------------------------------------------------------------

    def create_tenant_block(self, block: Block, *, tenant_id: str) -> Block:
        now = utc_iso()
        block.origin = BlockOrigin.TENANT
        block.owner_tenant_id = tenant_id
        block.revision = 0
        block.created_at = block.created_at or now
        block.updated_at = now
        try:
            self._table.put_item(
                # Member positions are floats, and boto3 refuses floats outright.
                Item=floats_to_decimal(
                    {
                        "PK": tenant_partition(tenant_id),
                        "SK": block_sk(block.block_id),
                        "entity_type": _ENTITY,
                        **block.model_dump(mode="json"),
                    }
                ),
                ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise BlockConflictError(f"Block '{block.block_id}' already exists") from exc
            raise
        return block

    def update_tenant_block(
        self,
        block: Block,
        *,
        tenant_id: str,
        expected_revision: int | None = None,
    ) -> Block | None:
        """Overwrite a tenant block and bump ``revision``, conditionally.

        Whole-record put rather than a SET expression: an update can replace
        members, edges, derived ports and presets together, and they are only
        meaningful as a set. ``None`` when the block is absent or tombstoned;
        ``BlockConflictError`` on a revision mismatch — the same three-way split
        the preset repository draws, for the same reason (a tombstone cannot be
        resolved by refetching, so it is a 404, not a 409).
        """
        stored = block.revision
        block.origin = BlockOrigin.TENANT
        block.owner_tenant_id = tenant_id
        block.revision = stored + 1
        block.updated_at = utc_iso()
        condition = "attribute_exists(PK) AND (attribute_not_exists(#del) OR #del = :notdel)"
        names = {"#del": "deleted"}
        values: dict[str, Any] = {":notdel": False}
        if expected_revision is not None:
            condition += " AND #rev = :expected"
            names["#rev"] = "revision"
            values[":expected"] = expected_revision
        try:
            self._table.put_item(
                Item=floats_to_decimal(
                    {
                        "PK": tenant_partition(tenant_id),
                        "SK": block_sk(block.block_id),
                        "entity_type": _ENTITY,
                        **block.model_dump(mode="json"),
                    }
                ),
                ConditionExpression=condition,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                existing = self._get_item(tenant_partition(tenant_id), block_sk(block.block_id))
                if existing is None or existing.get("deleted"):
                    return None
                raise BlockConflictError(
                    f"Revision conflict updating block '{block.block_id}'"
                ) from exc
            raise
        return block

    def delete_tenant_block(self, block_id: str, *, tenant_id: str) -> bool:
        """Tombstone. False when absent or already deleted (one conditional write)."""
        try:
            self._table.update_item(
                Key={"PK": tenant_partition(tenant_id), "SK": block_sk(block_id)},
                UpdateExpression="SET #del = :true, #dela = :now, #ua = :now",
                ExpressionAttributeNames={
                    "#del": "deleted",
                    "#dela": "deleted_at",
                    "#ua": "updated_at",
                },
                ExpressionAttributeValues={":true": True, ":false": False, ":now": utc_iso()},
                ConditionExpression=(
                    "attribute_exists(PK) AND (attribute_not_exists(#del) OR #del = :false)"
                ),
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def put_system_block(self, block: Block) -> None:
        """Overwrite a system block pointer — the seeder's write path.

        Stamps ``updated_at`` itself rather than trusting the caller, for the same
        reason ``put_system_pointer`` does: a manifest-built record defaults the
        field to ``""``, which reached the index as ``null`` and broke a listing.
        """
        item = block.model_dump(mode="json")
        item["origin"] = BlockOrigin.SYSTEM.value
        item["owner_tenant_id"] = None
        item["updated_at"] = utc_iso()
        if not item.get("created_at"):
            item["created_at"] = item["updated_at"]
        self._table.put_item(
            Item=floats_to_decimal(
                {
                    "PK": system_partition(),
                    "SK": block_sk(block.block_id),
                    "entity_type": _ENTITY,
                    **item,
                }
            )
        )

    # -- helpers ---------------------------------------------------------------

    def _get_item(self, pk: str, sk: str) -> dict[str, Any] | None:
        return self._table.get_item(Key={"PK": pk, "SK": sk}).get("Item")

    def _query_blocks(self, pk: str) -> list[Block]:
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :prefix)",
            "ExpressionAttributeValues": {":pk": pk, ":prefix": "BLOCK#"},
        }
        while True:
            resp = self._table.query(**kwargs)
            items.extend(resp.get("Items", []))
            lek = resp.get("LastEvaluatedKey")
            if not lek:
                break
            kwargs["ExclusiveStartKey"] = lek
        out: list[Block] = []
        for item in items:
            if item.get("entity_type") != _ENTITY:
                continue
            block = Block.model_validate(strip_dynamo_keys(item))
            if not block.deleted:
                out.append(block)
        return out
