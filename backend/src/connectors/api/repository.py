"""Repository for Connectors API.

Handles DynamoDB operations for connector CRUD, sync history,
version catalog, and human review records.

All DynamoDB business-attribute keys are snake_case; only the structural keys
(``PK``, ``SK``, ``GSI{1..5}{PK,SK}``) remain UPPERCASE. AWS SDK parameter
names (``UpdateExpression``, ``ExpressionAttributeNames``,
``ExpressionAttributeValues``) remain in their AWS-defined PascalCase.

"""

import base64
import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError
from domain import keys as _keys
from domain import webhook_lifecycle

# Canonical key builders shared with the worker Lambdas via the domain-connectors
# layer — the single source of truth so status/GSI2PK derivation cannot drift
# between writers (see domain/keys.py and TC-CN-DATA-001).
from domain.copy_target import (
    RECORD_CONNECTOR_FIELD,
    RECORD_PREFIX_FIELD,
    ConnectorTargeted,
    CopyTargetGone,
    find_copy_overlap,
)
from domain.human_review import can_transition
from domain.storage_identity import find_overlap
from shared_utilities.dynamo_utils import strip_dynamo_keys
from shared_utilities.outbox import OutboxEntry, outbox_table_name

from models import PreviousVersion, VersionCatalogEntry

logger = Logger(child=True)

MAX_PREVIOUS_VERSIONS = 10

#: The status a deleted connector's record (its tombstone) carries. Reads of one
#: connector treat it as absent, and no update rewrites it (see ``get_connector``).
DELETED_STATUS = "deleted"

# Reserved words that require ExpressionAttributeNames aliasing in DynamoDB
# UpdateExpressions. Keep this in sync with the DynamoDB reserved-words list
# for any attribute that ``update_connector`` may write. ``config`` and
# ``ownership`` are aliased as cheap insurance rather than because the list names them.
_RESERVED_WORDS: frozenset[str] = frozenset(
    {"name", "status", "prefix", "config", "ownership", "provisioning"}
)

#: Attributes stored exactly as given: the connector's declared settings keep the names
#: its type declares, so they are never snake-cased.
_VERBATIM_ATTRIBUTES: frozenset[str] = frozenset({"config"})

#: The record's ``webhook`` block is not mid-transition (or the transition is stale):
#: "No settings or status change during a transition".
_NOT_IN_TRANSITION = (
    "attribute_not_exists(webhook.#wh_state) "
    "OR NOT (webhook.#wh_state IN (:wh_activating, :wh_deactivating)) "
    "OR webhook.requested_at <= :wh_stale"
)
#: No run of the previous attempt holds a fresh lease ("The lease is per
#: attempt"): every write that mints an ``attempt_id`` waits for it.
_LEASE_FREE = "(attribute_not_exists(webhook.run_id) OR webhook.run_started_at < :wh_lease_stale)"
#: A deactivation may start: the subscription is committed, or its transition is stale
#: (the delete path's own form of the rule).
_MAY_DEACTIVATE = (
    "webhook.#wh_state IN (:wh_active, :wh_repairing, :wh_degraded) "
    "OR webhook.requested_at <= :wh_stale"
)


class WebhookTransitionRefused(Exception):
    """A conditional write found a store-webhook transition running: answer ``409``."""


def _camel_to_snake(name: str) -> str:
    """Convert a single camelCase / PascalCase identifier to snake_case.

    Pure ASCII splitter; leaves already-snake_case names (``"foo_bar"``) and
    lowercase-only names (``"foo"``) unchanged.
    """
    if "_" in name or name.islower():
        return name
    out: list[str] = []
    for i, ch in enumerate(name):
        if ch.isupper() and i > 0 and not name[i - 1].isupper():
            out.append("_")
        out.append(ch.lower())
    return "".join(out)


