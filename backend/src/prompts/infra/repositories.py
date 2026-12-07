"""Prompt Service repository — DynamoDB operations for the prompts table.

Single-table design with tenant isolation:

    Metadata:      PK=TENANT#{t}  SK=PROMPT#{id}
                   GSI1PK=TENANT#{t}#PROMPTS  GSI1SK=PROMPT#{id}  (list — metadata only)
    Name marker:   PK=TENANT#{t}  SK=PROMPTNAME#{normalized}
    Slug marker:   PK=TENANT#{t}  SK=PROMPTSLUG#{slug}          -> {prompt_id}
    Draft:         PK=TENANT#{t}  SK=PROMPT#{id}#DRAFT
    Version:       PK=TENANT#{t}  SK=PROMPT#{id}#VERSION#{n}
    Name history:  PK=TENANT#{t}  SK=NAMEREV#prompt#{id}#{revision:06d}
                   (shared_utilities.name_history — one row per display name the
                   prompt has ever had, written in the create/rename transaction)

Business-attribute keys are snake_case; structural keys (``PK``/``SK``/``GSI*``)
are UPPERCASE. Floats are converted to ``Decimal`` on write. Reads hydrate domain
models via ``Model.model_validate(item)`` (``InternalModel.extra="ignore"`` drops
structural keys). List/search uses the bounded single-partition GSI1 query +
in-memory filter/sort/paginate (per the technical specs — no extra GSIs needed).

"""

from __future__ import annotations

import base64
import json
from decimal import Decimal
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from boto3.dynamodb.types import TypeSerializer
from domain.errors import PromptNameExistsError, PromptSlugExistsError, VersionImmutableError
from domain.models import (
    Draft,
    PromptMetadata,
    PromptStatus,
    Version,
    get_current_timestamp,
)
from domain.naming import normalize_name

from shared_utilities import name_history

logger = Logger(child=True)

# Module-level singletons — reused across warm invocations
_dynamodb = boto3.resource("dynamodb")
_serializer = TypeSerializer()

_METADATA_PREFIX = "PROMPT#"
_NAME_PREFIX = "PROMPTNAME#"
_SLUG_PREFIX = "PROMPTSLUG#"
_DRAFT_SUFFIX = "#DRAFT"
_VERSION_SUFFIX = "#VERSION#"
_ENTITY_METADATA = "PROMPT"


def _to_dynamo(value: Any) -> Any:
    """Recursively convert floats to ``Decimal`` for DynamoDB storage."""
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, list):
        return [_to_dynamo(v) for v in value]
    if isinstance(value, dict):
        return {k: _to_dynamo(v) for k, v in value.items()}
    return value


def _from_dynamo(value: Any) -> Any:
    """Recursively convert DynamoDB ``Decimal``s back to ``int``/``float``.

    Pydantic coerces Decimals on *annotated* numeric fields, but values inside
    opaque ``dict[str, Any]`` fields (``json_schema``, segment-definition
    ``fields``, tool ``input_schema``, ``metadata``) pass through untouched and
    ``model_dump(mode="json")`` then serializes them as **strings** — turning
    ``"maxLength": 500`` into ``"maxLength": "500"`` on the wire, which is an
    invalid JSON Schema for downstream structured-output enforcement. Convert
    at the hydration boundary so numbers stay numbers end to end.
    """
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, list):
        return [_from_dynamo(v) for v in value]
    if isinstance(value, dict):
        return {k: _from_dynamo(v) for k, v in value.items()}
    return value


