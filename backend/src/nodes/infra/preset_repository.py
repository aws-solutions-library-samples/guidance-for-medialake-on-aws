"""DynamoDB repository for node presets.

Presets live in the existing ``{prefix}-{env}-nodes`` table as a
``PRESET#``-prefixed sort-key family — **no new GSI, no OpenSearch
index** (design doc):

- Latest pointer (all origins):
    PK = ``SYSTEM#NODES`` (system/platform) | ``TENANT#{tenantId}#NODES``
    SK = ``PRESET#{nodeId}#{presetId}``
- Immutable version (system/platform only):
    PK = ``SYSTEM#NODES``
    SK = ``PRESET#{nodeId}#{presetId}#VERSION#{semver}``

The preset-first SK makes both access patterns single partition queries:
per node (``begins_with(SK, 'PRESET#{nodeId}#')``) and the cross-node
library (``begins_with(SK, 'PRESET#')``).

Mutability follows origin: ``tenant`` presets are one mutable record —
edits bump a ``revision`` counter via an optimistic-lock conditional
write; ``system``/``platform`` version records are write-once (a second
put on an existing ``#VERSION#`` key fails conditionally).

Tenant isolation is absolute: tenant reads/writes always derive the
partition from the caller's tenant id — a cross-tenant preset read is
unrepresentable.

"""

from __future__ import annotations

import os
import re
import uuid
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.presets import NodePreset, NodePresetVersion, PresetOrigin

from shared_utilities.dynamo_utils import strip_dynamo_keys
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)

_dynamodb = boto3.resource("dynamodb")

_SYSTEM_PK = "SYSTEM#NODES"


class PresetConflictError(Exception):
    """Raised on optimistic-lock failure or duplicate immutable version."""


def system_partition() -> str:
    """Partition for system/platform presets (shared, distinguished by origin)."""
    return _SYSTEM_PK


def tenant_partition(tenant_id: str) -> str:
    """Partition for a tenant's own presets — tenant isolation boundary."""
    if not tenant_id:
        raise ValueError("tenant_id is required for tenant preset keys")
    return f"TENANT#{tenant_id}#NODES"


def preset_sk(node_id: str, preset_id: str) -> str:
    return f"PRESET#{node_id}#{preset_id}"


def preset_version_sk(node_id: str, preset_id: str, version: str) -> str:
    return f"PRESET#{node_id}#{preset_id}#VERSION#{version}"