def _snake_case_dict(value: Any) -> Any:
    """Recursively rewrite every dict key (at any depth) to snake_case.

    Leaves non-dict / non-list values unchanged, except that floats become
    ``Decimal`` for DynamoDB. Used for the platform's own nested attributes
    (``health_check``, ``queue_stats``); a connector's ``config`` is stored
    verbatim instead (:func:`_verbatim`).
    """
    if isinstance(value, dict):
        return {_camel_to_snake(k): _snake_case_dict(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_snake_case_dict(v) for v in value]
    if isinstance(value, float):
        return Decimal(str(value))
    return value


def _verbatim(value: Any) -> Any:
    """``value`` with its keys untouched and its floats as ``Decimal`` for DynamoDB."""
    if isinstance(value, dict):
        return {k: _verbatim(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_verbatim(v) for v in value]
    if isinstance(value, float):
        return Decimal(str(value))
    return value


def _dynamodb_to_native(value: Any) -> Any:
    """Recursively restore DynamoDB numbers to JSON-native numeric types."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {key: _dynamodb_to_native(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_dynamodb_to_native(item) for item in value]
    return value


def _catalog_entry(item: dict[str, Any]) -> VersionCatalogEntry:
    """A version-catalog row as a model, its numbers JSON-native.

    DynamoDB hands every number back as ``Decimal``, and a catalog row carries the
    version's whole ``template`` — including declared defaults and bounds. A
    ``Decimal`` default is not a JSON Schema ``integer`` (so applying it would fail
    validation) and serializes as a string on the wire, so the row is converted once,
    here, before anything reads the declaration.
    """
    return VersionCatalogEntry(**_dynamodb_to_native(item))


def _parse_connector_semver(version: str) -> tuple[int, int, int]:
    """Parse an ``X.Y.Z`` connector version into a sortable ``(major, minor, patch)``.

    Tolerates a leading ``v`` and missing minor/patch components. Any value that
    cannot be parsed sorts lowest (``(-1, -1, -1)``) so a malformed catalog entry
    can never be selected as the latest version.
    """
    try:
        major, minor, patch, *_ = (version.strip().lstrip("v") + ".0.0").split(".")
        return (int(major), int(minor), int(patch))
    except (ValueError, IndexError):
        return (-1, -1, -1)


class VersionAlreadyPublished(Exception):
    """A version `{type}#{semver}` is already in the catalog (versions are immutable).

    Raised by ``publish_version`` when the conditional write finds an existing entry — a
    published version cannot be re-published.
    """

    def __init__(self, connector_type: str, version: str) -> None:
        self.connector_type = connector_type
        self.version = version
        super().__init__(f"Version {connector_type}#{version} is already published")


class ConnectorChanged(Exception):
    """The connector changed (its ``config_rev`` moved) since the caller read it."""

    def __init__(self, connector_id: str, expected_rev: int) -> None:
        self.connector_id = connector_id
        self.expected_rev = expected_rev
        super().__init__(
            f"Connector {connector_id} changed since it was read (config_rev {expected_rev}); "
            "read it again and retry"
        )


#: Builds the lifecycle events of a change from the connector record AFTER it.
RecordEvents = Callable[[dict[str, Any]], list[OutboxEntry]]


#: Rows read per page by :meth:`ConnectorRepository.delete_partition_rows`.
PARTITION_DELETE_PAGE = 500


class ConnectorRepository:
    """Repository for connector CRUD and related operations."""

    def __init__(
        self,
        connectors_table_name: str,
        version_table_name: str,
        human_review_table_name: str | None = None,
    ) -> None:
        self._dynamodb = boto3.resource("dynamodb")
        self._connectors_table = self._dynamodb.Table(connectors_table_name)
        self._version_table = self._dynamodb.Table(version_table_name)
        self._human_review_table = (
            self._dynamodb.Table(human_review_table_name) if human_review_table_name else None
        )

    # =========================================================================
    # Key builders
    # =========================================================================

    @staticmethod
    def _storage_registry_key(tenant_id: str, bucket: str) -> dict[str, str]:
        """The tenant's registry of connectors watching ``bucket`` (``roots``: id -> prefix).

        One item per tenant and bucket, so the overlap check is one consistent read and
        two creates on one bucket serialize on its ``rev``.
        """
        return {"PK": f"TENANT#{tenant_id}#STORAGE#{bucket}", "SK": "REGISTRY"}

    def storage_registered(self, tenant_id: str, bucket: str) -> tuple[dict[str, str], int]:
        """``(connector_id -> prefix, rev)`` for the tenant's connectors on ``bucket``."""
        item = (
            self._connectors_table.get_item(
                Key=self._storage_registry_key(tenant_id, bucket), ConsistentRead=True
            ).get("Item")
            or {}
        )
        return dict(item.get("roots") or {}), int(item.get("rev") or 0)

    def _copy_targets_key(self, tenant_id: str, target_id: str) -> dict[str, str]:
        """The connectors that copy into ``target_id`` (``roots``: copier id -> path).

        One item in the target's own partition, so a copier's create, a copier's delete
        and the target's delete serialize on it (:mod:`domain.copy_target`).
        """
        return {"PK": self._connector_pk(tenant_id, target_id), "SK": "COPY_TARGETS"}

    def copy_targets_registered(self, tenant_id: str, target_id: str) -> tuple[dict[str, str], int]:
        """``(copier id -> path, rev)`` for the connectors that copy into ``target_id``."""
        item = (
            self._connectors_table.get_item(
                Key=self._copy_targets_key(tenant_id, target_id), ConsistentRead=True
            ).get("Item")
            or {}
        )
        return dict(item.get("roots") or {}), int(item.get("rev") or 0)

    @staticmethod
    def storage_root(item: dict[str, Any]) -> tuple[str, str]:
        """``(bucket, prefix)`` an S3 connector watches: from its declared settings
        (``config``), or the top-level fields of a record that predates them."""
        config = item.get("config") if isinstance(item.get("config"), dict) else {}
        bucket = str(config.get("bucketName") or item.get("bucket_name") or "")
        prefix = str(config.get("prefix") or item.get("prefix") or "")
        return bucket, prefix

    @staticmethod
    def _connector_pk(tenant_id: str, connector_id: str) -> str:
        return _keys.connector_pk(tenant_id, connector_id)

    @staticmethod
    def _tenant_gsi1pk(tenant_id: str) -> str:
        return _keys.tenant_gsi1pk(tenant_id)

    @staticmethod
    def _status_gsi2pk(tenant_id: str, status: str) -> str:
        return _keys.status_gsi2pk(tenant_id, status)

    @staticmethod
    def _type_gsi3pk(tenant_id: str, connector_type: str) -> str:
        return _keys.type_gsi3pk(tenant_id, connector_type)

    # =========================================================================
    # Connector CRUD
    # =========================================================================

    def create_connector(
        self,
        tenant_id: str,
        connector_data: dict[str, Any],
        created_by: str,
        *,
        connector_id: str | None = None,
        extra_fields: dict[str, Any] | None = None,
        record_events: RecordEvents | None = None,
    ) -> dict[str, Any]:
        """Create a new connector record.

        ``connector_data`` carries ``name``, ``description``, ``connector_type`` and
        ``config`` — the settings already validated against the type's declaration,
        stored verbatim under the declared names (never case-converted). Internal
        callers may also set ``status``, ``status_message`` and ``ownership``.

        ``extra_fields`` (snake_case) are stored on the record as given: where the
        bucket is deployed (account, Region, satellite), decided before the create so the
        record, and ``ConnectorCreated``, are complete from the start. ``record_events``
        builds the events recorded with the create (the transactional outbox).
        ``connector_id`` is for a seeded connector, whose id is deterministic; an
        operator's connector gets a fresh one.

        An S3 connector (``bucketName`` / ``prefix`` in its settings) is registered in
        the tenant's storage registry for its bucket
        in the same transaction, conditioned on the registry not having changed since
        it was checked, so two connectors with overlapping storage can never both be
        created. The record starts at ``config_rev`` 1.

        A copying connector (``copy_target_connector_id`` / ``copy_target_prefix`` in
        ``extra_fields``) is registered on its target's ``COPY_TARGETS`` row the same way,
        and the transaction also requires the target to be live.

        Raises:
            StorageOverlap: the tenant already has a connector on overlapping storage.
            CopyTargetOverlap: another connector already copies into an overlapping path
                of the target.
            CopyTargetGone: the target was deleted meanwhile.
        """
        connector_id = connector_id or str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        connector_type = connector_data["connector_type"]
        status = connector_data.get("status", "active")

        item = {
            "PK": self._connector_pk(tenant_id, connector_id),
            "SK": "INFO",
            "connector_id": connector_id,
            "tenant_id": tenant_id,
            "name": connector_data["name"],
            "description": connector_data.get("description"),
            "connector_type": connector_type,
            "status": status,
            "status_message": connector_data.get("status_message"),
            # Who owns the connected system. "managed" means Media Lake deployed it (the
            # intake bucket): only the managed-intake seeder writes it, and it is what
            # makes the connector undeletable.
            "ownership": connector_data.get("ownership") or "customer",
            "config": _verbatim(connector_data.get("config") or {}),
            # Platform-owned version policy beside the declared settings (asset versions): retention, and whether a sync imports older S3 versions.
            "version_retention": _snake_case_dict(
                connector_data.get("version_retention") or connector_data.get("versionRetention")
            ),
            "import_history": bool(
                connector_data.get("import_history") or connector_data.get("importHistory")
            ),
            "health_check": {"status": "healthy", "last_check": now},
            "object_count": 0,
            "total_size": 0,
            "active_sync_job_id": "NONE",
            # Incremented by every change to the connector's configuration or state, so
            # a consumer of connector events can apply only newer ones.
            "config_rev": 1,
            "created_at": now,
            "created_by": created_by,
            "updated_at": now,
            # GSI keys (structural — MUST stay UPPERCASE)
            "GSI1PK": self._tenant_gsi1pk(tenant_id),
            "GSI1SK": f"CONNECTOR#{connector_id}",
            "GSI2PK": self._status_gsi2pk(tenant_id, status),
            "GSI2SK": f"CONNECTOR#{connector_id}",
            "GSI3PK": self._type_gsi3pk(tenant_id, connector_type),
            "GSI3SK": f"CONNECTOR#{connector_id}",
        }

        item.update(extra_fields or {})
        # Remove None values
        item = {k: v for k, v in item.items() if v is not None}
        outbox_puts = self._outbox_puts(record_events(item) if record_events else [])

        target_id = str(item.get(RECORD_CONNECTOR_FIELD) or "")
        if target_id:
            self._create_copier(tenant_id, item, target_id, outbox_puts)
            logger.info("Created connector", extra={"connector_id": connector_id})
            return _dynamodb_to_native(item)

        bucket, prefix = self.storage_root(item)
        if connector_type != "s3" or not bucket:
            self._connectors_table.meta.client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._connectors_table.name,
                            "Item": item,
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                    *outbox_puts,
                ]
            )
            logger.info("Created connector", extra={"connector_id": connector_id})
            return _dynamodb_to_native(item)

        registry_key = self._storage_registry_key(tenant_id, bucket)
        # The registry item must exist before an entry can be SET in its map. Creating
        # it (empty) changes no rev, so it cannot hide a concurrent registration.
        self._connectors_table.update_item(
            Key=registry_key,
            UpdateExpression=(
                "SET #roots = if_not_exists(#roots, :empty), #rev = if_not_exists(#rev, :zero), "
                "tenant_id = :tenant, bucket_name = :bucket"
            ),
            ExpressionAttributeNames={"#roots": "roots", "#rev": "rev"},
            ExpressionAttributeValues={
                ":empty": {},
                ":zero": 0,
                ":tenant": tenant_id,
                ":bucket": bucket,
            },
        )
        registered, rev = self.storage_registered(tenant_id, bucket)
        overlap = find_overlap(bucket=bucket, prefix=prefix, registered=registered)
        if overlap is not None:
            raise overlap
        try:
            self._connectors_table.meta.client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._connectors_table.name,
                            "Item": item,
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                    {
                        "Update": {
                            "TableName": self._connectors_table.name,
                            "Key": registry_key,
                            "UpdateExpression": "SET #roots.#cid = :prefix, #rev = :next",
                            # Unchanged since the overlap check, so nothing registered
                            # in between.
                            "ConditionExpression": "#rev = :rev",
                            "ExpressionAttributeNames": {
                                "#roots": "roots",
                                "#rev": "rev",
                                "#cid": connector_id,
                            },
                            "ExpressionAttributeValues": {
                                ":prefix": prefix,
                                ":rev": rev,
                                ":next": rev + 1,
                            },
                        }
                    },
                    *outbox_puts,
                ]
            )
        except ClientError as e:
            if e.response["Error"]["Code"] == "TransactionCanceledException":
                # Someone registered on this bucket between the check and the write.
                registered, _rev = self.storage_registered(tenant_id, bucket)
                overlap = find_overlap(bucket=bucket, prefix=prefix, registered=registered)
                if overlap is not None:
                    raise overlap from e
            raise
        logger.info("Created connector", extra={"connector_id": connector_id})
        return _dynamodb_to_native(item)

    @staticmethod
    def _outbox_puts(entries: list[OutboxEntry]) -> list[dict[str, Any]]:
        """The outbox rows for ``entries`` in a transaction's high-level item form.

        No outbox table configured (a local run or a unit test) records nothing; the
        deployed API carries ``OUTBOX_TABLE_NAME`` (pinned by an infra test).
        """
        name = outbox_table_name()
        if not entries or not name:
            return []
        return [
            {
                "Put": {
                    "TableName": name,
                    "Item": entry.item(),
                    "ConditionExpression": "attribute_not_exists(SK)",
                }
            }
            for entry in entries
        ]

    def apply_change(
        self,
        tenant_id: str,
        connector_id: str,
        updates: dict[str, Any],
        updated_by: str,
        *,
        current: dict[str, Any],
        record_events: RecordEvents,
        release_storage: bool = False,
    ) -> dict[str, Any]:
        """Apply an operator change with its lifecycle events, in one transaction.

        ``current`` is the record the caller read; the write is conditioned on its
        ``config_rev`` (incremented here), so the events, built from ``current`` with
        ``updates`` applied, describe exactly the state written. ``release_storage``
        marks a delete: it also removes the connector from its bucket's storage registry
        and frees its path on its copy target, and it is refused while other connectors
        copy into this one.

        Raises:
            ConnectorChanged: ``config_rev`` moved since ``current`` was read, or the
                connector is gone.
            ConnectorTargeted: a delete while other connectors copy into this one.
        """
        now = datetime.now(UTC).isoformat()
        expected = int(current.get("config_rev") or 0)
        # A record without config_rev is already revision 1 to its consumers (its events
        # and storage-root snapshot say so), so its first change is revision 2. Writing 1
        # would make that change's event look like a redelivery and be dropped as stale.
        next_rev = expected + 1 if expected else 2
        clean = {
            k: _verbatim(v) if k in _VERBATIM_ATTRIBUTES else _snake_case_dict(v)
            for k, v in updates.items()
            if v is not None
        }
        after = {**current, **clean, "config_rev": next_rev, "updated_at": now}
        after["updated_by"] = updated_by

        set_parts = [
            "updated_at = :updated_at",
            "updated_by = :updated_by",
            "config_rev = :next_rev",
        ]
        values: dict[str, Any] = {
            ":updated_at": now,
            ":updated_by": updated_by,
            ":next_rev": next_rev,
            ":expected_rev": expected,
        }
        names: dict[str, str] = {"#config_rev": "config_rev"}
        for key, value in clean.items():
            safe = f"#{key}" if key in _RESERVED_WORDS else key
            if safe != key:
                names[safe] = key
            set_parts.append(f"{safe} = :val_{key}")
            values[f":val_{key}"] = value
        if clean.get("status"):
            set_parts.append("GSI2PK = :gsi2pk")
            values[":gsi2pk"] = self._status_gsi2pk(tenant_id, clean["status"])
        condition = (
            "attribute_exists(PK) AND (#config_rev = :expected_rev OR "
            "(attribute_not_exists(#config_rev) AND :expected_rev = :zero_rev))"
        )
        values[":zero_rev"] = 0
        items: list[dict[str, Any]] = [
            {
                "Update": {
                    "TableName": self._connectors_table.name,
                    "Key": {"PK": self._connector_pk(tenant_id, connector_id), "SK": "INFO"},
                    "UpdateExpression": "SET " + ", ".join(set_parts),
                    "ConditionExpression": condition,
                    "ExpressionAttributeNames": names,
                    "ExpressionAttributeValues": values,
                }
            }
        ]
        bucket, _prefix = self.storage_root(current)
        if release_storage and bucket:
            registered, _rev = self.storage_registered(tenant_id, bucket)
            if connector_id in registered:
                items.append(
                    {
                        "Update": {
                            "TableName": self._connectors_table.name,
                            "Key": self._storage_registry_key(tenant_id, bucket),
                            "UpdateExpression": "REMOVE #roots.#cid SET #rev = #rev + :one",
                            "ExpressionAttributeNames": {
                                "#roots": "roots",
                                "#cid": connector_id,
                                "#rev": "rev",
                            },
                            "ExpressionAttributeValues": {":one": 1},
                        }
                    }
                )
        if release_storage:
            items.extend(self._copy_target_items(tenant_id, connector_id, current))
        items.extend(self._outbox_puts(record_events(after)))
        try:
            self._connectors_table.meta.client.transact_write_items(TransactItems=items)
        except ClientError as e:
            if e.response["Error"]["Code"] == "TransactionCanceledException":
                if release_storage:
                    copiers, _rev = self.copy_targets_registered(tenant_id, connector_id)
                    if copiers:
                        raise ConnectorTargeted(connector_id, list(copiers)) from e
                raise ConnectorChanged(connector_id, expected) from e
            raise
        return after

    def _create_copier(
        self, tenant_id: str, item: dict[str, Any], target_id: str, outbox_puts: list
    ) -> None:
        """Write a copying connector's record, registered on its target, in one transaction."""
        connector_id = item["connector_id"]
        prefix = str(item.get(RECORD_PREFIX_FIELD) or "")
        registry_key = self._copy_targets_key(tenant_id, target_id)
        self._connectors_table.update_item(
            Key=registry_key,
            UpdateExpression="SET #roots = if_not_exists(#roots, :empty), "
            "#rev = if_not_exists(#rev, :zero), tenant_id = :tenant",
            ExpressionAttributeNames={"#roots": "roots", "#rev": "rev"},
            ExpressionAttributeValues={":empty": {}, ":zero": 0, ":tenant": tenant_id},
        )
        registered, rev = self.copy_targets_registered(tenant_id, target_id)
        overlap = find_copy_overlap(target_id=target_id, prefix=prefix, registered=registered)
        if overlap is not None:
            raise overlap
        try:
            self._connectors_table.meta.client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._connectors_table.name,
                            "Item": item,
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                    {
                        "Update": {
                            "TableName": self._connectors_table.name,
                            "Key": registry_key,
                            "UpdateExpression": "SET #roots.#cid = :prefix, #rev = :next",
                            "ConditionExpression": "#rev = :rev",
                            "ExpressionAttributeNames": {
                                "#roots": "roots",
                                "#rev": "rev",
                                "#cid": connector_id,
                            },
                            "ExpressionAttributeValues": {
                                ":prefix": prefix,
                                ":rev": rev,
                                ":next": rev + 1,
                            },
                        }
                    },
                    {
                        "ConditionCheck": {
                            "TableName": self._connectors_table.name,
                            "Key": {"PK": self._connector_pk(tenant_id, target_id), "SK": "INFO"},
                            "ConditionExpression": "attribute_exists(PK) AND #s <> :deleted",
                            "ExpressionAttributeNames": {"#s": "status"},
                            "ExpressionAttributeValues": {":deleted": "deleted"},
                        }
                    },
                    *outbox_puts,
                ]
            )
        except ClientError as e:
            if e.response["Error"]["Code"] == "TransactionCanceledException":
                registered, _rev = self.copy_targets_registered(tenant_id, target_id)
                overlap = find_copy_overlap(
                    target_id=target_id, prefix=prefix, registered=registered
                )
                if overlap is not None:
                    raise overlap from e
                target = self.get_connector(target_id, tenant_id)
                if target is None:
                    raise CopyTargetGone(target_id) from e
            raise

    def _copy_target_items(
        self, tenant_id: str, connector_id: str, current: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """A delete's copy-target writes: refused while others copy into this connector,
        and this connector's own path freed on its target."""
        items: list[dict[str, Any]] = [
            {
                "ConditionCheck": {
                    "TableName": self._connectors_table.name,
                    "Key": self._copy_targets_key(tenant_id, connector_id),
                    "ConditionExpression": "attribute_not_exists(#roots) OR size(#roots) = :zero",
                    "ExpressionAttributeNames": {"#roots": "roots"},
                    "ExpressionAttributeValues": {":zero": 0},
                }
            }
        ]
        target_id = str(current.get(RECORD_CONNECTOR_FIELD) or "")
        if target_id:
            items.append(
                {
                    "Update": {
                        "TableName": self._connectors_table.name,
                        "Key": self._copy_targets_key(tenant_id, target_id),
                        "UpdateExpression": "REMOVE #roots.#cid SET #rev = #rev + :one",
                        "ConditionExpression": "attribute_exists(#rev)",
                        "ExpressionAttributeNames": {
                            "#roots": "roots",
                            "#cid": connector_id,
                            "#rev": "rev",
                        },
                        "ExpressionAttributeValues": {":one": 1},
                    }
                }
            )
        return items

    def release_storage(self, tenant_id: str, bucket: str, connector_id: str) -> None:
        """Remove a deleted connector from its bucket's registry, so a new connector may
        watch that storage. A connector that was never registered is a no-op."""
        if not bucket:
            return
        try:
            self._connectors_table.update_item(
                Key=self._storage_registry_key(tenant_id, bucket),
                UpdateExpression="REMOVE #roots.#cid SET #rev = #rev + :one",
                ConditionExpression="attribute_exists(#roots.#cid)",
                ExpressionAttributeNames={"#roots": "roots", "#cid": connector_id, "#rev": "rev"},
                ExpressionAttributeValues={":one": 1},
            )
        except ClientError as e:
            if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise

    def get_connector(
        self, connector_id: str, tenant_id: str | None = None
    ) -> dict[str, Any] | None:
        """Get connector record by ID (tenant-scoped key). A deleted connector is not found.

        Deletion keeps the record as a tombstone (status ``deleted``). Every route that
        acts on one connector reads it here, and acting on a tombstone did harm: enable,
        disable or a status PATCH moved triggers that no longer exist and rewrote its
        status, which listed the connector again with nothing behind it. A tombstone
        reads as absent, so those routes answer 404.
        """
        if not tenant_id:
            raise ValueError("get_connector needs the tenant id: connector keys are tenant-scoped")
        pk = self._connector_pk(tenant_id, connector_id)
        try:
            response = self._connectors_table.get_item(Key={"PK": pk, "SK": "INFO"})
            item = response.get("Item")
            if not item or item.get("status") == DELETED_STATUS:
                return None
            return _dynamodb_to_native(item)
        except ClientError as e:
            logger.error("Failed to get connector", extra={"error": str(e)})
            raise

    def list_connectors(
        self,
        tenant_id: str,
        status: str | None = None,
        connector_type: str | None = None,
        limit: int = 20,
        next_token: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """List connectors for a tenant with optional filters."""
        kwargs: dict[str, Any] = {"Limit": limit}

        if next_token:
            kwargs["ExclusiveStartKey"] = json.loads(base64.b64decode(next_token))

        if status:
            kwargs["IndexName"] = "GSI2"
            kwargs["KeyConditionExpression"] = Key("GSI2PK").eq(
                self._status_gsi2pk(tenant_id, status)
            )
        elif connector_type:
            kwargs["IndexName"] = "GSI3"
            kwargs["KeyConditionExpression"] = Key("GSI3PK").eq(
                self._type_gsi3pk(tenant_id, connector_type)
            )
        else:
            kwargs["IndexName"] = "GSI1"
            kwargs["KeyConditionExpression"] = Key("GSI1PK").eq(self._tenant_gsi1pk(tenant_id))

        try:
            response = self._connectors_table.query(**kwargs)
            items = [
                _dynamodb_to_native(i)
                for i in response.get("Items", [])
                if i.get("SK") == "INFO" or i.get("status") != "deleted"
            ]

            cursor = None
            if "LastEvaluatedKey" in response:
                cursor = base64.b64encode(
                    json.dumps(response["LastEvaluatedKey"]).encode()
                ).decode()

            return items, cursor
        except ClientError as e:
            logger.error("Failed to list connectors", extra={"error": str(e)})
            raise

    def claim_provisioning(
        self,
        tenant_id: str,
        connector_id: str,
        *,
        run_id: str,
        now_iso: str,
        fresh_block: dict[str, Any],
    ) -> bool:
        """Take the right to run a connector's provisioning once. ``False`` when it is not yours.

        Asynchronous invocation is at-least-once, and Lambda retries a crashed run, so two
        deliveries of the same request can arrive. The claim is a conditional write:

        * with ``run_id`` (the id the create or retry route minted into the record's
          ``provisioning`` block): the block must still be that run, still ``running``
          and not yet claimed, so a second delivery, a run that ended, a run the stall
          sweep failed and a request a newer retry replaced are all refused;
        * without one (the managed-intake seeder, which has no route): the record must
          carry no ``provisioning`` block yet, or a ``failed`` one. ``fresh_block`` is
          written whole.

        The claim stamps ``claimed_at`` on the block.
        """
        names = {"#p": "provisioning", "#s": "state"}
        if run_id:
            names.update({"#cl": "claimed_at", "#ru": "run_id"})
            condition = (
                "attribute_exists(PK) AND #p.#ru = :run_id AND #p.#s = :running "
                "AND attribute_not_exists(#p.#cl)"
            )
            values: dict[str, Any] = {":run_id": run_id, ":running": "running", ":now": now_iso}
            expression = "SET #p.#cl = :now"
        else:
            condition = (
                "attribute_exists(PK) AND (attribute_not_exists(#p) OR "
                "attribute_not_exists(#p.#s) OR #p.#s = :failed)"
            )
            values = {
                ":failed": "failed",
                ":block": _snake_case_dict({**fresh_block, "claimed_at": now_iso}),
            }
            expression = "SET #p = :block"
        try:
            self._connectors_table.update_item(
                Key={"PK": self._connector_pk(tenant_id, connector_id), "SK": "INFO"},
                UpdateExpression=expression,
                ConditionExpression=condition,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def update_connector(
        self,
        tenant_id: str,
        connector_id: str,
        updates: dict[str, Any],
        updated_by: str,
        *,
        expected_updated_at: str | None = None,
        webhook_guard: datetime | None = None,
        mints_webhook_attempt: bool = False,
        bump_config_rev: bool = False,
        record_events: RecordEvents | None = None,
        current: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Update connector fields.

        ``bump_config_rev`` increments ``config_rev`` in the same write: pass it for a
        change to the connector's configuration or state (an operator command), not for
        bookkeeping (sync locks, health, queue statistics, provisioning output).

        ``record_events`` (with ``current``, the record the caller read) records the
        change's lifecycle events in the same transaction (the outbox), conditioned on
        ``current``'s ``config_rev``, which it increments: the events describe exactly
        the state written. A concurrent change raises :class:`ConnectorChanged`.

        The caller MUST pass snake_case top-level attribute names in ``updates``.
        A nested platform attribute (a dict) is recursively normalized to
        snake_case; ``config`` — the connector's declared settings — is stored
        verbatim. Any attribute whose name is a DynamoDB reserved word is aliased
        through ``ExpressionAttributeNames``.

        ``webhook_guard`` (the current time) makes the write conditional on no
        store-webhook transition running: it raises
        :class:`WebhookTransitionRefused` when one began since the caller read the
        record. With ``mints_webhook_attempt`` the write also starts one (it carries a
        new ``webhook`` block), so it waits for a run lease the previous attempt still
        holds, and refuses a soft-deleted record.
        """
        kwargs = self._connector_update_kwargs(
            tenant_id,
            connector_id,
            updates,
            updated_by,
            expected_updated_at=expected_updated_at,
            webhook_guard=webhook_guard,
            mints_webhook_attempt=mints_webhook_attempt,
            bump_config_rev=bump_config_rev or record_events is not None,
            expected_config_rev=(
                int((current or {}).get("config_rev") or 0) if record_events is not None else None
            ),
        )
        if record_events is not None:
            return self._update_with_events(
                tenant_id,
                connector_id,
                kwargs,
                updates,
                updated_by,
                current=current or {},
                record_events=record_events,
                webhook_guard=webhook_guard,
            )
        try:
            response = self._connectors_table.update_item(**kwargs, ReturnValues="ALL_NEW")
            attributes = response.get("Attributes")
            return _dynamodb_to_native(attributes) if attributes else None
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                if webhook_guard is not None and self._connector_exists(tenant_id, connector_id):
                    raise WebhookTransitionRefused(connector_id) from e
                return None
            raise

    def _update_with_events(
        self,
        tenant_id: str,
        connector_id: str,
        kwargs: dict[str, Any],
        updates: dict[str, Any],
        updated_by: str,
        *,
        current: dict[str, Any],
        record_events: RecordEvents,
        webhook_guard: datetime | None,
    ) -> dict[str, Any]:
        """:meth:`update_connector`'s write with its outbox rows, in one transaction."""
        after = dict(current)
        for key, value in updates.items():
            if value is None:
                after.pop(key, None)
            else:
                after[key] = (
                    _verbatim(value) if key in _VERBATIM_ATTRIBUTES else _snake_case_dict(value)
                )
        after["config_rev"] = int(current.get("config_rev") or 0) + 1
        after["updated_at"] = kwargs["ExpressionAttributeValues"][":updated_at"]
        after["updated_by"] = updated_by
        items = [{"Update": {"TableName": self._connectors_table.name, **kwargs}}]
        items.extend(self._outbox_puts(record_events(after)))
        try:
            self._connectors_table.meta.client.transact_write_items(TransactItems=items)
        except ClientError as e:
            if e.response["Error"]["Code"] != "TransactionCanceledException":
                raise
            latest = self.get_connector(connector_id, tenant_id)
            if latest is None:
                return None  # type: ignore[return-value]
            if webhook_guard is not None and int(latest.get("config_rev") or 0) == int(
                current.get("config_rev") or 0
            ):
                raise WebhookTransitionRefused(connector_id) from e
            raise ConnectorChanged(connector_id, int(current.get("config_rev") or 0)) from e
        return after

    def _connector_exists(self, tenant_id: str, connector_id: str) -> bool:
        item = self._connectors_table.get_item(
            Key={"PK": self._connector_pk(tenant_id, connector_id), "SK": "INFO"},
            ConsistentRead=True,
            ProjectionExpression="PK",
        ).get("Item")
        return bool(item)

    def _connector_update_kwargs(
        self,
        tenant_id: str,
        connector_id: str,
        updates: dict[str, Any],
        updated_by: str,
        *,
        expected_updated_at: str | None = None,
        webhook_guard: datetime | None = None,
        mints_webhook_attempt: bool = False,
        webhook_condition: str | None = None,
        condition_values: dict[str, Any] | None = None,
        bump_config_rev: bool = False,
        expected_config_rev: int | None = None,
    ) -> dict[str, Any]:
        """The ``UpdateItem`` arguments of :meth:`update_connector` (also used inside a
        transaction). ``webhook_condition`` replaces the transition guard with another
        condition on the ``webhook`` block (the deactivation's, :meth:`begin_webhook_deactivation`)."""
        now = datetime.now(UTC).isoformat()
        pk = self._connector_pk(tenant_id, connector_id)

        # Build update expression
        set_parts = ["updated_at = :updated_at", "updated_by = :updated_by"]
        remove_parts: list[str] = []
        expr_values: dict[str, Any] = {":updated_at": now, ":updated_by": updated_by}
        expr_names: dict[str, str] = {}

        for key, value in updates.items():
            if key in _RESERVED_WORDS:
                safe_key = f"#{key}"
                expr_names[safe_key] = key
            else:
                safe_key = key
            if value is None:
                # None removes the attribute: how a cleared setting leaves the record.
                remove_parts.append(safe_key)
                continue
            placeholder = f":val_{key}"
            set_parts.append(f"{safe_key} = {placeholder}")
            expr_values[placeholder] = (
                _verbatim(value) if key in _VERBATIM_ATTRIBUTES else _snake_case_dict(value)
            )

        if bump_config_rev:
            set_parts.append("config_rev = if_not_exists(config_rev, :zero_rev) + :one_rev")
            expr_values[":zero_rev"] = 0
            expr_values[":one_rev"] = 1

        # Update GSI keys if status changed
        if "status" in updates and updates["status"]:
            new_status = updates["status"]
            set_parts.append("GSI2PK = :gsi2pk")
            expr_values[":gsi2pk"] = self._status_gsi2pk(tenant_id, new_status)

        update_expr = "SET " + ", ".join(set_parts)
        if remove_parts:
            update_expr += " REMOVE " + ", ".join(remove_parts)

        # Never onto a tombstone: the read before a route's write already refuses one
        # (``get_connector``); this closes the gap between the two, so a delete landing
        # while a pause moves its triggers cannot have its status rewritten.
        expr_names["#lifecycle_status"] = "status"
        expr_values[":deleted_status"] = DELETED_STATUS
        condition_expression = (
            "attribute_exists(PK) AND "
            "(attribute_not_exists(#lifecycle_status) OR #lifecycle_status <> :deleted_status)"
        )
        if expected_updated_at is not None:
            condition_expression += " AND updated_at = :expected_updated_at"
            expr_values[":expected_updated_at"] = expected_updated_at
        if expected_config_rev is not None:
            expr_names["#config_rev"] = "config_rev"
            condition_expression += (
                " AND (#config_rev = :expected_rev OR "
                "(attribute_not_exists(#config_rev) AND :expected_rev = :zero_rev))"
            )
            expr_values[":expected_rev"] = expected_config_rev
            expr_values[":zero_rev"] = 0
        if webhook_guard is not None or webhook_condition is not None:
            expr_names["#wh_state"] = "state"
            if webhook_condition is None:
                condition_expression += f" AND ({_NOT_IN_TRANSITION})"
                expr_values.update(
                    {
                        ":wh_activating": webhook_lifecycle.ACTIVATING,
                        ":wh_deactivating": webhook_lifecycle.DEACTIVATING,
                        ":wh_stale": webhook_lifecycle.stale_before(webhook_guard),
                    }
                )
            else:
                condition_expression += f" AND ({webhook_condition})"
                expr_values.update(condition_values or {})
            if mints_webhook_attempt or webhook_condition is not None:
                now_moment = webhook_guard or datetime.now(UTC)
                condition_expression += f" AND {_LEASE_FREE} AND #status <> :wh_deleted"
                expr_names["#status"] = "status"
                expr_values[":wh_lease_stale"] = webhook_lifecycle.lease_stale_before(now_moment)
                expr_values[":wh_deleted"] = "deleted"

        kwargs: dict[str, Any] = {
            "Key": {"PK": pk, "SK": "INFO"},
            "UpdateExpression": update_expr,
            "ExpressionAttributeValues": expr_values,
            "ConditionExpression": condition_expression,
        }
        if expr_names:
            kwargs["ExpressionAttributeNames"] = expr_names
        return kwargs

    def soft_delete_connector(
        self,
        tenant_id: str,
        connector_id: str,
        deleted_by: str,
        mode: str = "keep_assets",
    ) -> dict[str, Any] | None:
        """Soft-delete a connector by setting status to deleted."""
        now = datetime.now(UTC).isoformat()
        pk = self._connector_pk(tenant_id, connector_id)

        try:
            response = self._connectors_table.update_item(
                Key={"PK": pk, "SK": "INFO"},
                UpdateExpression=(
                    "SET #s = :deleted, updated_at = :now, updated_by = :by, "
                    "deleted_at = :now, deletion_mode = :mode, "
                    "GSI2PK = :gsi2pk, "
                    "config_rev = if_not_exists(config_rev, :zero) + :one"
                ),
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":deleted": "deleted",
                    ":now": now,
                    ":by": deleted_by,
                    ":mode": mode,
                    ":gsi2pk": self._status_gsi2pk(tenant_id, "deleted"),
                    ":zero": 0,
                    ":one": 1,
                },
                ConditionExpression="attribute_exists(PK) AND #s <> :deleted",
                ReturnValues="ALL_NEW",
            )
            return response.get("Attributes")
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return None
            raise

    # =========================================================================
    # Sources (connectors that declare ``sources``)
    # =========================================================================

    def watch_source(
        self,
        tenant_id: str,
        connector_id: str,
        source_ref: str,
        *,
        label: str | None,
        added_by: str,
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Write the ``SOURCE#`` row with status ``watching``. Idempotent.

        Watching an already-watched source keeps when and by whom it was first added;
        a ``label`` or ``config`` given replaces the stored one, an absent one keeps it.
        """
        now = datetime.now(UTC).isoformat()
        names = {"#s": "status"}
        values: dict[str, Any] = {
            ":ref": source_ref,
            ":watching": "watching",
            ":now": now,
            ":by": added_by,
        }
        expression = (
            "SET source_ref = :ref, #s = :watching, updated_at = :now, "
            "added_at = if_not_exists(added_at, :now), added_by = if_not_exists(added_by, :by)"
        )
        if label is not None:
            expression += ", #l = :label"
            names["#l"] = "label"
            values[":label"] = label
        if config is not None:
            expression += ", #c = :config"
            names["#c"] = "config"
            values[":config"] = _verbatim(config)
        response = self._connectors_table.update_item(
            Key={
                "PK": self._connector_pk(tenant_id, connector_id),
                "SK": f"SOURCE#{source_ref}",
            },
            UpdateExpression=expression,
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
            ReturnValues="ALL_NEW",
        )
        return _dynamodb_to_native(response.get("Attributes") or {})

    def get_source(
        self, tenant_id: str, connector_id: str, source_ref: str
    ) -> dict[str, Any] | None:
        """The ``SOURCE#`` row of one source, or None."""
        item = self._connectors_table.get_item(
            Key={
                "PK": self._connector_pk(tenant_id, connector_id),
                "SK": f"SOURCE#{source_ref}",
            },
            ConsistentRead=True,
        ).get("Item")
        return _dynamodb_to_native(item) if item else None

    def unwatch_source(self, tenant_id: str, connector_id: str, source_ref: str) -> bool:
        """Delete the ``SOURCE#`` row. True when there was one.

        The worker's ``SOURCESTATE#`` row is kept: watching the source again resumes
        from what was last reported, so a store whose retention moved the earliest
        segment forward does not report a later ``start`` than the asset already has.
        """
        response = self._connectors_table.delete_item(
            Key={
                "PK": self._connector_pk(tenant_id, connector_id),
                "SK": f"SOURCE#{source_ref}",
            },
            ReturnValues="ALL_OLD",
        )
        return bool(response.get("Attributes"))

    def get_source_state(
        self, tenant_id: str, connector_id: str, source_ref: str
    ) -> dict[str, Any] | None:
        """The worker's ``SOURCESTATE#`` row of one source, or None. Kept after an unwatch."""
        item = self._connectors_table.get_item(
            Key={
                "PK": self._connector_pk(tenant_id, connector_id),
                "SK": f"SOURCESTATE#{source_ref}",
            },
            ConsistentRead=True,
        ).get("Item")
        return _dynamodb_to_native(item) if item else None

    def put_source_scope(
        self,
        tenant_id: str,
        connector_id: str,
        source_ref: str,
        *,
        source_ids: list[str],
        flow_ids: list[str],
        playing_external_id: str,
        playing_flow_ids: list[str],
    ) -> None:
        """Store the scope a complete renditions snapshot reported on ``SOURCESTATE#``.

        One ``UpdateItem`` of the four scope fields and ``scope_reported_at`` only, so the
        worker's translation state and status fields beside them are never overwritten
        (the worker writes its own fields the same way, conditioned on its ``rev``).
        """
        self._connectors_table.update_item(
            Key={
                "PK": self._connector_pk(tenant_id, connector_id),
                "SK": f"SOURCESTATE#{source_ref}",
            },
            UpdateExpression=(
                "SET source_ref = :ref, renditions_scope_source_ids = :sources, "
                "flow_ids = :flows, playing_external_id = :playing, "
                "playing_flow_ids = :playing_flows, scope_reported_at = :now"
            ),
            ExpressionAttributeValues={
                ":ref": source_ref,
                ":sources": list(source_ids),
                ":flows": list(flow_ids),
                ":playing": playing_external_id,
                ":playing_flows": list(playing_flow_ids),
                ":now": datetime.now(UTC).isoformat(),
            },
        )

    def _source_rows(self, tenant_id: str, connector_id: str, prefix: str) -> list[dict]:
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(self._connector_pk(tenant_id, connector_id))
            & Key("SK").begins_with(prefix),
        }
        rows: list[dict] = []
        while True:
            page = self._connectors_table.query(**kwargs)
            rows.extend(page.get("Items", []))
            last = page.get("LastEvaluatedKey")
            if not last:
                return rows
            kwargs["ExclusiveStartKey"] = last

    def list_sources(
        self, tenant_id: str, connector_id: str
    ) -> list[tuple[dict[str, Any], dict[str, Any] | None]]:
        """Every watched source with the worker's state row (None before its first
        observation), ordered by ``sourceRef``.

        One query over both row kinds: ``SOURCE#`` and ``SOURCESTATE#`` both begin
        with ``SOURCE``. A state row without a ``SOURCE#`` row (an unwatched source)
        is left out.
        """
        sources: dict[str, dict] = {}
        states: dict[str, dict] = {}
        for row in self._source_rows(tenant_id, connector_id, "SOURCE"):
            sk = str(row.get("SK", ""))
            if sk.startswith("SOURCESTATE#"):
                states[sk[len("SOURCESTATE#") :]] = _dynamodb_to_native(row)
            elif sk.startswith("SOURCE#"):
                sources[sk[len("SOURCE#") :]] = _dynamodb_to_native(row)
        return [(sources[ref], states.get(ref)) for ref in sorted(sources)]

    def delete_source_rows(self, tenant_id: str, connector_id: str) -> int:
        """Delete every ``SOURCE#`` and ``SOURCESTATE#`` row of a connector (its deletion)."""
        rows = self._source_rows(tenant_id, connector_id, "SOURCE")
        with self._connectors_table.batch_writer() as batch:
            for row in rows:
                batch.delete_item(Key={"PK": row["PK"], "SK": row["SK"]})
        return len(rows)

    def is_deleted(self, tenant_id: str, connector_id: str) -> bool:
        """Whether the connector's record is a tombstone (status ``deleted``)."""
        item = self._connectors_table.get_item(
            Key={"PK": self._connector_pk(tenant_id, connector_id), "SK": "INFO"},
            ConsistentRead=True,
        ).get("Item")
        return bool(item) and item.get("status") == DELETED_STATUS

    def delete_partition_rows(
        self,
        tenant_id: str,
        connector_id: str,
        *,
        keep: Callable[[str], bool],
        out_of_time: Callable[[], bool] = lambda: False,
    ) -> tuple[int, bool]:
        """Delete the rows of the connector's partition whose ``SK`` ``keep`` refuses.

        A forced delete's removal of the worker's state rows, which its skipped clean-up
        would have removed (``domain.force_delete``). Keys only, a bounded page at a time;
        ``out_of_time`` is asked between pages. Answers ``(removed, done)``: ``done`` is
        false when time ran out with rows left, and a later call continues (the rows
        themselves are the progress).
        """
        pk = self._connector_pk(tenant_id, connector_id)
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(pk),
            "ProjectionExpression": "PK, SK",
            "Limit": PARTITION_DELETE_PAGE,
        }
        removed = 0
        with self._connectors_table.batch_writer() as batch:
            while True:
                page = self._connectors_table.query(**kwargs)
                for row in page.get("Items", []):
                    if keep(str(row["SK"])):
                        continue
                    batch.delete_item(Key={"PK": row["PK"], "SK": row["SK"]})
                    removed += 1
                last = page.get("LastEvaluatedKey")
                if not last:
                    return removed, True
                if out_of_time():
                    return removed, False
                kwargs["ExclusiveStartKey"] = last

    # =========================================================================
    # Sync History
    # =========================================================================

    def create_sync_record(
        self,
        tenant_id: str,
        connector_id: str,
        sync_type: str,
        triggered_by: str,
        triggered_by_email: str | None = None,
    ) -> dict[str, Any]:
        """Create a sync history record.

        ``triggered_by`` is the stable actor id (Cognito sub); the optional
        ``triggered_by_email`` is denormalized at trigger time so history
        surfaces can show a human-readable identity without a cross-domain
        user lookup (older rows lack it — readers must fall back to the sub).
        """
        sync_id = str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()

        item = {
            "PK": self._connector_pk(tenant_id, connector_id),
            "SK": f"SYNC#{now}",
            "sync_id": sync_id,
            "type": sync_type,
            "status": "running",
            "started_at": now,
            "stats": {
                "objects_processed": 0,
                "objects_created": 0,
                "objects_updated": 0,
                "objects_deleted": 0,
                "bytes_processed": 0,
                "errors": 0,
            },
            "triggered_by": triggered_by,
        }
        if triggered_by_email:
            item["triggered_by_email"] = triggered_by_email
        self._connectors_table.put_item(Item=item)
        return item

    def acquire_sync_lock(
        self,
        tenant_id: str,
        connector_id: str,
        job_id: str,
    ) -> bool:
        """Acquire sync lock using conditional write on ``active_sync_job_id``.

        Returns True if lock acquired, False if another sync is active.
        """
        pk = self._connector_pk(tenant_id, connector_id)
        now = datetime.now(UTC).isoformat()
        try:
            self._connectors_table.update_item(
                Key={"PK": pk, "SK": "INFO"},
                UpdateExpression=(
                    "SET active_sync_job_id = :jobId, #s = :syncing, updated_at = :now, "
                    "GSI2PK = :gsi2pk"
                ),
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":jobId": job_id,
                    ":syncing": "syncing",
                    ":now": now,
                    ":none": "NONE",
                    # Keep the status index in lockstep with the status attribute.
                    ":gsi2pk": self._status_gsi2pk(tenant_id, "syncing"),
                },
                ConditionExpression=(
                    "attribute_exists(PK) AND "
                    "(active_sync_job_id = :none OR attribute_not_exists(active_sync_job_id))"
                ),
            )
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def release_sync_lock(
        self,
        tenant_id: str,
        connector_id: str,
        status: str = "active",
        status_message: str | None = None,
    ) -> None:
        """Release sync lock by clearing ``active_sync_job_id``."""
        pk = self._connector_pk(tenant_id, connector_id)
        now = datetime.now(UTC).isoformat()
        # Keep GSI2PK in lockstep with the status we're restoring.
        set_parts = (
            "SET active_sync_job_id = :none, #s = :status, updated_at = :now, GSI2PK = :gsi2pk"
        )
        remove_parts = ""
        expr_values: dict[str, Any] = {
            ":none": "NONE",
            ":status": status,
            ":now": now,
            ":gsi2pk": self._status_gsi2pk(tenant_id, status),
        }
        expr_names = {"#s": "status"}
        if status_message:
            set_parts += ", status_message = :msg"
            expr_values[":msg"] = status_message
        else:
            remove_parts = " REMOVE status_message"
        update_expr = set_parts + remove_parts

        try:
            self._connectors_table.update_item(
                Key={"PK": pk, "SK": "INFO"},
                UpdateExpression=update_expr,
                ExpressionAttributeNames=expr_names,
                ExpressionAttributeValues=expr_values,
            )
        except ClientError as e:
            logger.error("Failed to release sync lock", extra={"error": str(e)})
            raise

    def list_sync_history(
        self,
        tenant_id: str,
        connector_id: str,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """List sync history for a connector (most recent first)."""
        pk = self._connector_pk(tenant_id, connector_id)
        try:
            response = self._connectors_table.query(
                KeyConditionExpression=(Key("PK").eq(pk) & Key("SK").begins_with("SYNC#")),
                ScanIndexForward=False,
                Limit=limit,
            )
            return response.get("Items", [])
        except ClientError as e:
            logger.error("Failed to list sync history", extra={"error": str(e)})
            return []

    def mark_sync_record(
        self,
        tenant_id: str,
        connector_id: str,
        sync_id: str,
        status: str,
        stats: dict[str, Any] | None = None,
    ) -> None:
        """Reconcile a ``SYNC#`` history row to a terminal status.

        The ``SYNC#`` row is created at trigger time with status ``running``;
        this closes it out (e.g. on cancel) so sync history does not stay stuck.
        The row is located by ``sync_id`` because its ``SK`` embeds the start
        timestamp, not the id. ``stats`` is optional — when omitted the existing
        stats are left untouched.
        """
        pk = self._connector_pk(tenant_id, connector_id)
        now = datetime.now(UTC).isoformat()
        try:
            response = self._connectors_table.query(
                KeyConditionExpression=(Key("PK").eq(pk) & Key("SK").begins_with("SYNC#")),
                ScanIndexForward=False,
                Limit=50,
            )
            for row in response.get("Items", []):
                if row.get("sync_id") != sync_id:
                    continue
                update_expr = "SET #s = :status, completed_at = :now"
                expr_values: dict[str, Any] = {":status": status, ":now": now}
                if stats is not None:
                    update_expr += ", stats = :stats"
                    expr_values[":stats"] = stats
                self._connectors_table.update_item(
                    Key={"PK": pk, "SK": row["SK"]},
                    UpdateExpression=update_expr,
                    ExpressionAttributeNames={"#s": "status"},
                    ExpressionAttributeValues=expr_values,
                )
                return
            logger.warning(
                "No SYNC# history row found to reconcile",
                extra={"connector_id": connector_id, "sync_id": sync_id},
            )
        except ClientError as e:
            logger.error("Failed to mark sync record", extra={"error": str(e)})

    # =========================================================================
    # Human Review
    # =========================================================================

    def get_breaker_state(self, tenant_id: str, connector_id: str) -> dict[str, Any] | None:
        """Read the persisted Asset Service circuit-breaker snapshot.

        The Worker snapshots its breaker to the shared Human Review table
        (``SK=BREAKER#ASSET_SERVICE``) on transitions; the API reads it to render the
        fleet-visible breaker state and gate replay/bulk actions. None when never tripped.
        """
        if not self._human_review_table:
            return None
        pk = self._connector_pk(tenant_id, connector_id)
        try:
            resp = self._human_review_table.get_item(Key={"PK": pk, "SK": "BREAKER#ASSET_SERVICE"})
            item = resp.get("Item")
            return strip_dynamo_keys(item) if item else None
        except ClientError:
            return None

    def get_human_review_count(self, tenant_id: str, connector_id: str) -> int:
        """Get count of pending human review items for a connector."""
        if not self._human_review_table:
            return 0
        pk = self._connector_pk(tenant_id, connector_id)
        try:
            # Scope to HUMAN_REVIEW# SKs — the connector PK also holds the BREAKER# item.
            response = self._human_review_table.query(
                KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with("HUMAN_REVIEW#"),
                Select="COUNT",
            )
            return response.get("Count", 0)
        except ClientError:
            return 0

    def list_human_review_events(
        self,
        tenant_id: str,
        connector_id: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """List human review events, optionally filtered by connector."""
        if not self._human_review_table:
            return []
        try:
            if connector_id:
                pk = self._connector_pk(tenant_id, connector_id)
                response = self._human_review_table.query(
                    KeyConditionExpression=Key("PK").eq(pk)
                    & Key("SK").begins_with("HUMAN_REVIEW#"),
                    ScanIndexForward=False,
                    Limit=limit,
                )
            else:
                response = self._human_review_table.query(
                    IndexName="GSI1",
                    KeyConditionExpression=Key("GSI1PK").eq(f"TENANT#{tenant_id}"),
                    ScanIndexForward=False,
                    Limit=limit,
                )
            return response.get("Items", [])
        except ClientError as e:
            logger.error("Failed to list human review events", extra={"error": str(e)})
            return []

    def query_human_review(
        self,
        tenant_id: str,
        *,
        connector_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Cursor-paginated Human-Review query.

        Per-connector (PK) or tenant-wide (GSI1). An optional ``status`` FilterExpression is
        applied at the DB; finer filters (errorCode/origin/…) are applied in-app by the caller.
        Returns (items, next_cursor) — an opaque base64 cursor for the next page.
        """
        if not self._human_review_table:
            return [], None
        kwargs: dict[str, Any] = {"Limit": limit, "ScanIndexForward": False}
        if connector_id:
            kwargs["KeyConditionExpression"] = Key("PK").eq(
                self._connector_pk(tenant_id, connector_id)
            ) & Key("SK").begins_with("HUMAN_REVIEW#")
        else:
            kwargs["IndexName"] = "GSI1"
            kwargs["KeyConditionExpression"] = Key("GSI1PK").eq(self._tenant_gsi1pk(tenant_id))
        if status:
            kwargs["FilterExpression"] = Attr("status").eq(status)
        if cursor:
            try:
                kwargs["ExclusiveStartKey"] = json.loads(base64.b64decode(cursor))
            except (ValueError, TypeError):
                pass
        try:
            resp = self._human_review_table.query(**kwargs)
        except ClientError as e:
            logger.error("Failed to query human review", extra={"error": str(e)})
            return [], None
        items = resp.get("Items", [])
        next_cursor = None
        if "LastEvaluatedKey" in resp:
            next_cursor = base64.b64encode(json.dumps(resp["LastEvaluatedKey"]).encode()).decode()
        return items, next_cursor

    def collect_human_review_matching(
        self,
        tenant_id: str,
        *,
        connector_id: str | None = None,
        cap: int = 500,
    ) -> list[dict[str, Any]]:
        """Collect ALL Human-Review items (up to ``cap``) for server-side select-all.

        Pages the connector/tenant partition internally; the caller applies the in-app filter
        (``dlq_bulk.matches_filter``) to the returned items. Bounded by ``cap`` so a large DLQ
        stays responsive.
        """
        if not self._human_review_table:
            return []
        items: list[dict[str, Any]] = []
        start_key: dict | None = None
        while len(items) < cap:
            kwargs: dict[str, Any] = {"Limit": min(200, cap - len(items))}
            if connector_id:
                kwargs["KeyConditionExpression"] = Key("PK").eq(
                    self._connector_pk(tenant_id, connector_id)
                ) & Key("SK").begins_with("HUMAN_REVIEW#")
            else:
                kwargs["IndexName"] = "GSI1"
                kwargs["KeyConditionExpression"] = Key("GSI1PK").eq(self._tenant_gsi1pk(tenant_id))
            if start_key:
                kwargs["ExclusiveStartKey"] = start_key
            try:
                resp = self._human_review_table.query(**kwargs)
            except ClientError as e:
                logger.error("Failed to collect human review", extra={"error": str(e)})
                break
            items.extend(resp.get("Items", []))
            start_key = resp.get("LastEvaluatedKey")
            if not start_key:
                break
        return items[:cap]

    def get_human_review_event(
        self, tenant_id: str, connector_id: str, event_sk: str
    ) -> dict[str, Any] | None:
        """Get a specific human review event."""
        if not self._human_review_table:
            return None
        pk = self._connector_pk(tenant_id, connector_id)
        try:
            response = self._human_review_table.get_item(Key={"PK": pk, "SK": event_sk})
            item = response.get("Item")
            return strip_dynamo_keys(item) if item else None
        except ClientError:
            return None

    def delete_human_review_event(self, tenant_id: str, connector_id: str, event_sk: str) -> bool:
        """Delete a human review event (after replay or discard)."""
        if not self._human_review_table:
            return False
        pk = self._connector_pk(tenant_id, connector_id)
        try:
            self._human_review_table.delete_item(Key={"PK": pk, "SK": event_sk})
            return True
        except ClientError:
            return False

    def upsert_human_review(self, item: dict[str, Any]) -> None:
        """Idempotently converge a Human Review item on its deterministic natural key.

        The Worker (terminal, direct) and the redrive worker (retryable, exhausted) both
        write the SAME ``{PK, SK}`` for a given failed object, so this must NOT create a
        duplicate: ``first_seen_at`` / ``status`` / identity fields are preserved via
        ``if_not_exists`` while ``last_seen_at`` refreshes, ``attempt_count`` increments,
        and ``retry_history`` accumulates (convergence).
        """
        if not self._human_review_table:
            return
        key = {"PK": item["PK"], "SK": item["SK"]}
        history_entry = (item.get("retry_history") or [{}])[-1]
        # Fields set once (creation), preserved on convergence.
        set_once = {
            "GSI1PK": item["GSI1PK"],
            "GSI1SK": item["GSI1SK"],
            "tenant_id": item["tenant_id"],
            "connector_id": item["connector_id"],
            "storage_uri": item["storage_uri"],
            "failure_class": item["failure_class"],
            "origin": item["origin"],
            "first_seen_at": item["first_seen_at"],
            "ttl": item["ttl"],
            "st": item["status"],  # #s alias; only set on first write
        }
        # Fields refreshed on every write (latest failure wins).
        set_always = {
            "failure_type": item["failure_type"],
            "error_code": item["error_code"],
            "retryability": item["retryability"],
            "severity": item["severity"],
            "taxonomy_version": item["taxonomy_version"],
            "last_seen_at": item["last_seen_at"],
            "original_event": item.get("original_event"),
        }
        # ``ttl`` and ``status`` are DynamoDB reserved words — alias them.
        expr_names = {"#s": "status", "#ttl": "ttl"}

        def _name(attr: str) -> str:
            return "#ttl" if attr == "ttl" else attr

        set_parts = [f"{_name(k)} = if_not_exists({_name(k)}, :{k})" for k in set_once if k != "st"]
        set_parts.append("#s = if_not_exists(#s, :st)")
        set_parts += [f"{k} = :{k}" for k in set_always]
        set_parts.append("attempt_count = if_not_exists(attempt_count, :zero) + :one")
        set_parts.append("retry_history = list_append(if_not_exists(retry_history, :empty), :h)")

        expr_values: dict[str, Any] = {f":{k}": v for k, v in set_once.items() if k != "st"}
        expr_values[":st"] = set_once["st"]
        expr_values.update({f":{k}": v for k, v in set_always.items()})
        expr_values.update({":zero": 0, ":one": 1, ":empty": [], ":h": [history_entry]})

        self._human_review_table.update_item(
            Key=key,
            UpdateExpression="SET " + ", ".join(set_parts),
            ExpressionAttributeNames=expr_names,
            ExpressionAttributeValues=expr_values,
        )

    def update_human_review_status(
        self,
        tenant_id: str,
        connector_id: str,
        event_sk: str,
        status: str,
        resolved_by: str,
        reason: str | None = None,
    ) -> dict[str, Any] | None:
        """Transition a Human Review item's status under optimistic concurrency.

        The write is guarded by a ``ConditionExpression`` so only a legal state-machine
        transition (``pending → replaying → resolved | discarded``) from the CURRENT stored
        status succeeds — a concurrent modify-and-replay/discard/redrive cannot race it.
        Returns ``None`` when the transition is illegal or the item is gone.
        """
        if not self._human_review_table:
            return None
        pk = self._connector_pk(tenant_id, connector_id)
        now = datetime.now(UTC).isoformat()
        # Only current states from which ``status`` is a legal next state may transition.
        allowed_current = [s for s in ("pending", "replaying") if can_transition(s, status)]
        if not allowed_current:
            logger.warning(
                "Rejected illegal Human Review transition",
                extra={"target": status, "sk": event_sk},
            )
            return None
        try:
            update_expr = "SET #s = :status, resolved_at = :now, resolved_by = :by"
            expr_values: dict[str, Any] = {":status": status, ":now": now, ":by": resolved_by}
            expr_names = {"#s": "status"}
            if reason:
                update_expr += ", discard_reason = :reason"
                expr_values[":reason"] = reason
            for i, cur in enumerate(allowed_current):
                expr_values[f":cur{i}"] = cur

            response = self._human_review_table.update_item(
                Key={"PK": pk, "SK": event_sk},
                UpdateExpression=update_expr,
                ConditionExpression="attribute_exists(PK) AND #s IN ("
                + ", ".join(f":cur{i}" for i in range(len(allowed_current)))
                + ")",
                ExpressionAttributeNames=expr_names,
                ExpressionAttributeValues=expr_values,
                ReturnValues="ALL_NEW",
            )
            return response.get("Attributes")
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                logger.warning(
                    "Human Review transition lost optimistic-concurrency race",
                    extra={"target": status, "sk": event_sk},
                )
                return None
            return None

    # =========================================================================
    # Version Catalog (delegated from ConnectorVersionRepository)
    # =========================================================================

    def publish_version(self, entry: VersionCatalogEntry) -> None:
        """Publish an immutable version to the catalog.

        Conditional ``put_item`` (``attribute_not_exists(SK)``) so a published
        ``{type}#{semver}`` can never be re-published (raises :class:`VersionAlreadyPublished`).
        Records the immutable artifact reference (s3_bucket/s3_key/s3_location/s3_hash),
        release notes, and the author-supplied ``breaking`` flag. This is the API publish
        path — distinct from (and stricter than) the CodeBuild build-time UPSERT.
        """
        item = {
            "PK": "VERSION",
            "SK": f"{entry.connector_type}#{entry.version}",
            "GSI1PK": f"TYPE#{entry.connector_type}",
            "GSI1SK": f"RELEASED#{entry.release_date}#{entry.version}",
            **entry.model_dump(),
        }
        try:
            self._version_table.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(SK)",
            )
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise VersionAlreadyPublished(entry.connector_type, entry.version) from e
            logger.error("Failed to publish version", extra={"error": str(e)})
            raise

    def get_version_from_catalog(
        self, connector_type: str, version: str
    ) -> VersionCatalogEntry | None:
        """Get specific version from catalog."""
        try:
            response = self._version_table.get_item(
                Key={"PK": "VERSION", "SK": f"{connector_type}#{version}"}
            )
            item = response.get("Item")
            return _catalog_entry(item) if item else None
        except ClientError as e:
            logger.error("Failed to get version", extra={"error": str(e)})
            raise

    def get_latest_version(self, connector_type: str) -> VersionCatalogEntry | None:
        """Return the highest **semantic version** available for a connector type.

        "Latest" means the highest semver, NOT the most recently built. The catalog's
        ``GSI1SK`` (``RELEASED#<release day>#<version>``) orders by release day, which
        only tracks semver order when versions are released one per day. Several
        versions released the same day (e.g. retaining older versions so a connector
        can be rolled back) share the day, so ordering by ``GSI1SK`` can pick a lower
        semver as "latest" — which would make new connectors provision an older
        version. We therefore fetch every version for
        the type and select the max by parsed semver. The catalog retains only a handful
        of versions per type, so the scan is cheap.
        """
        try:
            key_condition = Key("GSI1PK").eq(f"TYPE#{connector_type}")
            response = self._version_table.query(
                IndexName="GSI1",
                KeyConditionExpression=key_condition,
            )
            items = list(response.get("Items", []))
            while "LastEvaluatedKey" in response:
                response = self._version_table.query(
                    IndexName="GSI1",
                    KeyConditionExpression=key_condition,
                    ExclusiveStartKey=response["LastEvaluatedKey"],
                )
                items.extend(response.get("Items", []))
            available = [item for item in items if item.get("status") == "available"]
            if not available:
                return None
            latest = max(
                available,
                key=lambda item: _parse_connector_semver(str(item.get("version", ""))),
            )
            return _catalog_entry(latest)
        except ClientError as e:
            logger.error("Failed to get latest version", extra={"error": str(e)})
            raise

    def list_latest_versions(self) -> list[VersionCatalogEntry]:
        """The highest-semver *available* version of every connector type in the catalog.

        One query over the ``VERSION`` partition — the catalog holds a handful of
        versions per type — grouped by type, with the same semver rule as
        :meth:`get_latest_version`. Ordered by type, so the answer is stable.
        """
        try:
            key_condition = Key("PK").eq("VERSION")
            response = self._version_table.query(KeyConditionExpression=key_condition)
            items = list(response.get("Items", []))
            while "LastEvaluatedKey" in response:
                response = self._version_table.query(
                    KeyConditionExpression=key_condition,
                    ExclusiveStartKey=response["LastEvaluatedKey"],
                )
                items.extend(response.get("Items", []))
        except ClientError as e:
            logger.error("Failed to list catalog versions", extra={"error": str(e)})
            raise
        newest: dict[str, dict[str, Any]] = {}
        for item in items:
            if item.get("status") != "available" or not item.get("connector_type"):
                continue
            kind = str(item["connector_type"])
            current = newest.get(kind)
            if current is None or _parse_connector_semver(
                str(item.get("version", ""))
            ) > _parse_connector_semver(str(current.get("version", ""))):
                newest[kind] = item
        return [_catalog_entry(newest[kind]) for kind in sorted(newest)]

    def update_connector_version(
        self,
        connector_id: str,
        new_version: str,
        deployed_by: str,
        previous_version: str | None = None,
        tenant_id: str | None = None,
    ) -> dict[str, Any]:
        """Update connector with new deployed version."""
        now = datetime.now(UTC).isoformat()

        if tenant_id:
            pk = self._connector_pk(tenant_id, connector_id)
        else:
            pk = f"CONNECTOR#{connector_id}"

        set_parts = [
            "deployed_version = :newVersion",
            "version_deployed_at = :deployedAt",
            "version_deployed_by = :deployedBy",
            "updated_at = :updatedAt",
        ]
        expr_values: dict[str, Any] = {
            ":newVersion": new_version,
            ":deployedAt": now,
            ":deployedBy": deployed_by,
            ":updatedAt": now,
        }

        if previous_version:
            set_parts.append(
                "previous_versions = list_append("
                "if_not_exists(previous_versions, :emptyList), :prevVersion)"
            )
            expr_values[":emptyList"] = []
            expr_values[":prevVersion"] = [
                {
                    "version": previous_version,
                    "deployed_at": now,
                    "deployed_by": deployed_by,
                }
            ]

        try:
            response = self._connectors_table.update_item(
                Key={"PK": pk, "SK": "INFO"},
                UpdateExpression=f"SET {', '.join(set_parts)}",
                ExpressionAttributeValues=expr_values,
                ReturnValues="ALL_NEW",
            )
            return response.get("Attributes", {})
        except ClientError as e:
            logger.error("Failed to update version", extra={"error": str(e)})
            raise

    def increment_deployment_count(self, connector_type: str, version: str) -> None:
        """Increment deployment count for a version."""
        try:
            self._version_table.update_item(
                Key={"PK": "VERSION", "SK": f"{connector_type}#{version}"},
                UpdateExpression="SET deployment_count = deployment_count + :inc",
                ExpressionAttributeValues={":inc": 1},
            )
        except ClientError as e:
            logger.warning("Failed to increment count", extra={"error": str(e)})

    def get_previous_versions(
        self, connector_id: str, tenant_id: str | None = None
    ) -> list[PreviousVersion]:
        """Get previous versions for a connector."""
        connector = self.get_connector(connector_id, tenant_id)
        if not connector:
            return []
        previous = connector.get("previous_versions", [])
        return [PreviousVersion(**v) for v in reversed(previous)]

    # =========================================================================
    # Store webhook (webhook mode)
    # =========================================================================

    def get_webhook_row(self, tenant_id: str, connector_id: str) -> dict[str, Any] | None:
        """The worker's ``WEBHOOK#`` row (one consistent read), or ``None``."""
        item = self._connectors_table.get_item(
            Key={
                "PK": self._connector_pk(tenant_id, connector_id),
                "SK": webhook_lifecycle.WEBHOOK_ROW_SK,
            },
            ConsistentRead=True,
        ).get("Item")
        return _dynamodb_to_native(strip_dynamo_keys(item)) if item else None

    def delete_webhook_row(self, tenant_id: str, connector_id: str) -> None:
        """Delete the ``WEBHOOK#`` row (a missing row is not an error)."""
        self._connectors_table.delete_item(
            Key={
                "PK": self._connector_pk(tenant_id, connector_id),
                "SK": webhook_lifecycle.WEBHOOK_ROW_SK,
            }
        )

    def begin_webhook_deactivation(
        self,
        tenant_id: str,
        connector_id: str,
        updates: dict[str, Any],
        updated_by: str,
        *,
        now: datetime,
        row_exists: bool,
    ) -> dict[str, Any]:
        """Write ``deactivating`` on the record (``updates`` carries the new ``webhook``
        block) and, when it was read, on the ``WEBHOOK#`` row, in one transaction.

        The record's condition is the delete path's (step 1): the record
        exists and is not deleted, the subscription is committed or its transition is
        stale, and no run holds a fresh lease. The row's is only that it still exists
        (a missing row is never created). A cancelled transaction raises
        :class:`WebhookTransitionRefused` with nothing changed. Returns the record as
        written.
        """
        record = self._connector_update_kwargs(
            tenant_id,
            connector_id,
            updates,
            updated_by,
            webhook_guard=now,
            webhook_condition=_MAY_DEACTIVATE,
            condition_values={
                ":wh_active": webhook_lifecycle.ACTIVE,
                ":wh_repairing": webhook_lifecycle.REPAIRING,
                ":wh_degraded": webhook_lifecycle.DEGRADED,
                ":wh_stale": webhook_lifecycle.stale_before(now),
            },
        )
        items: list[dict[str, Any]] = [
            {"Update": {"TableName": self._connectors_table.name, **record}}
        ]
        if row_exists:
            items.append(
                {
                    "Update": {
                        "TableName": self._connectors_table.name,
                        "Key": {
                            "PK": self._connector_pk(tenant_id, connector_id),
                            "SK": webhook_lifecycle.WEBHOOK_ROW_SK,
                        },
                        "UpdateExpression": "SET #s = :s",
                        "ConditionExpression": "attribute_exists(PK)",
                        "ExpressionAttributeNames": {"#s": "state"},
                        "ExpressionAttributeValues": {":s": webhook_lifecycle.DEACTIVATING},
                    }
                }
            )
        try:
            self._connectors_table.meta.client.transact_write_items(TransactItems=items)
        except ClientError as e:
            if e.response["Error"]["Code"] == "TransactionCanceledException":
                raise WebhookTransitionRefused(connector_id) from e
            raise
        return self.get_connector(connector_id, tenant_id) or {}

    def _worker_condition(
        self, *, attempt_id: str, run_id: str | None, expected_state: str | None
    ) -> tuple[str, dict[str, str], dict[str, Any]]:
        """The condition every provisioning-worker write carries."""
        condition = (
            "attribute_exists(PK) AND #status <> :wh_deleted AND webhook.attempt_id = :wh_aid"
        )
        names = {"#status": "status"}
        values: dict[str, Any] = {":wh_deleted": "deleted", ":wh_aid": attempt_id}
        if run_id is not None:
            condition += " AND webhook.run_id = :wh_rid"
            values[":wh_rid"] = run_id
        if expected_state is not None:
            condition += " AND webhook.#wh_state = :wh_expected"
            names["#wh_state"] = "state"
            values[":wh_expected"] = expected_state
        return condition, names, values

    def webhook_worker_update(
        self,
        tenant_id: str,
        connector_id: str,
        *,
        attempt_id: str,
        run_id: str | None,
        set_fields: dict[str, Any] | None = None,
        remove_fields: tuple[str, ...] | list[str] = (),
        webhook_set: dict[str, Any] | None = None,
        remove_webhook: bool = False,
        expected_state: str | None = None,
    ) -> bool:
        """One provisioning-worker write to the connector record, or ``False``.

        Conditional on the record existing, not being deleted and still carrying this
        ``attempt_id`` (and, under the run lease, this ``run_id``): a refusal means the
        attempt was superseded, and nothing is written (no stub item either).
        ``set_fields`` are top-level attributes, ``webhook_set`` keys of the ``webhook``
        block; ``remove_webhook`` removes the block itself.
        """
        condition, names, values = self._worker_condition(
            attempt_id=attempt_id, run_id=run_id, expected_state=expected_state
        )
        set_parts = ["updated_at = :wh_now"]
        values[":wh_now"] = datetime.now(UTC).isoformat()
        for index, (key, value) in enumerate((set_fields or {}).items()):
            names[f"#f{index}"] = key
            values[f":f{index}"] = _snake_case_dict(value)
            set_parts.append(f"#f{index} = :f{index}")
        for index, (key, value) in enumerate((webhook_set or {}).items()):
            names[f"#w{index}"] = key
            values[f":w{index}"] = _snake_case_dict(value)
            set_parts.append(f"webhook.#w{index} = :w{index}")
        remove_parts = []
        for index, key in enumerate(remove_fields):
            names[f"#r{index}"] = key
            remove_parts.append(f"#r{index}")
        if remove_webhook:
            remove_parts.append("webhook")
        expression = "SET " + ", ".join(set_parts)
        if remove_parts:
            expression += " REMOVE " + ", ".join(remove_parts)
        try:
            self._connectors_table.update_item(
                Key={"PK": self._connector_pk(tenant_id, connector_id), "SK": "INFO"},
                UpdateExpression=expression,
                ConditionExpression=condition,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def claim_webhook_lease(
        self,
        tenant_id: str,
        connector_id: str,
        *,
        attempt_id: str,
        expected_state: str,
        run_id: str,
        now: datetime,
    ) -> tuple[str, dict[str, Any] | None]:
        """Claim the run lease of an attempt (worker step 1).

        Returns ``("claimed", None)``; ``("running", record)`` when another run of the
        same attempt holds a fresh lease; ``("superseded", record)`` when the record is
        gone, deleted or carries another attempt or state. Other errors raise.
        """
        condition, names, values = self._worker_condition(
            attempt_id=attempt_id, run_id=None, expected_state=expected_state
        )
        condition += f" AND {_LEASE_FREE}"
        values[":wh_lease_stale"] = webhook_lifecycle.lease_stale_before(now)
        values[":wh_rid"] = run_id
        values[":wh_started"] = webhook_lifecycle.iso(now)
        try:
            self._connectors_table.update_item(
                Key={"PK": self._connector_pk(tenant_id, connector_id), "SK": "INFO"},
                UpdateExpression="SET webhook.run_id = :wh_rid, webhook.run_started_at = :wh_started",
                ConditionExpression=condition,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except ClientError as e:
            if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            current = self.get_connector(connector_id, tenant_id)
            webhook = webhook_lifecycle.webhook_block(current)
            if (
                current
                and current.get("status") != "deleted"
                and webhook.get("attempt_id") == attempt_id
                and webhook.get("state") == expected_state
            ):
                return "running", current
            return "superseded", current
        return "claimed", None

    def release_webhook_lease(self, tenant_id: str, connector_id: str, *, run_id: str) -> bool:
        """Release this run's lease. ``False`` when it no longer holds it (expected after a
        mode switch removed the block or a newer attempt took over); other errors raise."""
        try:
            self._connectors_table.update_item(
                Key={"PK": self._connector_pk(tenant_id, connector_id), "SK": "INFO"},
                UpdateExpression="REMOVE webhook.run_id, webhook.run_started_at",
                ConditionExpression="webhook.run_id = :rid",
                ExpressionAttributeValues={":rid": run_id},
            )
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def commit_webhook_activation(
        self,
        tenant_id: str,
        connector_id: str,
        *,
        attempt_id: str,
        run_id: str,
        webhook_id: str,
    ) -> bool:
        """The activation commit (step 8): one transaction moving the
        ``WEBHOOK#`` row ``pending → active`` (same ``webhook_id``) and the record's
        ``webhook.state`` ``activating → active`` (same attempt and run). ``False`` when
        either condition fails; nothing is then written."""
        pk = self._connector_pk(tenant_id, connector_id)
        condition, names, values = self._worker_condition(
            attempt_id=attempt_id, run_id=run_id, expected_state=webhook_lifecycle.ACTIVATING
        )
        values[":wh_active"] = webhook_lifecycle.ACTIVE
        values[":wh_now"] = datetime.now(UTC).isoformat()
        items = [
            {
                "Update": {
                    "TableName": self._connectors_table.name,
                    "Key": {"PK": pk, "SK": webhook_lifecycle.WEBHOOK_ROW_SK},
                    "UpdateExpression": "SET #s = :active",
                    "ConditionExpression": "#s = :pending AND webhook_id = :wid",
                    "ExpressionAttributeNames": {"#s": "state"},
                    "ExpressionAttributeValues": {
                        ":active": webhook_lifecycle.ACTIVE,
                        ":pending": webhook_lifecycle.PENDING,
                        ":wid": webhook_id,
                    },
                }
            },
            {
                "Update": {
                    "TableName": self._connectors_table.name,
                    "Key": {"PK": pk, "SK": "INFO"},
                    "UpdateExpression": "SET webhook.#wh_state = :wh_active, updated_at = :wh_now "
                    "REMOVE webhook.last_error",
                    "ConditionExpression": condition,
                    "ExpressionAttributeNames": names,
                    "ExpressionAttributeValues": values,
                }
            },
        ]
        try:
            self._connectors_table.meta.client.transact_write_items(TransactItems=items)
        except ClientError as e:
            if e.response["Error"]["Code"] == "TransactionCanceledException":
                return False
            raise
        return True