class PromptRepository:
    """DynamoDB repository for prompt catalog, drafts, and versions."""

    def __init__(
        self,
        table_name: str,
        tenant_id: str,
        dynamodb_resource: Any = None,
    ) -> None:
        self.table_name = table_name
        self.tenant_id = tenant_id
        self._dynamodb = dynamodb_resource
        self._table = None
        self._client = None

    # ------------------------------------------------------------------ keys
    @property
    def table(self) -> Any:
        if self._table is None:
            if self._dynamodb is None:
                self._dynamodb = _dynamodb
            self._table = self._dynamodb.Table(self.table_name)
        return self._table

    @property
    def client(self) -> Any:
        """A standalone low-level client for ``transact_write_items``.

        A resource-derived client (``table.meta.client``) injects document
        transforms that double-process pre-serialized ``TransactItems``; a
        standalone client takes the marshalled form as-is.
        """
        if self._client is None:
            region = None
            try:
                region = self.table.meta.client.meta.region_name
            except Exception:  # pragma: no cover - defensive
                region = None
            self._client = boto3.client("dynamodb", region_name=region)
        return self._client

    def _pk(self) -> str:
        return f"TENANT#{self.tenant_id}"

    def _meta_sk(self, prompt_id: str) -> str:
        return f"{_METADATA_PREFIX}{prompt_id}"

    def _draft_sk(self, prompt_id: str) -> str:
        return f"{_METADATA_PREFIX}{prompt_id}{_DRAFT_SUFFIX}"

    def _version_sk(self, prompt_id: str, version: int) -> str:
        return f"{_METADATA_PREFIX}{prompt_id}{_VERSION_SUFFIX}{version}"

    def _name_sk(self, name: str) -> str:
        return f"{_NAME_PREFIX}{normalize_name(name)}"

    def _slug_sk(self, slug: str) -> str:
        return f"{_SLUG_PREFIX}{slug}"

    def _slug_item(self, slug: str, prompt_id: str) -> dict[str, Any]:
        return {"PK": self._pk(), "SK": self._slug_sk(slug), "prompt_id": prompt_id}

    def _gsi1pk(self) -> str:
        return f"TENANT#{self.tenant_id}#PROMPTS"

    @staticmethod
    def _encode_cursor(payload: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()

    @staticmethod
    def _decode_cursor(cursor: str) -> dict[str, Any]:
        return json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())

    # ----------------------------------------------------------------- reads
    def get_meta(self, prompt_id: str) -> PromptMetadata | None:
        resp = self.table.get_item(Key={"PK": self._pk(), "SK": self._meta_sk(prompt_id)})
        item = resp.get("Item")
        return PromptMetadata.model_validate(_from_dynamo(item)) if item else None

    def get_draft(self, prompt_id: str) -> Draft | None:
        resp = self.table.get_item(Key={"PK": self._pk(), "SK": self._draft_sk(prompt_id)})
        item = resp.get("Item")
        return Draft.model_validate(_from_dynamo(item)) if item else None

    def get_version(self, prompt_id: str, version: int) -> Version | None:
        resp = self.table.get_item(
            Key={"PK": self._pk(), "SK": self._version_sk(prompt_id, version)}
        )
        item = resp.get("Item")
        return Version.model_validate(_from_dynamo(item)) if item else None

    def list_versions(self, prompt_id: str) -> list[Version]:
        prefix = f"{_METADATA_PREFIX}{prompt_id}{_VERSION_SUFFIX}"
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :p)",
            "ExpressionAttributeValues": {":pk": self._pk(), ":p": prefix},
        }
        while True:
            resp = self.table.query(**kwargs)
            items.extend(resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        versions = [Version.model_validate(_from_dynamo(i)) for i in items]
        versions.sort(key=lambda v: v.version, reverse=True)
        return versions

    def count_versions(self, prompt_id: str) -> int:
        return len(self.list_versions(prompt_id))

    def name_exists(self, name: str) -> bool:
        resp = self.table.get_item(Key={"PK": self._pk(), "SK": self._name_sk(name)})
        return "Item" in resp

    def slug_exists(self, slug: str) -> bool:
        resp = self.table.get_item(Key={"PK": self._pk(), "SK": self._slug_sk(slug)})
        return "Item" in resp

    def get_prompt_id_by_slug(self, slug: str) -> str | None:
        """The prompt id a slug marker points at, or ``None`` when no marker exists.

        A marker only exists for prompts created (or re-slugged) since slugs became
        references; the service's resolver falls back to the catalog for older
        prompts and claims a marker for them on first use.
        """
        resp = self.table.get_item(Key={"PK": self._pk(), "SK": self._slug_sk(slug)})
        item = resp.get("Item")
        if not item:
            return None
        prompt_id = item.get("prompt_id")
        return str(prompt_id) if prompt_id else None

    def claim_slug(self, slug: str, prompt_id: str) -> bool:
        """Claim ``slug`` for ``prompt_id`` if nobody holds it. Returns ``False`` if taken.

        Used only by the resolver's self-heal for pre-marker prompts, where losing
        the race is not an error — the winner is by definition a prompt with the
        same slug, and the resolver re-reads the marker afterwards.
        """
        try:
            self.table.put_item(
                Item=self._slug_item(slug, prompt_id),
                ConditionExpression="attribute_not_exists(PK)",
            )
            return True
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            return False

    # ---------------------------------------------------------------- writes
    def create_prompt(self, meta: PromptMetadata, draft: Draft) -> PromptMetadata:
        """Transactionally write the metadata, name marker, and draft.

        Raises :class:`PromptNameExistsError` (PROMPTS-005) when the
        case-insensitive display name is already taken in the tenant.
        """
        meta_item = self._build_meta_item(meta)
        name_item = {
            "PK": self._pk(),
            "SK": self._name_sk(meta.name),
            "prompt_id": meta.prompt_id,
        }
        draft_item = self._build_draft_item(meta.prompt_id, draft)
        meta_item[name_history.NAME_REVISION_ATTR] = 1

        # Item order matters: ``_transact_write`` maps the index of the failed
        # condition onto ``on_conflict`` so the caller learns WHICH marker collided.
        transact_items = [
            {
                "Put": {
                    "TableName": self.table_name,
                    "Item": self._marshal(meta_item),
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            },
            {
                "Put": {
                    "TableName": self.table_name,
                    "Item": self._marshal(name_item),
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            },
            {
                "Put": {
                    "TableName": self.table_name,
                    "Item": self._marshal(self._slug_item(meta.slug, meta.prompt_id)),
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            },
            {
                "Put": {
                    "TableName": self.table_name,
                    "Item": self._marshal(draft_item),
                }
            },
            # Revision 1 of the name timeline is the creation itself, so a
            # projector can build the whole history from events alone.
            name_history.transact_put(
                self.table_name,
                self._name_revision_item(
                    meta,
                    revision=1,
                    name=meta.name,
                    previous_name=None,
                    changed_at=meta.created_at,
                    changed_by=meta.created_by,
                    reason=name_history.REASON_CREATED,
                ),
                self._marshal,
            ),
        ]
        self._transact_write(
            transact_items,
            on_conflict={1: PromptNameExistsError(meta.name), 2: PromptSlugExistsError(meta.slug)},
        )
        return meta

    def _name_revision_item(
        self,
        meta: PromptMetadata,
        *,
        revision: int,
        name: str,
        previous_name: str | None,
        changed_at: str,
        changed_by: str | None,
        reason: str,
    ) -> dict[str, Any]:
        return name_history.name_revision_item(
            pk=self._pk(),
            tenant_id=self.tenant_id,
            kind="prompt",
            resource_id=meta.prompt_id,
            revision=revision,
            name=name,
            previous_name=previous_name,
            changed_at=changed_at,
            changed_by=changed_by,
            reason=reason,
            event_source="media-lake.prompts",
            coordinate=meta.slug or None,
        )

    def list_name_history(self, prompt_id: str) -> list[dict[str, Any]]:
        """Every display name the prompt has had, oldest first (contract ``nameRevision``)."""
        return name_history.list_name_history(self.table, self._pk(), "prompt", prompt_id)

    def reslug(self, prompt_id: str, old_slug: str, new_slug: str, updated_by: str) -> None:
        """Transactionally move the slug marker and update ``slug`` on the metadata.

        Raises :class:`PromptSlugExistsError` (PROMPTS-026) if ``new_slug`` is held.
        A missing old marker (a pre-marker prompt being renamed) is not an error:
        the Delete has no condition, so the transaction simply installs the new one.
        """
        timestamp = get_current_timestamp()
        transact_items = [
            {
                "Delete": {
                    "TableName": self.table_name,
                    "Key": self._marshal({"PK": self._pk(), "SK": self._slug_sk(old_slug)}),
                }
            },
            {
                "Put": {
                    "TableName": self.table_name,
                    "Item": self._marshal(self._slug_item(new_slug, prompt_id)),
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            },
            {
                "Update": {
                    "TableName": self.table_name,
                    "Key": self._marshal({"PK": self._pk(), "SK": self._meta_sk(prompt_id)}),
                    "UpdateExpression": "SET slug = :s, #updated_at = :t, #updated_by = :u",
                    "ExpressionAttributeNames": {
                        "#updated_at": "updated_at",
                        "#updated_by": "updated_by",
                    },
                    "ExpressionAttributeValues": self._marshal(
                        {":s": new_slug, ":t": timestamp, ":u": updated_by}
                    ),
                    "ConditionExpression": "attribute_exists(PK)",
                }
            },
        ]
        self._transact_write(transact_items, on_conflict={1: PromptSlugExistsError(new_slug)})

    def update_meta(
        self,
        prompt_id: str,
        updates: dict[str, Any],
        updated_by: str,
        *,
        expected_updated_at: str | None = None,
    ) -> PromptMetadata:
        """Apply a partial update to the metadata item (with optional optimistic lock)."""
        timestamp = get_current_timestamp()
        set_parts = ["#updated_at = :updated_at", "#updated_by = :updated_by"]
        names = {"#updated_at": "updated_at", "#updated_by": "updated_by"}
        values: dict[str, Any] = {":updated_at": timestamp, ":updated_by": updated_by}

        for key, value in updates.items():
            names[f"#{key}"] = key
            values[f":{key}"] = _to_dynamo(value)
            set_parts.append(f"#{key} = :{key}")

        condition = "attribute_exists(PK)"
        if expected_updated_at is not None:
            condition += " AND #updated_at = :expected_updated_at"
            values[":expected_updated_at"] = expected_updated_at

        resp = self.table.update_item(
            Key={"PK": self._pk(), "SK": self._meta_sk(prompt_id)},
            UpdateExpression="SET " + ", ".join(set_parts),
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
            ConditionExpression=condition,
            ReturnValues="ALL_NEW",
        )
        return PromptMetadata.model_validate(_from_dynamo(resp["Attributes"]))

    def rename(
        self,
        meta: PromptMetadata,
        new_name: str,
        updated_by: str,
    ) -> PromptMetadata:
        """Transactionally swap the name marker, update the name and append the history row.

        The history row and the ``name_revision`` counter move in the same
        transaction, conditioned on the counter the caller read, so two
        concurrent renames cannot both record the same revision number and a
        rename that committed always has its history row.
        """
        prompt_id = meta.prompt_id
        old_name = meta.name
        timestamp = get_current_timestamp()
        current_revision = int(getattr(meta, "name_revision", 0) or 0)
        next_revision = current_revision + 1
        transact_items = [
            {
                "Delete": {
                    "TableName": self.table_name,
                    "Key": self._marshal({"PK": self._pk(), "SK": self._name_sk(old_name)}),
                }
            },
            {
                "Put": {
                    "TableName": self.table_name,
                    "Item": self._marshal(
                        {
                            "PK": self._pk(),
                            "SK": self._name_sk(new_name),
                            "prompt_id": prompt_id,
                        }
                    ),
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            },
            {
                "Update": {
                    "TableName": self.table_name,
                    "Key": self._marshal({"PK": self._pk(), "SK": self._meta_sk(prompt_id)}),
                    "UpdateExpression": (
                        "SET #name = :n, #updated_at = :t, #updated_by = :u, #rev = :next, "
                        "previous_names = list_append(if_not_exists(previous_names, :empty), :old)"
                    ),
                    "ExpressionAttributeNames": {
                        "#name": "name",
                        "#updated_at": "updated_at",
                        "#updated_by": "updated_by",
                        "#rev": name_history.NAME_REVISION_ATTR,
                    },
                    "ExpressionAttributeValues": self._marshal(
                        {
                            ":n": new_name,
                            ":t": timestamp,
                            ":u": updated_by,
                            ":next": next_revision,
                            ":cur": current_revision,
                            ":empty": [],
                            ":old": [old_name],
                        }
                    ),
                    "ConditionExpression": (
                        "attribute_exists(PK) AND (attribute_not_exists(#rev) OR #rev = :cur)"
                    ),
                }
            },
            name_history.transact_put(
                self.table_name,
                self._name_revision_item(
                    meta,
                    revision=next_revision,
                    name=new_name,
                    previous_name=old_name,
                    changed_at=timestamp,
                    changed_by=updated_by,
                    reason=name_history.REASON_RENAMED,
                ),
                self._marshal,
            ),
        ]
        self._transact_write(transact_items, on_conflict=PromptNameExistsError(new_name))
        meta = self.get_meta(prompt_id)
        assert meta is not None  # noqa: S101 — just updated
        return meta

    def put_draft(
        self,
        prompt_id: str,
        draft: Draft,
        *,
        expected_updated_at: str | None,
    ) -> Draft:
        """Replace the draft content with an optimistic lock on ``updated_at``.

        Raises ``ConflictError`` (generic ``CONFLICT``) on a stale write.
        """
        from shared_utilities.exceptions import ConflictError

        item = self._build_draft_item(prompt_id, draft)
        condition = None
        names = None
        values = None
        if expected_updated_at is not None:
            condition = "attribute_not_exists(SK) OR #updated_at = :expected_updated_at"
            names = {"#updated_at": "updated_at"}
            values = {":expected_updated_at": expected_updated_at}
        try:
            kwargs: dict[str, Any] = {"Item": _to_dynamo(item)}
            if condition:
                kwargs["ConditionExpression"] = condition
                kwargs["ExpressionAttributeNames"] = names
                kwargs["ExpressionAttributeValues"] = values
            self.table.put_item(**kwargs)
        except self.table.meta.client.exceptions.ConditionalCheckFailedException as exc:
            raise ConflictError("Draft was modified by another request") from exc
        return self.get_draft(prompt_id)  # type: ignore[return-value]

    def publish_version(
        self,
        meta: PromptMetadata,
        version: Version,
        rebased_draft: Draft,
    ) -> Version:
        """Transactionally freeze the draft into version N, bump meta, rebase draft.

        Raises :class:`VersionImmutableError` (PROMPTS-008) if version N already
        exists (a concurrent publish).
        """
        version_item = self._build_version_item(version)
        draft_item = self._build_draft_item(meta.prompt_id, rebased_draft)
        timestamp = get_current_timestamp()

        transact_items = [
            {
                "Put": {
                    "TableName": self.table_name,
                    "Item": self._marshal(version_item),
                    "ConditionExpression": "attribute_not_exists(SK)",
                }
            },
            {
                "Update": {
                    "TableName": self.table_name,
                    "Key": self._marshal({"PK": self._pk(), "SK": self._meta_sk(meta.prompt_id)}),
                    # The catalog facets are denormalized from the version being
                    # published, so filtering the catalog reflects what is
                    # actually resolvable rather than the in-progress draft.
                    "UpdateExpression": (
                        "SET latest_published_version = :v, aliases.#latest = :v, "
                        "#status = :active, #category = :cat, #modality_io = :mio, "
                        "#capability_requirements = :caps, "
                        "#updated_at = :t, #updated_by = :u"
                    ),
                    "ExpressionAttributeNames": {
                        "#latest": "latest",
                        "#status": "status",
                        "#category": "category",
                        "#modality_io": "modality_io",
                        "#capability_requirements": "capability_requirements",
                        "#updated_at": "updated_at",
                        "#updated_by": "updated_by",
                    },
                    "ExpressionAttributeValues": self._marshal(
                        {
                            ":v": version.version,
                            ":active": PromptStatus.ACTIVE.value,
                            ":cat": version.category.value,
                            ":mio": version.modality_io.model_dump(mode="json"),
                            ":caps": version.capability_requirements.model_dump(mode="json"),
                            ":t": timestamp,
                            ":u": version.published_by,
                        }
                    ),
                    "ConditionExpression": "attribute_exists(PK)",
                }
            },
            {
                "Put": {
                    "TableName": self.table_name,
                    "Item": self._marshal(draft_item),
                }
            },
        ]
        self._transact_write(
            transact_items, on_conflict=VersionImmutableError("Version already exists")
        )
        return version

    def deprecate_version(self, prompt_id: str, version: int, message: str) -> Version:
        resp = self.table.update_item(
            Key={"PK": self._pk(), "SK": self._version_sk(prompt_id, version)},
            UpdateExpression="SET #status = :d, deprecation_message = :m",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={":d": "deprecated", ":m": message},
            ConditionExpression="attribute_exists(PK)",
            ReturnValues="ALL_NEW",
        )
        return Version.model_validate(_from_dynamo(resp["Attributes"]))

    def set_alias(
        self, prompt_id: str, alias: str, version: int, updated_by: str
    ) -> PromptMetadata:
        resp = self.table.update_item(
            Key={"PK": self._pk(), "SK": self._meta_sk(prompt_id)},
            UpdateExpression="SET aliases.#a = :v, #updated_at = :t, #updated_by = :u",
            ExpressionAttributeNames={
                "#a": alias,
                "#updated_at": "updated_at",
                "#updated_by": "updated_by",
            },
            ExpressionAttributeValues={
                ":v": version,
                ":t": get_current_timestamp(),
                ":u": updated_by,
            },
            ConditionExpression="attribute_exists(PK)",
            ReturnValues="ALL_NEW",
        )
        return PromptMetadata.model_validate(_from_dynamo(resp["Attributes"]))

    def delete_alias(self, prompt_id: str, alias: str, updated_by: str) -> PromptMetadata:
        resp = self.table.update_item(
            Key={"PK": self._pk(), "SK": self._meta_sk(prompt_id)},
            UpdateExpression="REMOVE aliases.#a SET #updated_at = :t, #updated_by = :u",
            ExpressionAttributeNames={
                "#a": alias,
                "#updated_at": "updated_at",
                "#updated_by": "updated_by",
            },
            ExpressionAttributeValues={":t": get_current_timestamp(), ":u": updated_by},
            ConditionExpression="attribute_exists(PK)",
            ReturnValues="ALL_NEW",
        )
        return PromptMetadata.model_validate(_from_dynamo(resp["Attributes"]))

    # ------------------------------------------------------------- list/search
    def list_prompts(
        self,
        *,
        filters: dict[str, Any] | None = None,
        sort: str = "updatedAt",
        page_size: int = 20,
        cursor: str | None = None,
    ) -> tuple[list[PromptMetadata], str | None]:
        """List metadata via GSI1, then filter/sort/paginate in memory (≤1000 items)."""
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "IndexName": "GSI1",
            "KeyConditionExpression": "GSI1PK = :pk",
            "ExpressionAttributeValues": {":pk": self._gsi1pk()},
        }
        while True:
            resp = self.table.query(**kwargs)
            items.extend(resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last

        prompts = [PromptMetadata.model_validate(_from_dynamo(i)) for i in items]
        prompts = _apply_filters(prompts, filters or {})
        prompts = _apply_sort(prompts, sort)

        offset = 0
        if cursor:
            offset = int(self._decode_cursor(cursor).get("offset", 0))
        page = prompts[offset : offset + page_size]
        next_offset = offset + page_size
        next_cursor = (
            self._encode_cursor({"offset": next_offset}) if next_offset < len(prompts) else None
        )
        return page, next_cursor

    # --------------------------------------------------------------- helpers
    def _build_meta_item(self, meta: PromptMetadata) -> dict[str, Any]:
        item = {
            "PK": self._pk(),
            "SK": self._meta_sk(meta.prompt_id),
            "GSI1PK": self._gsi1pk(),
            "GSI1SK": self._meta_sk(meta.prompt_id),
            "entity_type": _ENTITY_METADATA,
            **meta.model_dump(mode="json", exclude_none=True),
        }
        return item

    def _build_draft_item(self, prompt_id: str, draft: Draft) -> dict[str, Any]:
        return {
            "PK": self._pk(),
            "SK": self._draft_sk(prompt_id),
            "entity_type": "DRAFT",
            **draft.model_dump(mode="json", exclude_none=True),
        }

    def _build_version_item(self, version: Version) -> dict[str, Any]:
        return {
            "PK": self._pk(),
            "SK": self._version_sk(version.prompt_id, version.version),
            "entity_type": "VERSION",
            **version.model_dump(mode="json", exclude_none=True),
        }

    def _marshal(self, item: dict[str, Any]) -> dict[str, Any]:
        """Serialize an item dict to DynamoDB AttributeValue form for transactions."""
        converted = _to_dynamo(item)
        return {k: _serializer.serialize(v) for k, v in converted.items()}

    def _transact_write(
        self,
        transact_items: list[dict[str, Any]],
        *,
        on_conflict: Exception | dict[int, Exception],
    ) -> None:
        """Run a transaction, translating a failed condition into a domain error.

        ``on_conflict`` is either one exception for any failed condition, or a map
        from transact-item index to the exception that index's failure means.
        DynamoDB reports ``CancellationReasons`` positionally, so a transaction that
        holds two uniqueness markers can say which one collided instead of blaming
        the name for a slug clash. An index with no mapping falls back to the first
        mapped exception rather than re-raising the raw SDK error.
        """
        client = self.client
        try:
            client.transact_write_items(TransactItems=transact_items)
        except client.exceptions.TransactionCanceledException as exc:
            reasons = exc.response.get("CancellationReasons", [])
            failed = [i for i, r in enumerate(reasons) if r.get("Code") == "ConditionalCheckFailed"]
            if not failed:
                raise
            if isinstance(on_conflict, dict):
                for index in failed:
                    if index in on_conflict:
                        raise on_conflict[index] from exc
                raise next(iter(on_conflict.values())) from exc
            raise on_conflict from exc


def _apply_filters(prompts: list[PromptMetadata], filters: dict[str, Any]) -> list[PromptMetadata]:
    status = filters.get("status")
    include_archived = filters.get("include_archived", False)
    category = filters.get("category")
    owner = filters.get("owner")
    # v2 catalog facets — the destination-agnostic replacements for the v1
    # ``model_type`` filter. A caller asks "what can consume video?" or "what
    # needs tool use?", never "what is a bedrock prompt?".
    input_modality = filters.get("input_modality")
    output_modality = filters.get("output_modality")
    capability = filters.get("capability")
    tags = filters.get("tags") or []
    q = (filters.get("q") or "").lower()

    result = []
    for p in prompts:
        if status:
            if p.status.value != status:
                continue
        elif not include_archived and p.status.value == "archived":
            continue
        if category and p.category.value != category:
            continue
        if owner and p.owner != owner:
            continue
        if input_modality and input_modality not in [m.value for m in p.modality_io.input]:
            continue
        if output_modality and output_modality not in [m.value for m in p.modality_io.output]:
            continue
        if capability and not getattr(p.capability_requirements, capability, False):
            continue
        if tags and not set(tags).issubset(set(p.tags)):
            continue
        if q and q not in p.name.lower() and not any(q in n.lower() for n in p.previous_names):
            continue
        result.append(p)
    return result


def _apply_sort(prompts: list[PromptMetadata], sort: str) -> list[PromptMetadata]:
    if sort == "name":
        return sorted(prompts, key=lambda p: p.name.lower())
    if sort == "createdAt":
        return sorted(prompts, key=lambda p: p.created_at, reverse=True)
    return sorted(prompts, key=lambda p: p.updated_at, reverse=True)