def generate_preset_id(name: str) -> str:
    """Derive a kebab-case preset id from a display name + short suffix."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "preset"
    return f"{slug}-{uuid.uuid4().hex[:8]}"


def _partition_for(origin: PresetOrigin | str, tenant_id: str = "") -> str:
    if str(origin) == PresetOrigin.TENANT.value:
        return tenant_partition(tenant_id)
    return system_partition()


class PresetRepository:
    """DynamoDB repository for node presets on the nodes table."""

    def __init__(self, table_name: str | None = None) -> None:
        self._table_name = table_name or os.environ["NODES_TABLE_NAME"]
        self._table = _dynamodb.Table(self._table_name)

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    def get_preset(
        self,
        node_id: str,
        preset_id: str,
        *,
        tenant_id: str = "",
        include_deleted: bool = False,
    ) -> NodePreset | None:
        """Get a preset latest pointer, tenant partition first, then shared.

        Tenant partition is only consulted when ``tenant_id`` is given;
        the shared (system/platform) partition is always visible.

        Soft-deleted presets read as absent by default, so every existing caller
        (update, copy, publish, apply) keeps refusing to act on one. Pass
        ``include_deleted=True`` only where the deleted STATE is the answer the
        caller wants — the read-by-id route does, so a provenance chip can say
        "Transcode HD (deleted)" instead of "source no longer available".
        """
        if tenant_id:
            item = self._get_item(tenant_partition(tenant_id), preset_sk(node_id, preset_id))
            if item is not None:
                preset = NodePreset.model_validate(strip_dynamo_keys(item))
                return preset if include_deleted or not preset.deleted else None
        item = self._get_item(system_partition(), preset_sk(node_id, preset_id))
        if item is None:
            return None
        preset = NodePreset.model_validate(strip_dynamo_keys(item))
        return preset if include_deleted or not preset.deleted else None

    def get_version(self, node_id: str, preset_id: str, version: str) -> NodePresetVersion | None:
        """Get an immutable system/platform preset version record."""
        item = self._get_item(system_partition(), preset_version_sk(node_id, preset_id, version))
        if item is None:
            return None
        return NodePresetVersion.model_validate(strip_dynamo_keys(item))

    def list_versions(self, node_id: str, preset_id: str) -> list[NodePresetVersion]:
        """List immutable versions for a system/platform preset, newest first."""
        items = self._query_all(system_partition(), f"{preset_sk(node_id, preset_id)}#VERSION#")
        versions = [NodePresetVersion.model_validate(strip_dynamo_keys(i)) for i in items]
        versions.sort(key=lambda v: _semver_key(v.version), reverse=True)
        return versions

    def list_presets_for_node(
        self,
        node_id: str,
        *,
        tenant_id: str = "",
        include_deprecated: bool = False,
    ) -> list[NodePreset]:
        """Merged system + platform + caller-tenant presets for one node.

        Two clean partition queries (``begins_with(SK, 'PRESET#{nodeId}#')``);
        no GSI. Version child records are filtered out by entity_type.
        """
        presets = self._query_presets(system_partition(), f"PRESET#{node_id}#")
        if tenant_id:
            presets += self._query_presets(tenant_partition(tenant_id), f"PRESET#{node_id}#")
        if not include_deprecated:
            presets = [p for p in presets if not p.deprecated]
        return presets

    def list_library(
        self,
        *,
        tenant_id: str = "",
        include_deprecated: bool = False,
        limit: int = 50,
        exclusive_start_key: dict[str, Any] | None = None,
    ) -> tuple[list[NodePreset], dict[str, Any] | None]:
        """The caller-scoped cross-node library.

        Exactly one partition read: the tenant partition for tenant
        callers (``tenant_id`` set) or the shared system/platform
        partition for platform-admin callers (``tenant_id`` empty).
        Returns ``(presets, last_evaluated_key)`` for cursor pagination.
        """
        pk = tenant_partition(tenant_id) if tenant_id else system_partition()
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :prefix)",
            "FilterExpression": "entity_type = :et",
            "ExpressionAttributeValues": {
                ":pk": pk,
                ":prefix": "PRESET#",
                ":et": "NodePreset",
            },
            "Limit": max(limit, 1),
        }
        if exclusive_start_key:
            kwargs["ExclusiveStartKey"] = exclusive_start_key

        resp = self._table.query(**kwargs)
        presets = _visible_presets(resp.get("Items", []))
        if not include_deprecated:
            presets = [p for p in presets if not p.deprecated]
        return presets, resp.get("LastEvaluatedKey")

    # ------------------------------------------------------------------
    # Tenant writes (mutable, revision-counted)
    # ------------------------------------------------------------------

    def create_tenant_preset(self, preset: NodePreset, *, tenant_id: str) -> NodePreset:
        """Create a mutable tenant preset (revision 0, conditional put)."""
        now = utc_iso()
        preset.origin = PresetOrigin.TENANT
        preset.owner_tenant_id = tenant_id
        preset.revision = 0
        preset.latest_version = None
        preset.created_at = preset.created_at or now
        preset.updated_at = now

        item = {
            "PK": tenant_partition(tenant_id),
            "SK": preset_sk(preset.node_id, preset.preset_id),
            "entity_type": "NodePreset",
            **preset.model_dump(mode="json"),
        }
        try:
            self._table.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise PresetConflictError(
                    f"Preset '{preset.preset_id}' already exists for node '{preset.node_id}'"
                ) from exc
            raise
        return preset

    def update_tenant_preset(
        self,
        node_id: str,
        preset_id: str,
        updates: dict[str, Any],
        *,
        tenant_id: str,
        expected_revision: int | None = None,
    ) -> NodePreset | None:
        """Overwrite a tenant preset's metadata/configuration and bump ``revision``.

        Optimistic-lock conditional write: when ``expected_revision`` is
        provided the update fails with :class:`PresetConflictError` if the
        stored revision differs. Returns ``None`` when the preset does
        not exist.
        """
        allowed = {
            "name",
            "description",
            "icon",
            "node_version_range",
            "tags",
            "configuration",
            "partial",
            "deprecated",
        }
        fields = {k: v for k, v in updates.items() if k in allowed and v is not None}
        now = utc_iso()

        set_parts = ["#rev = #rev + :one", "#ua = :ua"]
        names = {"#rev": "revision", "#ua": "updated_at"}
        values: dict[str, Any] = {":one": 1, ":ua": now}
        for i, (k, v) in enumerate(fields.items()):
            set_parts.append(f"#f{i} = :v{i}")
            names[f"#f{i}"] = k
            values[f":v{i}"] = v

        condition = "attribute_exists(PK) AND (attribute_not_exists(#del) OR #del = :notdel)"
        names["#del"] = "deleted"
        values[":notdel"] = False
        if expected_revision is not None:
            condition += " AND #rev = :expected"
            values[":expected"] = expected_revision

        try:
            resp = self._table.update_item(
                Key={
                    "PK": tenant_partition(tenant_id),
                    "SK": preset_sk(node_id, preset_id),
                },
                UpdateExpression="SET " + ", ".join(set_parts),
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
                ConditionExpression=condition,
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                # Three ways to land here, and they are not the same answer:
                # gone, tombstoned, or a revision mismatch. A tombstone reads as
                # absent (404) rather than as a conflict — the caller cannot resolve
                # it by refetching and retrying, which is what 409 invites.
                existing = self._get_item(
                    tenant_partition(tenant_id), preset_sk(node_id, preset_id)
                )
                if existing is None or existing.get("deleted"):
                    return None
                raise PresetConflictError(
                    f"Revision conflict updating preset '{preset_id}'"
                ) from exc
            raise
        return NodePreset.model_validate(strip_dynamo_keys(resp["Attributes"]))

    def delete_tenant_preset(self, node_id: str, preset_id: str, *, tenant_id: str) -> bool:
        """Soft-delete a tenant preset by tombstoning it. False when absent.

        A tombstone, not a ``delete_item``: the record is what a pipeline
        instance's ``source_preset_id`` points at, and removing it left every such
        instance reporting "source no longer available" with nothing left to name
        what had been applied. See ``NodePreset.deleted``.

        Already-deleted returns False too, so a repeat delete is a 404 rather than a
        second success — the condition covers both cases in one write, so there is
        no read-then-write race.
        """
        try:
            self._table.update_item(
                Key={
                    "PK": tenant_partition(tenant_id),
                    "SK": preset_sk(node_id, preset_id),
                },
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

    def restore_tenant_preset(self, node_id: str, preset_id: str, *, tenant_id: str) -> bool:
        """Clear a tombstone. False when absent or not deleted.

        The counterpart to ``delete_tenant_preset``. A soft delete that cannot be
        undone is just a hard delete with extra storage, so the inverse ships with
        it rather than waiting for a lifecycle phase.
        """
        try:
            self._table.update_item(
                Key={
                    "PK": tenant_partition(tenant_id),
                    "SK": preset_sk(node_id, preset_id),
                },
                UpdateExpression="SET #del = :false, #ua = :now REMOVE #dela",
                ExpressionAttributeNames={
                    "#del": "deleted",
                    "#dela": "deleted_at",
                    "#ua": "updated_at",
                },
                ExpressionAttributeValues={":true": True, ":false": False, ":now": utc_iso()},
                ConditionExpression="attribute_exists(PK) AND #del = :true",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
        return True

    # ------------------------------------------------------------------
    # System/platform writes (immutable, versioned)
    # ------------------------------------------------------------------

    def publish_version(
        self,
        preset: NodePreset,
        version_record: NodePresetVersion,
        *,
        allow_pointer_overwrite: bool = True,
    ) -> None:
        """Publish an immutable ``#VERSION#`` record + move the latest pointer.

        The version put is write-once: publishing an existing version
        raises :class:`PresetConflictError` (immutability is structural,
        not conventional). Used by the platform publish API and the
        system catalog seeder.
        """
        now = utc_iso()
        version_item = {
            "PK": system_partition(),
            "SK": preset_version_sk(
                version_record.node_id,
                version_record.preset_id,
                version_record.version,
            ),
            "entity_type": "NodePresetVersion",
            **version_record.model_dump(mode="json"),
        }
        try:
            self._table.put_item(
                Item=version_item,
                ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise PresetConflictError(
                    f"Version '{version_record.version}' of preset "
                    f"'{version_record.preset_id}' already exists (immutable)"
                ) from exc
            raise

        preset.latest_version = version_record.version
        preset.updated_at = now
        preset.created_at = preset.created_at or now
        pointer_item = {
            "PK": system_partition(),
            "SK": preset_sk(preset.node_id, preset.preset_id),
            "entity_type": "NodePreset",
            **preset.model_dump(mode="json"),
        }
        if not allow_pointer_overwrite:
            self._table.put_item(
                Item=pointer_item,
                ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
            )
            return
        self._advance_pointer(pointer_item, version_record.version)

    def _advance_pointer(self, pointer_item: dict[str, Any], new_version: str) -> None:
        """Move the latest pointer, but only ever FORWARDS.

        The pointer write used to be an unconditional ``put_item``, which made the
        pointer's value depend on write ORDER rather than on version order. Two
        concurrent publishes could land versions 1.2.0 then 1.1.0 and leave the
        pointer on 1.1.0; the seeder hits the same thing whenever the manifest glob
        happens to visit an older node version last, silently regressing a preset's
        advertised latest.

        Compare-and-set on the pointer's own ``latest_version``: read it, skip the
        move when the stored version is already newer or equal, otherwise write
        conditional on the value we read. A lost race retries once against the fresh
        value; a second loss is logged and left alone, because the ``#VERSION#``
        record is already durably written either way and the pointer will be
        corrected by the next publish.
        """
        key = {"PK": pointer_item["PK"], "SK": pointer_item["SK"]}
        for _ in range(2):
            existing = self._get_item(key["PK"], key["SK"])
            current = (existing or {}).get("latest_version")
            if (
                existing is not None
                and current
                and _semver_key(str(current)) >= _semver_key(new_version)
            ):
                logger.info(
                    "Pointer already at a newer or equal version — not moving it",
                    extra={"sk": key["SK"], "stored": current, "publishing": new_version},
                )
                return
            try:
                if existing is None:
                    self._table.put_item(
                        Item=pointer_item,
                        ConditionExpression="attribute_not_exists(SK)",
                    )
                else:
                    self._table.put_item(
                        Item=pointer_item,
                        ConditionExpression="latest_version = :prev",
                        ExpressionAttributeValues={":prev": current},
                    )
                return
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                    raise
                logger.warning(
                    "Lost a pointer-move race; re-reading and retrying",
                    extra={"sk": key["SK"], "publishing": new_version},
                )
        logger.error(
            "Gave up moving the preset latest pointer after a second lost race — the "
            "version record is written; the next publish will correct the pointer",
            extra={"sk": key["SK"], "publishing": new_version},
        )

    def put_system_pointer(self, preset: NodePreset) -> None:
        """Overwrite a system/platform latest pointer, leaving version records alone.

        Narrow on purpose: the seeder uses it to refresh DISPLAY metadata (name,
        description, icon, tags, range) when the immutable ``#VERSION#`` body is
        unchanged and therefore correctly refuses to be rewritten. Comparing only
        `configuration` for idempotency meant a rename never reached the catalog.

        Not a general write path — use ``publish_version`` to introduce a version, and
        ``set_deprecated`` to toggle lifecycle.

        Stamps ``updated_at`` itself, like every other write here. It used to trust the
        caller, and the seeder's refresh rebuilds the pointer from the manifest where
        the field defaults to ``""``. That empty string reached the search index as
        ``null``, and the library read — which validates each hit back into a
        ``NodePreset`` whose ``updated_at`` is a ``str`` — then failed on the whole
        page: one refreshed preset turned every shared-scope listing into a 400.
        """
        item = preset.model_dump(mode="json")
        item["updated_at"] = utc_iso()
        if not item.get("created_at"):
            item["created_at"] = item["updated_at"]
        self._table.put_item(
            Item={
                "PK": system_partition(),
                "SK": preset_sk(preset.node_id, preset.preset_id),
                "entity_type": "NodePreset",
                **item,
            }
        )

    def set_deprecated(
        self,
        node_id: str,
        preset_id: str,
        deprecated: bool,
    ) -> NodePreset | None:
        """Toggle ``deprecated`` on a system/platform latest pointer."""
        try:
            resp = self._table.update_item(
                Key={"PK": system_partition(), "SK": preset_sk(node_id, preset_id)},
                UpdateExpression="SET #d = :d, #ua = :ua",
                ExpressionAttributeNames={"#d": "deprecated", "#ua": "updated_at"},
                ExpressionAttributeValues={":d": deprecated, ":ua": utc_iso()},
                ConditionExpression="attribute_exists(PK)",
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return None
            raise
        return NodePreset.model_validate(strip_dynamo_keys(resp["Attributes"]))

    def set_sunset(
        self,
        node_id: str,
        preset_id: str,
        *,
        sunset_at: str | None,
        sunset_note: str | None = None,
    ) -> NodePreset | None:
        """Announce (or cancel) a dated sunset on a system/platform latest pointer.

        Separate from :meth:`set_deprecated` because the two say different things and
        are used at different times: a sunset is an announcement made while the
        preset is still selectable, so people can migrate; deprecation is the act of
        withdrawing it. Collapsing them would make "announce" and "withdraw" the same
        button.

        A falsy ``sunset_at`` REMOVES both attributes rather than storing an empty
        string, so a cancelled announcement leaves no half-set state for a reader to
        interpret. ``sunset_note`` is only written alongside a date — a note with no
        date is an announcement with no deadline.

        Returns ``None`` when the pointer has vanished (the same contract as
        ``set_deprecated``), so the caller can answer 404 rather than report success.
        """
        if sunset_at:
            expression = "SET #sa = :sa, #sn = :sn, #ua = :ua"
            names = {
                "#sa": "sunset_at",
                "#sn": "sunset_note",
                "#ua": "updated_at",
            }
            values: dict[str, Any] = {
                ":sa": sunset_at,
                ":sn": sunset_note or "",
                ":ua": utc_iso(),
            }
        else:
            expression = "REMOVE #sa, #sn SET #ua = :ua"
            names = {"#sa": "sunset_at", "#sn": "sunset_note", "#ua": "updated_at"}
            values = {":ua": utc_iso()}

        try:
            resp = self._table.update_item(
                Key={"PK": system_partition(), "SK": preset_sk(node_id, preset_id)},
                UpdateExpression=expression,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
                ConditionExpression="attribute_exists(PK)",
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return None
            raise
        return NodePreset.model_validate(strip_dynamo_keys(resp["Attributes"]))

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _get_item(self, pk: str, sk: str) -> dict[str, Any] | None:
        resp = self._table.get_item(Key={"PK": pk, "SK": sk})
        return resp.get("Item")

    def _query_all(self, pk: str, sk_prefix: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :prefix)",
            "ExpressionAttributeValues": {":pk": pk, ":prefix": sk_prefix},
        }
        while True:
            resp = self._table.query(**kwargs)
            items.extend(resp.get("Items", []))
            lek = resp.get("LastEvaluatedKey")
            if not lek:
                return items
            kwargs["ExclusiveStartKey"] = lek

    def _query_presets(self, pk: str, sk_prefix: str) -> list[NodePreset]:
        """Preset pointers under a prefix, tombstones excluded."""
        return _visible_presets(self._query_all(pk, sk_prefix))


def _semver_key(version: str) -> tuple[int, int, int]:
    try:
        major, minor, patch = version.split(".")
        return (int(major), int(minor), int(patch))
    except (ValueError, AttributeError):
        return (0, 0, 0)


def _visible_presets(items: list[dict[str, Any]]) -> list[NodePreset]:
    """Parse raw items into preset pointers, dropping child records and tombstones.

    The single place visibility is decided for LIST reads. Every list path funnels
    through it — ``list_presets_for_node`` via ``_query_presets``, and
    ``list_library`` directly — because a per-route tombstone filter is how one read
    path eventually forgets and starts serving deleted presets into the builder's
    picker. Deprecation stays a caller-level choice (``include_deprecated``); delete
    does not, because there is no read that should offer a deleted preset for use.
    """
    presets: list[NodePreset] = []
    for item in items:
        if item.get("entity_type") != "NodePreset":
            continue
        preset = NodePreset.model_validate(strip_dynamo_keys(item))
        if preset.deleted:
            continue
        presets.append(preset)
    return presets
