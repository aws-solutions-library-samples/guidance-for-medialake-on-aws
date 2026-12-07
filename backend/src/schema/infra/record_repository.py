"""DynamoDB repository for the six records.

One table, one partition per tenant, and — the correction made here — **the
id is the key**. The retired model's identity was ``(scope, grain, name)``, none of which a
caller holds when it has an id, so it maintained a ``SCHEMAID#{id}`` lookup row
and spent two to three ``GetItem`` calls resolving a definition by id, plus an
extra write on every create and update to keep that row in step. Here a block,
profile, axis or field resolves in **one** ``GetItem`` and there is no lookup row
to fall out of date.

Three things this module does deliberately, each because the obvious alternative
is silently wrong:

* **Key strings come from ``infra/constants``, never from an f-string here.**
  That is the key model: the retired model's templates were dead strings the repository
  re-implemented at each call site, so the two copies drifted with nothing to
  notice. ``tests/schema/infra/test_record_repository_keys.py`` fails if a key
  is built from a literal in this file.
* **Uniqueness is a conditional put, never a read-then-write.** A namespace
  claim (``SCHEMA-043``) and a supplied field id (``SCHEMA-042``) are both
  enforced by ``attribute_not_exists``, because two concurrent creates would
  both read "free" and both succeed. A GSI is neither unique nor strongly
  consistent, so it cannot be the guard.
* **A status change rewrites ``GSI1SK`` in the same ``UpdateItem``.** The status
  is embedded in the listing key, so writing the attribute alone leaves the
  record listed under its old status forever — appearing in an ``active``
  listing while reporting itself archived.

"""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from domain.errors import (
    BlockNamespaceCollisionError,
    BlockVersionWriteConflictError,
    CatalogTooLargeError,
    FieldIdCollisionError,
    StalePreconditionError,
)
from domain.records import (
    Axis,
    Block,
    BlockConfig,
    BlockVersion,
    Field,
    Mount,
    SchemaProfile,
)
from domain.semver import padded_major
from domain.vocabulary import MountKind
from infra.constants import (
    GSI1,
    GSI1_NAME_BLOCK_MAJOR,
    GSI1PK_RECORDS,
    GSI1SK_STATUS_NAME,
    GSI2,
    GSI2PK_NAMESPACE,
    GSI2SK_BLOCK,
    GSI2SK_MAJOR,
    MAX_SYSTEM_CATALOG_SIZE,
    MAX_TENANT_CATALOG_SIZE,
    SK_AXIS,
    SK_BLOCK,
    SK_BLOCK_CONFIG,
    SK_BLOCK_VERSION,
    SK_BLOCK_VERSION_PREFIX,
    SK_DEPENDENT,
    SK_DEPENDENT_PREFIX,
    SK_FIELD,
    SK_MOUNT,
    SK_MOUNT_PREFIX,
    SK_NAMESPACE_CLAIM,
    SK_PATH_REMOVAL,
    SK_PROFILE,
    SK_SLOT_MOUNT,
    SK_SLOT_MOUNT_PREFIX,
    SYSTEM_TENANT_ID,
    TABLE_NAME_ENV_VAR,
    TYPE_AXIS,
    TYPE_BLOCK,
    TYPE_BLOCK_CONFIG,
    TYPE_BLOCK_VERSION,
    TYPE_DEPENDENT,
    TYPE_FIELD,
    TYPE_MOUNT,
    TYPE_NAMESPACE_CLAIM,
    TYPE_PATH_REMOVAL,
    TYPE_PROFILE,
)

from shared_utilities import build_tenant_pk, name_history
from shared_utilities.dynamo_utils import floats_to_decimal, strip_dynamo_keys
from shared_utilities.outbox import OutboxEntry, outbox_table_name
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)
_dynamodb = boto3.resource("dynamodb")

__all__ = ["RecordRepository", "mount_sort_key"]


def _tenant_pk(tenant_id: str) -> str:
    """Build the tenant partition key via the shared helper.

    Never hand-concatenate ``TENANT#`` (AGENTS.md invariant 11) — the helper is
    the single place the tenant prefix is spelled, which is what keeps a
    cross-tenant key from being one typo away.
    """
    return build_tenant_pk(tenant_id)


def _tenant_of_pk(partition_key: object, *, default: str) -> str:
    """The tenant id inside a stored ``PK``, or ``default`` when it is unreadable.

    The inverse of :func:`_tenant_pk`, and needed because a merged listing spans two
    partitions: a caller cannot tell which tenant a row belongs to from the caller's own id,
    and assuming its own is how a system profile's mounts get looked for under the tenant.

    Falls back to ``default`` rather than raising. A row whose ``PK`` does not parse is a row
    this code did not write; the caller's own partition is the safe guess because it can only
    under-report (mounts come back empty, as before) and can never read another tenant's rows.
    """
    if not isinstance(partition_key, str):
        return default
    prefix = build_tenant_pk("")
    if not partition_key.startswith(prefix):
        return default
    return partition_key[len(prefix) :] or default


def mount_sort_key(profile_id: str, mount: Mount) -> str:
    """The sort key for ``mount`` within ``profile_id``.

    A **path** mount keys on ``(profileId, path)`` — the path, not the block id,
    because "which block sits here" is the question a path answers, and two
    blocks at one path is conflict class 4 (``SCHEMA-052``). Keying on the block
    id instead would make that collision representable in storage.

    A **slot** mount has no authored path: its absolute path is derived per
    parent mount, so it keys on the tuple that *is* its identity,
    ``(profileId, parentBlockId, slotName, blockId)``. Storing a path for it
    would be a second, stale answer to a question the parent already answers.
    """
    if mount.kind is MountKind.SLOT:
        return SK_SLOT_MOUNT.format(
            profile_id=profile_id,
            parent_block_id=mount.parent_block_id,
            slot_name=mount.slot_name,
            block_id=mount.block_id,
        )
    return SK_MOUNT.format(profile_id=profile_id, path=mount.path)


#: The stored attribute every guarded write conditions on. See ``Block.revision``.
REVISION_ATTR = "revision"


def revision_condition(expected: int) -> tuple[str, dict[str, str], dict[str, Any]]:
    """``(ConditionExpression, names, values)`` for "the row exists at ``expected``".

    An existing row with no ``revision`` attribute was written before the attribute existed
    and reads as revision 0 (or 1 for a profile, whose model has always defaulted to 1), so
    the condition accepts "absent" exactly when the caller read that default. Any other
    concurrent write has stored a number, and then only equality passes.
    """
    names = {"#rev": REVISION_ATTR}
    values: dict[str, Any] = {":expected_rev": expected}
    if expected <= 1:
        return (
            "attribute_exists(SK) AND (attribute_not_exists(#rev) OR #rev = :expected_rev)",
            names,
            values,
        )
    return "attribute_exists(SK) AND #rev = :expected_rev", names, values


def _stale(record: str) -> StalePreconditionError:
    return StalePreconditionError(
        f"{record} changed after you read it, so this write was not applied. Re-read it, "
        "check the edit still makes sense against the new state, and retry with the new "
        "ETag (SCHEMA-060)."
    )


def _transaction_lost_a_race(exc: Exception) -> bool:
    """Whether a cancelled transaction was cancelled by a concurrent writer.

    ``ConditionalCheckFailed`` is our revision guard firing; ``TransactionConflict`` is
    DynamoDB refusing to interleave two transactions on one item. Both mean "someone else
    wrote first". Anything else (throttling, validation) is not a precondition failure and
    must not be reported as one.
    """
    reasons = getattr(exc, "response", {}).get("CancellationReasons") or []
    codes = {str(reason.get("Code", "")) for reason in reasons if isinstance(reason, dict)}
    if not codes:
        # moto and older botocore surface the reasons only in the message text.
        message = str(exc)
        return "ConditionalCheckFailed" in message or "TransactionConflict" in message
    return bool(codes & {"ConditionalCheckFailed", "TransactionConflict"})


def _outbox_puts(entries: Sequence[OutboxEntry]) -> list[dict[str, Any]]:
    """The outbox rows for ``entries``, as items of the writer's own transaction.

    High-level (Python-typed) items, because every transaction here goes through the
    table resource's client, which serializes them; ``OutboxEntry.transact_put`` is the
    low-level form and would be serialized twice. No outbox table configured (a local
    run or a unit test) records nothing: the route still publishes after the commit.
    The deployed API and seeder always carry ``OUTBOX_TABLE_NAME`` (pinned by
    ``infra/tests/stacks/test_schema_service_stack.py``).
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


class RecordRepository:
    """Persistence for the six records plus block config and the dependency index.

    Every method takes ``tenant_id`` explicitly rather than reading ambient
    context: an implicit tenant is how a worker with no request context ends up
    writing into the wrong partition, which is exactly what was found on the
    search plane.
    """

    def __init__(self, table_name: str | None = None, dynamodb_resource: Any | None = None) -> None:
        self._table_name = table_name or os.environ.get(TABLE_NAME_ENV_VAR, "")
        self._dynamodb = dynamodb_resource or _dynamodb
        self._table: Any | None = None

    @property
    def table(self) -> Any:
        if self._table is None:
            if not self._table_name:
                raise RuntimeError(
                    f"{TABLE_NAME_ENV_VAR} is unset — the repository cannot guess a "
                    "table name, and defaulting one would write to whatever exists."
                )
            self._table = self._dynamodb.Table(self._table_name)
        return self._table

    @property
    def _conflict_exc(self) -> type[Exception]:
        return self.table.meta.client.exceptions.ConditionalCheckFailedException

    def _write(
        self, operation: str, params: dict[str, Any], outbox: Sequence[OutboxEntry] = ()
    ) -> None:
        """One ``Put`` or ``Update`` of this table, with its events in the same transaction.

        No events: the plain ``put_item``/``update_item`` it always was. With events: one
        ``TransactWriteItems`` of the record write plus one outbox row per event, so the
        change and its announcement commit together or not at all. A failed condition on the record surfaces as the
        same ``ConditionalCheckFailedException`` the single write raised, so every
        caller's existing conflict handling still applies.
        """
        puts = _outbox_puts(outbox)
        if not puts:
            method = self.table.put_item if operation == "Put" else self.table.update_item
            method(**params)
            return
        client = self.table.meta.client
        try:
            client.transact_write_items(
                TransactItems=[{operation: {"TableName": self.table.table_name, **params}}, *puts]
            )
        except client.exceptions.TransactionCanceledException as exc:
            if _transaction_lost_a_race(exc):
                raise self._conflict_exc(
                    {"Error": {"Code": "ConditionalCheckFailedException", "Message": str(exc)}},
                    "TransactWriteItems",
                ) from exc
            raise

    def record_events(self, outbox: Sequence[OutboxEntry]) -> None:
        """Record events whose change is already stored (the seeder's re-announcement).

        The seeder announces every catalog major on every run, including majors an earlier
        run wrote; there is no record write to join, so the rows are written alone. The
        relay then publishes whatever the seeder could not.
        """
        puts = _outbox_puts(outbox)
        if puts:
            self.table.meta.client.transact_write_items(TransactItems=puts)

    @staticmethod
    def _item(
        tenant_id: str, sort_key: str, record_type: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        """Assemble a stored item: keys, discriminator, then the record's own attributes.

        ``floats_to_decimal`` runs over the whole item rather than per attribute
        because boto3 raises on the *first* float it meets, arbitrarily deep
        inside a list of maps — and a field's numeric constraint or default is
        exactly where one arrives.
        """
        return floats_to_decimal(
            {
                "PK": _tenant_pk(tenant_id),
                "SK": sort_key,
                "Type": record_type,
                "tenant_id": tenant_id,
                **body,
            }
        )

    # ------------------------------------------------------------------
    # Field
    # ------------------------------------------------------------------

    def put_field(
        self,
        tenant_id: str,
        field: Field,
        *,
        expect_new: bool = True,
        expected_revision: int | None = None,
    ) -> Field:
        """Write a field; ``expect_new`` makes it a conditional put.

        The condition enforces ``SCHEMA-042``: a supplied field id must not
        already exist, and checking with a preceding ``GetItem`` would let two
        concurrent creates supplying one id both succeed.

        ``expected_revision`` (an update with ``If-Match``) conditions the put on the stored
        row still being at the revision the caller read, and raises ``SCHEMA-060`` when it
        is not. Every write stores ``field.revision + 1``.
        """
        field = field.model_copy(update={"revision": field.revision + 1})
        item = self._item(
            tenant_id,
            SK_FIELD.format(field_id=field.field_id),
            TYPE_FIELD,
            {
                **field.model_dump(mode="json"),
                "GSI1PK": GSI1PK_RECORDS.format(tenant_id=tenant_id, record_type=TYPE_FIELD),
                "GSI1SK": GSI1SK_STATUS_NAME.format(
                    status="immutable" if field.immutable else "mutable",
                    name=field.field_id,
                ),
            },
        )
        if expected_revision is not None:
            condition, names, values = revision_condition(expected_revision)
            try:
                self.table.put_item(
                    Item=item,
                    ConditionExpression=condition,
                    ExpressionAttributeNames=names,
                    ExpressionAttributeValues=values,
                )
            except self._conflict_exc as exc:
                raise _stale(f"Field {field.field_id!r}") from exc
            return field
        if not expect_new:
            self.table.put_item(Item=item)
            return field
        try:
            self.table.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
            )
        except self._conflict_exc as exc:
            raise FieldIdCollisionError(
                f"Field id {field.field_id!r} already exists in this tenant (SCHEMA-042)."
            ) from exc
        return field

    # ------------------------------------------------------------------
    # System-catalog visibility
    # ------------------------------------------------------------------
    #
    # The seeded catalog lives ONCE, in the ``SYSTEM`` sentinel partition — that is the
    # whole point of the redesign: one declaration of `duration`, not one per tenant. But
    # every read addresses the caller's own partition, so without a merge a tenant sees an
    # EMPTY catalog: `GET /schemas/profiles` answers `items: 0` and
    # `POST /compositions/resolve` refuses with SCHEMA-001 because no profile resolved.
    #
    # The retired repository already solved this (`list_definitions(include_system=...)`), and these
    # helpers apply the same three rules to the records:
    #
    # 1. **Tenant records SHADOW system ones.** A tenant may not edit a system record, but it
    #    may declare its own with the same id only by supplying it — which origin fencing
    #    already refuses — so a collision means the tenant's row wins and the system one is
    #    hidden rather than duplicated.
    # 2. **Both reads page to the end and are bounded**: the tenant's by
    #    `MAX_TENANT_CATALOG_SIZE`, the system's by `MAX_SYSTEM_CATALOG_SIZE`. Past either bound
    #    the read raises `CatalogTooLargeError` (SCHEMA-066) rather than returning a prefix. The
    #    routes page the merged, filtered, sorted list by offset (`api/paging.py`), because a
    #    DynamoDB cursor over a merged list would have to encode two positions.
    # 3. **A row in the wrong base partition is skipped and logged.** `GSI1PK` is derived from
    #    `tenant_id`, so a record written to the wrong partition still advertises itself in a
    #    listing and then 404s on read. Listing a row nobody can open is worse than omitting it.

    def _query_prefix_with_system_fallback(
        self, tenant_id: str, prefix: str
    ) -> list[dict[str, Any]]:
        """Every row under one sort-key prefix, from the partition that OWNS them.

        The caller's partition first; the system catalog's only when the caller's holds nothing.

        **Fallback rather than merge, and the difference is load-bearing.** These prefixes address
        rows that belong to a parent record — a block's majors, for instance — and a parent lives
        in exactly one partition, so its children do too. Merging two partitions would interleave
        a tenant's major 1 with the platform's major 1 for the same block id, which is not a
        shadowing question with a good answer: they are two different field sets claiming one
        pinnable token. Falling back keeps the set whole and keeps it the owner's.

        An empty tenant result is indistinguishable from "no such parent here", and that is fine:
        the ids are minted opaque and the origin fence refuses a supplied system id without
        platform authority, so a tenant block id can never collide with a system one. A
        tenant-owned block with no majors yet reads the system partition, finds nothing, and
        correctly answers empty.
        """
        rows = self._query_prefix(tenant_id, prefix)
        if rows or tenant_id == SYSTEM_TENANT_ID:
            return rows
        return self._query_prefix(SYSTEM_TENANT_ID, prefix)

    def _query_prefix(self, tenant_id: str, prefix: str) -> list[dict[str, Any]]:
        """Every row under one sort-key prefix in one partition, following pagination."""
        rows: list[dict[str, Any]] = []
        start_key: dict[str, Any] | None = None
        while True:
            params: dict[str, Any] = {
                "KeyConditionExpression": "PK = :pk AND begins_with(SK, :prefix)",
                "ExpressionAttributeValues": {
                    ":pk": _tenant_pk(tenant_id),
                    ":prefix": prefix,
                },
            }
            if start_key:
                params["ExclusiveStartKey"] = start_key
            result = self.table.query(**params)
            rows.extend(result.get("Items", []))
            start_key = result.get("LastEvaluatedKey")
            if not start_key:
                return rows

    def _get_with_system_fallback(
        self, tenant_id: str, sort_key: str, *, consistent: bool = False
    ) -> dict[str, Any] | None:
        """The caller's row, else the system catalog's. Two GetItems at worst.

        Ordered tenant-first so a tenant override is honoured without a second read when it
        exists, and so the system catalog can never mask a tenant's own record.
        ``consistent`` is for a read a conditional write is about to be based on.
        """
        item = self.table.get_item(
            Key={"PK": _tenant_pk(tenant_id), "SK": sort_key}, ConsistentRead=consistent
        ).get("Item")
        if item is not None or tenant_id == SYSTEM_TENANT_ID:
            return item
        return self.table.get_item(
            Key={"PK": _tenant_pk(SYSTEM_TENANT_ID), "SK": sort_key}, ConsistentRead=consistent
        ).get("Item")

    def _query_listing(
        self, pk_tenant: str, record_type: str, *, cap: int, sk_prefix: str | None = None
    ) -> list[dict[str, Any]]:
        """Every GSI1 row of one record type in one partition, paged to the end.

        Raises :class:`CatalogTooLargeError` past ``cap`` instead of returning a prefix. A
        single ``Limit``-ed query used to stop at the first page and the route then reported
        ``hasMore: false`` over a list that was silently short.
        """
        rows: list[dict[str, Any]] = []
        start_key: dict[str, Any] | None = None
        while True:
            params: dict[str, Any] = {
                "IndexName": GSI1,
                "KeyConditionExpression": "GSI1PK = :pk",
                "ExpressionAttributeValues": {
                    ":pk": GSI1PK_RECORDS.format(tenant_id=pk_tenant, record_type=record_type)
                },
            }
            if sk_prefix:
                params["KeyConditionExpression"] += " AND begins_with(GSI1SK, :sk_prefix)"
                params["ExpressionAttributeValues"][":sk_prefix"] = sk_prefix
            if start_key:
                params["ExclusiveStartKey"] = start_key
            result = self.table.query(**params)
            rows.extend(result.get("Items", []))
            if len(rows) > cap:
                raise CatalogTooLargeError(
                    f"This catalog holds more than {cap} {record_type} records in one "
                    "partition, which is more than a list request can read and sort. Nothing "
                    "was returned rather than a partial list. Archive records that are no "
                    "longer needed, or ask a platform operator to raise the limit "
                    "(SCHEMA-066)."
                )
            start_key = result.get("LastEvaluatedKey")
            if not start_key:
                return rows

    def _list_with_system(
        self, tenant_id: str, record_type: str, *, id_key: str
    ) -> list[dict[str, Any]]:
        """The caller's records of one type, merged with the system catalog's.

        ``id_key`` names the attribute that identifies a record (``field_id``, ``block_id``,
        …) and is what shadowing is computed on: two records with the same id are the same
        record, and the tenant's copy is the one that answers.

        Both partitions are read to the end, the tenant's bounded by
        ``MAX_TENANT_CATALOG_SIZE`` and the system's by ``MAX_SYSTEM_CATALOG_SIZE``; either
        bound raises rather than truncating.
        """
        items = self._query_listing(
            tenant_id,
            record_type,
            cap=MAX_SYSTEM_CATALOG_SIZE
            if tenant_id == SYSTEM_TENANT_ID
            else MAX_TENANT_CATALOG_SIZE,
        )
        if tenant_id == SYSTEM_TENANT_ID:
            return items

        shadowed = {i.get(id_key) for i in items}
        system_pk = _tenant_pk(SYSTEM_TENANT_ID)
        for item in self._query_listing(SYSTEM_TENANT_ID, record_type, cap=MAX_SYSTEM_CATALOG_SIZE):
            if item.get("PK") != system_pk:
                logger.warning(
                    "Skipping system-catalog row in the wrong partition",
                    extra={"record_type": record_type, "pk": item.get("PK")},
                )
                continue
            if item.get(id_key) in shadowed:
                continue
            items.append(item)
        return items

    def get_field(self, tenant_id: str, field_id: str) -> Field | None:
        """One ``GetItem`` — the id *is* the key — then the system catalog."""
        item = self._get_with_system_fallback(tenant_id, SK_FIELD.format(field_id=field_id))
        return Field.model_validate(strip_dynamo_keys(item)) if item else None

    def list_fields(self, tenant_id: str) -> list[Field]:
        """Every field visible to ``tenant_id``: its own, then the system catalog's unshadowed."""
        items = self._list_with_system(tenant_id, TYPE_FIELD, id_key="field_id")
        return [Field.model_validate(strip_dynamo_keys(i)) for i in items]

    # ------------------------------------------------------------------
    # Block, and the namespace claim that makes its namespace unique
    # ------------------------------------------------------------------

    def claim_namespace(self, tenant_id: str, namespace: str, block_id: str) -> None:
        """Reserve ``namespace`` for ``block_id``, refusing one the platform already owns.

        A dedicated row rather than a uniqueness index, because DynamoDB has no
        unique secondary key: this row's primary key *is* the constraint. A
        re-claim by the **same** block is idempotent, so a retried create is not
        a collision — which matters because the seeder re-runs on every deploy.

        **The row's primary key includes the tenant, so the constraint it enforces is per-tenant
        — and that was the whole hole.** A tenant claiming ``technical.video`` writes to
        ``TENANT#{tenant}`` while the platform's claim sits at ``TENANT#SYSTEM``: different keys,
        so the conditional put succeeded and a second block was created at a namespace the
        platform owns (verified live, ``201``). It is not a cosmetic duplicate. A namespace IS the
        identity — the ``_block`` stamp, the grant vocabulary, and the generated mapping
        path — so two blocks at one namespace generate into the same ``metadata.{namespace}.*``
        path in a shared index. ``mapping_matches`` refuses a TYPE clash, but a NEW leaf is
        applied, so a tenant could add fields under a platform-owned path.

        So the system claim is checked explicitly before the conditional put. Two writes' worth of
        rules, stated in one place, because "is this namespace available" must have exactly one
        answer.

        **The cross-partition check is a read-then-write and cannot be made atomic** — the two
        rows are in different partitions, and a transaction across them would serialize every
        block create in the platform against every other. That is acceptable here and worth
        naming: the losing window is between this read and the put, the only writer of system
        claims is the deploy-time seeder, and a system claim is never released once made. So the
        race can only be lost by a tenant create running *during* a deploy that introduces a
        brand-new platform namespace, and the tenant block that wins is then visible to exactly
        one tenant and refused for the rest — recoverable, unlike a silently shared mapping path.
        """
        if tenant_id != SYSTEM_TENANT_ID:
            platform_owner = self._namespace_claim_in(SYSTEM_TENANT_ID, namespace)
            if platform_owner is not None and platform_owner != block_id:
                raise BlockNamespaceCollisionError(
                    f"Namespace {namespace!r} belongs to the platform catalog (block "
                    f"{platform_owner!r}) and is shared by every tenant, so it cannot be claimed "
                    "here. A namespace is the _block stamp, the grant vocabulary and the storage "
                    "key: two blocks at one namespace generate into the same mapping path. Mount "
                    "the platform block instead, or extend it through its declared extension "
                    "slot (SCHEMA-043)."
                )

        item = self._item(
            tenant_id,
            SK_NAMESPACE_CLAIM.format(namespace=namespace),
            TYPE_NAMESPACE_CLAIM,
            {"namespace": namespace, "block_id": block_id},
        )
        try:
            self.table.put_item(
                Item=item,
                ConditionExpression=("attribute_not_exists(SK) OR block_id = :block_id"),
                ExpressionAttributeValues={":block_id": block_id},
            )
        except self._conflict_exc as exc:
            raise BlockNamespaceCollisionError(
                f"Namespace {namespace!r} is already claimed by another block in this "
                "tenant. A namespace is the _block stamp, the grant vocabulary and the "
                "storage key, so it cannot be shared (SCHEMA-043)."
            ) from exc

    def _namespace_claim_in(self, tenant_id: str, namespace: str) -> str | None:
        """The block id holding ``namespace`` in ONE partition, without any fallback.

        Separate from :meth:`get_namespace_claim` because the two answer different questions and
        conflating them is how the guard above would become circular: this asks "does the platform
        own it", which must not fall back to anything, while the public reader asks "who owns it as
        far as this caller can see", which must.
        """
        item = self.table.get_item(
            Key={
                "PK": _tenant_pk(tenant_id),
                "SK": SK_NAMESPACE_CLAIM.format(namespace=namespace),
            }
        ).get("Item")
        return item.get("block_id") if item else None

    def get_namespace_claim(self, tenant_id: str, namespace: str) -> str | None:
        """The block id holding ``namespace`` as far as this caller can see, or ``None``.

        Merge-aware: the caller's own claim first, then the platform's. A tenant asking who owns
        ``technical.video`` must be told the platform block rather than "nobody", because
        "nobody" is an invitation to claim it — which :meth:`claim_namespace` will then refuse.
        """
        owner = self._namespace_claim_in(tenant_id, namespace)
        if owner is not None or tenant_id == SYSTEM_TENANT_ID:
            return owner
        return self._namespace_claim_in(SYSTEM_TENANT_ID, namespace)

    _BLOCK_EVENT_SOURCE = "media-lake.schema"

    def _block_item(self, tenant_id: str, block: Block) -> dict[str, Any]:
        return self._item(
            tenant_id,
            SK_BLOCK.format(block_id=block.block_id),
            TYPE_BLOCK,
            {
                **block.model_dump(mode="json"),
                "GSI1PK": GSI1PK_RECORDS.format(tenant_id=tenant_id, record_type=TYPE_BLOCK),
                "GSI1SK": GSI1SK_STATUS_NAME.format(status=block.status, name=block.namespace),
                "GSI2PK": GSI2PK_NAMESPACE.format(tenant_id=tenant_id, namespace=block.namespace),
                "GSI2SK": GSI2SK_BLOCK,
            },
        )

    def _block_name_revision(
        self,
        tenant_id: str,
        block: Block,
        *,
        revision: int,
        name: str,
        previous_name: str | None,
        changed_at: str,
        changed_by: str | None,
        reason: str,
    ) -> dict[str, Any]:
        return name_history.name_revision_item(
            pk=_tenant_pk(tenant_id),
            tenant_id=tenant_id,
            kind="block",
            resource_id=block.block_id,
            revision=revision,
            name=name,
            previous_name=previous_name,
            changed_at=changed_at,
            changed_by=changed_by,
            reason=reason,
            event_source=self._BLOCK_EVENT_SOURCE,
            coordinate=block.namespace,
        )

    def put_block(
        self,
        tenant_id: str,
        block: Block,
        *,
        expected_revision: int | None = None,
        outbox: Sequence[OutboxEntry] = (),
    ) -> Block:
        """Write a block, keeping its GSI1 listing key and GSI2 namespace key in step.

        For a NEW block use :meth:`create_block`; for a display-name change use
        :meth:`rename_block` — both carry the name timeline. This is the plain
        replacement for every other mutable attribute.

        ``expected_revision`` (a ``PATCH`` carrying ``If-Match``) conditions the put on the
        stored row still being at the revision the caller read; a lost race is ``SCHEMA-060``.
        Absent, the put is unconditional, which is what callers without a precondition (the
        templates destination driver, the seeder) have always had.
        """
        block = block.model_copy(update={"revision": block.revision + 1})
        if expected_revision is None:
            self._write("Put", {"Item": self._block_item(tenant_id, block)}, outbox)
            return block
        condition, names, values = revision_condition(expected_revision)
        try:
            self._write(
                "Put",
                {
                    "Item": self._block_item(tenant_id, block),
                    "ConditionExpression": condition,
                    "ExpressionAttributeNames": names,
                    "ExpressionAttributeValues": values,
                },
                outbox,
            )
        except self._conflict_exc as exc:
            raise _stale(f"Block {block.block_id!r}") from exc
        return block

    def create_block(self, tenant_id: str, block: Block) -> Block:
        """Write a new block and revision 1 of its display-name timeline, atomically."""
        block = block.model_copy(update={"name_revision": 1, "revision": block.revision + 1})
        history = self._block_name_revision(
            tenant_id,
            block,
            revision=1,
            name=block.display_name,
            previous_name=None,
            changed_at=block.created_at,
            changed_by=block.created_by or None,
            reason=name_history.REASON_CREATED,
        )
        self.table.meta.client.transact_write_items(
            TransactItems=[
                {
                    "Put": {
                        "TableName": self.table.table_name,
                        "Item": self._block_item(tenant_id, block),
                        "ConditionExpression": "attribute_not_exists(SK)",
                    }
                },
                name_history.transact_put(self.table.table_name, history, lambda item: item),
            ]
        )
        return block

    def rename_block(
        self,
        tenant_id: str,
        block: Block,
        new_display_name: str,
        *,
        changed_by: str | None,
        expected_revision: int | None = None,
        outbox: Sequence[OutboxEntry] = (),
    ) -> Block:
        """Change the display name and append the history row in one transaction.

        ``block`` is the record AS READ (its ``name_revision`` is the condition);
        any other pending attribute changes on it are written too. ``expected_revision``
        adds the ``If-Match`` condition on the row revision, and a lost race on it is
        ``SCHEMA-060`` rather than the plain conditional failure.
        """
        current_revision = int(block.name_revision or 1)
        previous_name = block.display_name
        updated = block.model_copy(
            update={
                "revision": block.revision + 1,
                "display_name": new_display_name,
                "name_revision": current_revision + 1,
                "previous_display_names": [
                    *[n for n in block.previous_display_names if n != previous_name],
                    previous_name,
                ],
                "updated_at": block.updated_at or utc_iso(),
            }
        )
        history = self._block_name_revision(
            tenant_id,
            updated,
            revision=updated.name_revision,
            name=new_display_name,
            previous_name=previous_name,
            changed_at=updated.updated_at,
            changed_by=changed_by,
            reason=name_history.REASON_RENAMED,
        )
        condition = "attribute_exists(SK) AND (attribute_not_exists(#nrev) OR #nrev = :cur)"
        names = {"#nrev": name_history.NAME_REVISION_ATTR}
        values: dict[str, Any] = {":cur": current_revision}
        if expected_revision is not None:
            rev_condition, rev_names, rev_values = revision_condition(expected_revision)
            condition = f"{condition} AND ({rev_condition})"
            names.update(rev_names)
            values.update(rev_values)
        try:
            self.table.meta.client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self.table.table_name,
                            "Item": self._block_item(tenant_id, updated),
                            "ConditionExpression": condition,
                            "ExpressionAttributeNames": names,
                            "ExpressionAttributeValues": values,
                        }
                    },
                    name_history.transact_put(self.table.table_name, history, lambda item: item),
                    *_outbox_puts(outbox),
                ]
            )
        except self.table.meta.client.exceptions.TransactionCanceledException as exc:
            if expected_revision is not None and _transaction_lost_a_race(exc):
                raise _stale(f"Block {block.block_id!r}") from exc
            raise self._conflict_exc(
                {"Error": {"Code": "ConditionalCheckFailedException", "Message": str(exc)}},
                "TransactWriteItems",
            ) from exc
        return updated

    def record_block_superseded(
        self, tenant_id: str, block: Block, *, superseded_by: str, changed_by: str | None
    ) -> Block:
        """Mark ``block`` as replaced by ``superseded_by`` and record it on the timeline.

        A ``superseded`` revision keeps the name but says where the lane went, so a
        reader following old provenance to this block finds the replacement.
        """
        current_revision = int(block.name_revision or 1)
        now = utc_iso()
        updated = block.model_copy(
            update={
                "revision": block.revision + 1,
                "superseded_by": superseded_by,
                "name_revision": current_revision + 1,
                "updated_at": now,
            }
        )
        history = self._block_name_revision(
            tenant_id,
            updated,
            revision=updated.name_revision,
            name=block.display_name,
            previous_name=block.display_name,
            changed_at=now,
            changed_by=changed_by,
            reason=name_history.REASON_SUPERSEDED,
        )
        self.table.meta.client.transact_write_items(
            TransactItems=[
                {
                    "Put": {
                        "TableName": self.table.table_name,
                        "Item": self._block_item(tenant_id, updated),
                        "ConditionExpression": "attribute_exists(SK)",
                    }
                },
                name_history.transact_put(self.table.table_name, history, lambda item: item),
            ]
        )
        return updated

    def list_block_name_history(self, tenant_id: str, block_id: str) -> list[dict[str, Any]]:
        """Every display name the block has had, oldest first (contract ``nameRevision``).

        Falls back to the system partition like every other block read: a seeded lane's
        timeline lives where the block does.
        """
        rows = name_history.list_name_history(self.table, _tenant_pk(tenant_id), "block", block_id)
        if rows or tenant_id == SYSTEM_TENANT_ID:
            return rows
        return name_history.list_name_history(
            self.table, _tenant_pk(SYSTEM_TENANT_ID), "block", block_id
        )

    def get_block(self, tenant_id: str, block_id: str) -> Block | None:
        item = self._get_with_system_fallback(tenant_id, SK_BLOCK.format(block_id=block_id))
        return Block.model_validate(strip_dynamo_keys(item)) if item else None

    def get_block_by_namespace(self, tenant_id: str, namespace: str) -> Block | None:
        """Resolve a block by its wire identifier, the caller's partition first.

        ``GSI2PK`` carries no ``{scope}`` segment: a namespace is
        unique per tenant on its own, and including the scope meant one namespace
        could be claimed once per scope — a collision the ``_block`` stamp cannot
        express, because the stamp is ``{namespace}@{major}`` with no scope in it.

        **Falls back to the system catalog, and now has a production caller that needs it.**
        ``GSI2PK`` embeds the tenant, so the tenant-only form answered ``None`` for every
        seeded lane — and the namespace config route (``api/routes/blocks.py``) resolves a segment block's
        ``granularityPolicy`` through here. Without the fallback a platform-authored lane
        with no retired-model binding surfaced no policy at all, which the config route cannot
        distinguish from "this lane declares none" and so indexes at source grain.

        Fallback rather than merge for the same reason as
        :meth:`_query_prefix_with_system_fallback`: a namespace resolves to exactly one
        block (``claim_namespace`` refuses one the platform owns), so there is nothing to
        interleave — and if a tenant does hold one, that is the block its instances validate
        against.
        """
        block = self._block_by_namespace_in(tenant_id, namespace)
        if block is not None or tenant_id == SYSTEM_TENANT_ID:
            return block
        return self._block_by_namespace_in(SYSTEM_TENANT_ID, namespace)

    def _block_by_namespace_in(self, tenant_id: str, namespace: str) -> Block | None:
        """The block at ``namespace`` in ONE partition, or None."""
        result = self.table.query(
            IndexName=GSI2,
            KeyConditionExpression="GSI2PK = :pk AND GSI2SK = :sk",
            ExpressionAttributeValues={
                ":pk": GSI2PK_NAMESPACE.format(tenant_id=tenant_id, namespace=namespace),
                ":sk": GSI2SK_BLOCK,
            },
            Limit=1,
        )
        items = result.get("Items", [])
        return Block.model_validate(strip_dynamo_keys(items[0])) if items else None

    def set_block_status(
        self,
        tenant_id: str,
        block: Block,
        status: str,
        updated_at: str,
        *,
        outbox: Sequence[OutboxEntry] = (),
    ) -> None:
        """Move a block to ``status``, rewriting ``GSI1SK`` in the same write.

        Both in one ``UpdateItem`` so they cannot disagree: ``GSI1SK`` embeds the
        status, so writing the attribute alone leaves the block listed under its
        old status forever. The retired model had this coupling and this repository keeps it
        deliberately rather than losing it in the key redesign.
        """
        self._write(
            "Update",
            {
                "Key": {
                    "PK": _tenant_pk(tenant_id),
                    "SK": SK_BLOCK.format(block_id=block.block_id),
                },
                "UpdateExpression": (
                    "SET #s = :status, GSI1SK = :gsi1sk, updated_at = :updated_at, "
                    "#rev = if_not_exists(#rev, :zero) + :one"
                ),
                "ExpressionAttributeNames": {"#s": "status", "#rev": REVISION_ATTR},
                "ExpressionAttributeValues": {
                    ":status": status,
                    ":gsi1sk": GSI1SK_STATUS_NAME.format(status=status, name=block.namespace),
                    ":updated_at": updated_at,
                    ":zero": 0,
                    ":one": 1,
                },
            },
            outbox,
        )

    def list_blocks(self, tenant_id: str, *, status: str | None = None) -> list[Block]:
        """Every block visible to ``tenant_id``, optionally of one ``status``.

        The status filter is a ``GSI1SK`` prefix on BOTH partitions. It used to skip the
        system merge whenever a status was given, so `GET /schemas/blocks` answered 14 and
        `?status=active` answered 0 on a catalog whose every block is active. Both partitions
        page to the end under the same ceilings as :meth:`_list_with_system`.
        """
        sk_prefix = GSI1SK_STATUS_NAME.format(status=status, name="") if status else None
        items = self._query_listing(
            tenant_id,
            TYPE_BLOCK,
            cap=MAX_SYSTEM_CATALOG_SIZE
            if tenant_id == SYSTEM_TENANT_ID
            else MAX_TENANT_CATALOG_SIZE,
            sk_prefix=sk_prefix,
        )
        if tenant_id != SYSTEM_TENANT_ID:
            shadowed = {i.get("block_id") for i in items}
            system_pk = _tenant_pk(SYSTEM_TENANT_ID)
            for item in self._query_listing(
                SYSTEM_TENANT_ID, TYPE_BLOCK, cap=MAX_SYSTEM_CATALOG_SIZE, sk_prefix=sk_prefix
            ):
                if item.get("PK") == system_pk and item.get("block_id") not in shadowed:
                    items.append(item)
        return [Block.model_validate(strip_dynamo_keys(i)) for i in items]

    def list_block_version_statuses(self, tenant_id: str) -> dict[str, list[tuple[int, str]]]:
        """``{block_id: [(major, status), ...]}`` for every block visible to ``tenant_id``.

        Two paged GSI1 reads (tenant, then system) instead of one base-table query per block,
        so a list route can derive every block's ``resolvableMajor`` without N+1 reads. The
        majors of a block come from ONE partition, the tenant's when it holds any and the
        system's otherwise, matching :meth:`_query_prefix_with_system_fallback`. GSI1 is
        eventually consistent, which is acceptable for a listing; the single-block route reads
        the base table.
        """

        def _by_block(rows: list[dict[str, Any]]) -> dict[str, list[tuple[int, str]]]:
            grouped: dict[str, list[tuple[int, str]]] = {}
            for row in rows:
                block_id = row.get("block_id")
                major = row.get("major")
                if not block_id or major is None:
                    continue
                grouped.setdefault(str(block_id), []).append((int(major), str(row.get("status"))))
            return grouped

        # Majors accumulate (every block has one or more), so both reads use the larger
        # ceiling: the system catalog's 500-record bound is sized for blocks, not majors.
        merged = _by_block(
            self._query_listing(tenant_id, TYPE_BLOCK_VERSION, cap=MAX_TENANT_CATALOG_SIZE)
        )
        if tenant_id != SYSTEM_TENANT_ID:
            system = _by_block(
                self._query_listing(
                    SYSTEM_TENANT_ID, TYPE_BLOCK_VERSION, cap=MAX_TENANT_CATALOG_SIZE
                )
            )
            for block_id, majors in system.items():
                merged.setdefault(block_id, majors)
        return merged

    # ------------------------------------------------------------------
    # BlockVersion
    # ------------------------------------------------------------------

    def put_block_version(
        self,
        tenant_id: str,
        version: BlockVersion,
        *,
        expect_new: bool = False,
        expected_status: str | None = None,
        outbox: Sequence[OutboxEntry] = (),
    ) -> BlockVersion:
        """Write one major of a block, conditionally when asked.

        The major is zero-padded in the sort key so lexical order equals numeric
        order — unpadded, ``MAJOR#10`` sorts before ``MAJOR#2`` and
        "latest major" reads the wrong row.

        ``expect_new`` conditions the put on the major not existing yet (create);
        ``expected_status`` conditions it on the stored status being the one the
        caller read (lifecycle transitions). A failed condition raises
        :class:`BlockVersionWriteConflictError` instead of silently replacing the
        winner — which is how a published major used to be overwritten.
        """
        item = self._item(
            tenant_id,
            SK_BLOCK_VERSION.format(
                block_id=version.block_id, padded_major=padded_major(version.major)
            ),
            TYPE_BLOCK_VERSION,
            {
                **version.model_dump(mode="json"),
                "GSI1PK": GSI1PK_RECORDS.format(
                    tenant_id=tenant_id, record_type=TYPE_BLOCK_VERSION
                ),
                "GSI1SK": GSI1SK_STATUS_NAME.format(
                    status=version.status,
                    name=GSI1_NAME_BLOCK_MAJOR.format(
                        block_id=version.block_id, padded_major=padded_major(version.major)
                    ),
                ),
                "GSI2PK": GSI2PK_NAMESPACE.format(tenant_id=tenant_id, namespace=version.block_id),
                "GSI2SK": GSI2SK_MAJOR.format(padded_major=padded_major(version.major)),
            },
        )
        kwargs: dict[str, Any] = {"Item": item}
        if expect_new and expected_status is not None:
            raise ValueError("expect_new and expected_status are mutually exclusive")
        if expect_new:
            kwargs["ConditionExpression"] = "attribute_not_exists(SK)"
        elif expected_status is not None:
            kwargs["ConditionExpression"] = "#status = :expected"
            kwargs["ExpressionAttributeNames"] = {"#status": "status"}
            kwargs["ExpressionAttributeValues"] = {":expected": expected_status}
        try:
            self._write("Put", kwargs, outbox)
        except self._conflict_exc as exc:
            if expect_new:
                raise BlockVersionWriteConflictError(
                    f"{version.block_id}@{version.major} was created concurrently (SCHEMA-063)."
                ) from exc
            raise BlockVersionWriteConflictError(
                f"{version.block_id}@{version.major} is no longer {expected_status}; another "
                "request changed it first (SCHEMA-063)."
            ) from exc
        return version

    def advance_latest_major(self, tenant_id: str, block_id: str, major: int) -> None:
        """Move ``latest_major`` forward to ``major`` — never backward.

        A targeted conditional update rather than a whole-record put, so two
        publishes of different majors cannot regress the counter: the one whose
        major is lower simply finds the condition false and leaves the higher
        value in place.
        """
        try:
            self.table.update_item(
                Key={
                    "PK": _tenant_pk(tenant_id),
                    "SK": SK_BLOCK.format(block_id=block_id),
                },
                # The revision moves too: `latestMajor` is part of the block's ETag, so a
                # PATCH that read the block before this publish must lose its If-Match.
                UpdateExpression="SET latest_major = :m, #rev = if_not_exists(#rev, :zero) + :one",
                ConditionExpression="attribute_not_exists(latest_major) OR latest_major < :m",
                ExpressionAttributeNames={"#rev": REVISION_ATTR},
                ExpressionAttributeValues={":m": major, ":zero": 0, ":one": 1},
            )
        except self._conflict_exc:
            logger.info(
                "latest_major already at or past the published major",
                extra={"block_id": block_id, "major": major},
            )

    def get_block_version(self, tenant_id: str, block_id: str, major: int) -> BlockVersion | None:
        """``(blockId, major)`` is the key — one ``GetItem``, no indirection."""
        item = self._get_with_system_fallback(
            tenant_id,
            SK_BLOCK_VERSION.format(block_id=block_id, padded_major=padded_major(major)),
        )
        return BlockVersion.model_validate(strip_dynamo_keys(item)) if item else None

    def list_block_versions(self, tenant_id: str, block_id: str) -> list[BlockVersion]:
        """Every major of one block, ascending, from the partition that owns the block.

        A base-table query on the block's own prefix, not a GSI: the majors sort
        beneath their block by construction, so the answer needs no index and is
        strongly consistent — which matters when the caller is about to publish
        the next major.

        **The system fallback is what makes a seeded block mountable.** Without it this read
        addressed the caller's partition only, so ``GET /schemas/blocks/{id}/versions`` answered
        ``0`` for every one of the fourteen catalog blocks while their fourteen ACTIVE majors sat
        in the system partition — verified live on ``technical.video``. An author choosing which
        major to mount saw none, and a UI could only conclude the block had never been published.
        """
        return sorted(
            (
                BlockVersion.model_validate(strip_dynamo_keys(row))
                for row in self._query_prefix_with_system_fallback(
                    tenant_id, SK_BLOCK_VERSION_PREFIX.format(block_id=block_id)
                )
            ),
            key=lambda version: version.major,
        )

    def resolve_field_id_by_name(
        self, tenant_id: str, block_id: str, major: int, name: str
    ) -> str | None:
        """Resolve ``(blockId, major, name)`` to a field id.

        The authoring UI needs name → id, because a human types a name. This
        reads the ``BlockVersion``'s own field list rather than a GSI, and that
        is the whole point: uniqueness of ``(blockId, major, name)`` is validated
        **inside the single BlockVersion item write**, so the item is the
        only place the answer is guaranteed unique and strongly consistent. A GSI
        lookup would be eventually consistent and non-unique — it could return
        one of two ids that a concurrent create had just made ambiguous.

        ``major`` is required rather than defaulted to "latest": a name resolves
        to different ids across majors by design (a rename mints a new major),
        so a silent "latest" would answer a question the caller did not ask.
        """
        version = self.get_block_version(tenant_id, block_id, major)
        if version is None:
            return None
        for ref in version.fields:
            if ref.name == name:
                return ref.field_id
        return None

    # ------------------------------------------------------------------
    # BlockConfig — the instance plane
    # ------------------------------------------------------------------

    def put_block_config(
        self,
        tenant_id: str,
        block_id: str,
        config: BlockConfig,
        *,
        expected_revision: int | None = None,
    ) -> BlockConfig:
        """Per-tenant instance-metadata configuration for a block.

        Sorts beneath the block but outside the ``#MAJOR#`` prefix, so listing a
        block's majors never has to filter it out — and so a config edit can
        never be mistaken for a version write.

        ``expected_revision`` is the revision the caller's ``If-Match`` was checked against
        (0 when no row existed, or the row predates the attribute). The put is conditioned on
        it, so two editors holding one ETag cannot both win: the loser gets ``SCHEMA-060``.
        """
        base = config.revision if expected_revision is None else expected_revision
        config = config.model_copy(update={"revision": base + 1})
        item = self._item(
            tenant_id,
            SK_BLOCK_CONFIG.format(block_id=block_id),
            TYPE_BLOCK_CONFIG,
            {"block_id": block_id, **config.model_dump(mode="json")},
        )
        if expected_revision is None:
            self.table.put_item(Item=item)
            return config
        if expected_revision == 0:
            # "No row" and "a row with no revision" both read as 0.
            condition = "attribute_not_exists(SK) OR attribute_not_exists(#rev) OR #rev = :zero"
            names = {"#rev": REVISION_ATTR}
            values: dict[str, Any] = {":zero": 0}
        else:
            condition, names, values = revision_condition(expected_revision)
        try:
            self.table.put_item(
                Item=item,
                ConditionExpression=condition,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except self._conflict_exc as exc:
            raise _stale(f"The config of block {block_id!r}") from exc
        return config

    def get_block_config(
        self, tenant_id: str, block_id: str, *, consistent: bool = False
    ) -> BlockConfig | None:
        """A block's config, from the caller's partition or the system catalog's.

        Merge-aware for the same reason the block itself is: a system block's config lives with
        the block, in the system partition. Reading only the caller's returned ``None``, which
        every caller substitutes with a default ``BlockConfig()`` — so a seeded block reported
        platform defaults instead of its authored ``versioningEnabled`` and ``promotionPolicy``,
        and reported them CONFIDENTLY. That is the quietest of the three merge holes precisely
        because a default is plausible: nothing looks wrong until a promotion policy fails to
        apply.
        """
        item = self._get_with_system_fallback(
            tenant_id, SK_BLOCK_CONFIG.format(block_id=block_id), consistent=consistent
        )
        return BlockConfig.model_validate(strip_dynamo_keys(item)) if item else None

    # ------------------------------------------------------------------
    # SchemaProfile and its Mounts
    # ------------------------------------------------------------------

    def put_profile(self, tenant_id: str, profile: SchemaProfile) -> SchemaProfile:
        """Write the profile record itself. Its mounts are separate rows.

        Separate because a mount table grows and a profile item has a 400 KB
        ceiling, and because a mount is individually addressable by path — which
        is what lets ``If-Match`` guard a single mount edit rather than the whole
        table.

        Unconditional: for a create and for the seeder. An edit of an existing profile or of
        its mounts goes through :meth:`commit_profile_change`, which is conditional.
        """
        self.table.put_item(Item=self._profile_item(tenant_id, profile))
        return profile

    def _profile_item(self, tenant_id: str, profile: SchemaProfile) -> dict[str, Any]:
        return self._item(
            tenant_id,
            SK_PROFILE.format(profile_id=profile.profile_id),
            TYPE_PROFILE,
            {
                **profile.model_dump(mode="json", exclude={"mounts"}),
                "GSI1PK": GSI1PK_RECORDS.format(tenant_id=tenant_id, record_type=TYPE_PROFILE),
                "GSI1SK": GSI1SK_STATUS_NAME.format(
                    status=profile.assignment, name=profile.profile_id
                ),
            },
        )

    def commit_profile_change(
        self,
        tenant_id: str,
        profile: SchemaProfile,
        *,
        expected_revision: int,
        create_mounts: list[Mount] | tuple[Mount, ...] = (),
        update_mounts: list[Mount] | tuple[Mount, ...] = (),
        delete_mounts: list[Mount] | tuple[Mount, ...] = (),
        outbox: Sequence[OutboxEntry] = (),
    ) -> SchemaProfile:
        """Write a profile edit and its mount changes in ONE transaction, or not at all.

        ``profile`` is the profile AFTER the edit (its ``revision`` already bumped by the
        route); ``expected_revision`` is the revision the route read, checked ``If-Match``
        against, and validated the mount set at. The profile put is conditioned on that
        revision, so the transaction commits only if the table the route validated is still
        the table being replaced.

        This replaced two unconditional writes (``put_mount`` then ``put_profile``). Two
        writers holding the same ETag both passed the route's compare and both wrote, which
        persisted two mounts of one block at one position (conflict class 9) and left the
        profile failing every compile with ``SCHEMA-056``.

        A created mount's row is also conditioned on not existing yet, so a path a stale
        mount row already occupies is refused rather than overwritten.

        Raises:
            StalePreconditionError: ``SCHEMA-060``, when another writer changed the profile
                or one of its mounts first.
        """
        condition, names, values = revision_condition(expected_revision)
        items: list[dict[str, Any]] = [
            {
                "Put": {
                    "TableName": self.table.table_name,
                    "Item": self._profile_item(tenant_id, profile),
                    "ConditionExpression": condition,
                    "ExpressionAttributeNames": names,
                    "ExpressionAttributeValues": values,
                }
            }
        ]
        for mount in create_mounts:
            items.append(
                {
                    "Put": {
                        "TableName": self.table.table_name,
                        "Item": self._mount_item(tenant_id, profile.profile_id, mount),
                        "ConditionExpression": "attribute_not_exists(SK)",
                    }
                }
            )
        for mount in update_mounts:
            items.append(
                {
                    "Put": {
                        "TableName": self.table.table_name,
                        "Item": self._mount_item(tenant_id, profile.profile_id, mount),
                        "ConditionExpression": "attribute_exists(SK)",
                    }
                }
            )
        for mount in delete_mounts:
            items.append(
                {
                    "Delete": {
                        "TableName": self.table.table_name,
                        "Key": {
                            "PK": _tenant_pk(tenant_id),
                            "SK": mount_sort_key(profile.profile_id, mount),
                        },
                        "ConditionExpression": "attribute_exists(SK)",
                    }
                }
            )
        items.extend(_outbox_puts(outbox))
        client = self.table.meta.client
        try:
            client.transact_write_items(TransactItems=items)
        except client.exceptions.TransactionCanceledException as exc:
            if _transaction_lost_a_race(exc):
                raise _stale(f"Profile {profile.profile_id!r}") from exc
            raise
        return profile

    def get_profile(
        self, tenant_id: str, profile_id: str, *, consistent: bool = False
    ) -> SchemaProfile | None:
        """The profile with its mounts attached, so a caller cannot forget them.

        A profile without its mounts is not a partial answer — it is a profile
        that composes to nothing, and returning one would make an empty
        compilation look like a valid result.

        ``consistent=True`` is for a mutation: the profile row is read FIRST and the mounts
        after it, both strongly consistent. That order is what makes the revision a safe
        guard for the mount set. A write that lands between the two reads moves the stored
        revision past the one read, so the conditional commit fails; reading mounts first
        could pair an old mount set with a new revision and validate the wrong table.
        """
        sort_key = SK_PROFILE.format(profile_id=profile_id)
        item = self.table.get_item(
            Key={"PK": _tenant_pk(tenant_id), "SK": sort_key}, ConsistentRead=consistent
        ).get("Item")
        # The mounts must come from the SAME partition the profile did. Reading a system
        # profile's mounts under the caller's tenant returns none, and a profile with no mounts
        # compiles to nothing — which would make an empty artifact look like a valid answer.
        owning_tenant = tenant_id
        if item is None and tenant_id != SYSTEM_TENANT_ID:
            item = self.table.get_item(
                Key={"PK": _tenant_pk(SYSTEM_TENANT_ID), "SK": sort_key},
                ConsistentRead=consistent,
            ).get("Item")
            owning_tenant = SYSTEM_TENANT_ID
        if not item:
            return None
        profile = SchemaProfile.model_validate(strip_dynamo_keys(item))
        object.__setattr__(
            profile,
            "mounts",
            self.list_mounts(owning_tenant, profile_id, consistent=consistent),
        )
        return profile

    def list_profiles(self, tenant_id: str) -> list[SchemaProfile]:
        """Every profile visible to ``tenant_id``, each with its mounts attached.

        Mounts are hydrated HERE, from each profile's OWN partition, for the same reason
        :meth:`get_profile` does it: a system profile's mounts live under ``TENANT#SYSTEM``, so
        a caller that queries them under its own tenant gets none — and a profile with no
        mounts composes to nothing, which makes an empty compilation look like a valid result.

        That is not hypothetical. It shipped: `GET /schemas/profiles` and
        `GET /schemas/profiles/{id}` both called `list_mounts(context.tenant_id, …)` and
        returned `"mounts": []` for all nine seeded system profiles on a fresh deployment,
        while the 42 mount rows sat correctly in the SYSTEM partition. `get_profile` already
        had the guard and its docstring already stated the rule; the routes re-queried and
        discarded it. Attaching mounts on the way out of the repository removes the option:
        there is no longer a profile-shaped value in the system that a route could serialize
        with the wrong mounts, because the only way to obtain one carries them.
        """
        items = self._list_with_system(tenant_id, TYPE_PROFILE, id_key="profile_id")
        profiles: list[SchemaProfile] = []
        for item in items:
            profile = SchemaProfile.model_validate(strip_dynamo_keys(item))
            # The partition the ROW came from, not the caller's. `_list_with_system` merges two
            # partitions, so the owner has to be read off each item rather than assumed.
            owning_tenant = _tenant_of_pk(item.get("PK"), default=tenant_id)
            object.__setattr__(
                profile, "mounts", self.list_mounts(owning_tenant, profile.profile_id)
            )
            profiles.append(profile)
        return profiles

    def put_mount(self, tenant_id: str, profile_id: str, mount: Mount) -> Mount:
        """Write one mount of a profile, keyed by :func:`mount_sort_key`.

        Unconditional and outside any transaction, so it is for the seeder only. The mount
        routes go through :meth:`commit_profile_change`.
        """
        self.table.put_item(Item=self._mount_item(tenant_id, profile_id, mount))
        return mount

    def _mount_item(self, tenant_id: str, profile_id: str, mount: Mount) -> dict[str, Any]:
        return self._item(
            tenant_id,
            mount_sort_key(profile_id, mount),
            TYPE_MOUNT,
            {
                "profile_id": profile_id,
                **mount.model_dump(mode="json"),
                "GSI1PK": GSI1PK_RECORDS.format(tenant_id=tenant_id, record_type=TYPE_MOUNT),
                "GSI1SK": GSI1SK_STATUS_NAME.format(status=mount.kind, name=mount.mount_id),
            },
        )

    def get_mount(self, tenant_id: str, profile_id: str, path: str) -> Mount | None:
        """A path mount, by the ``(profileId, path)`` key the design specifies."""
        item = self.table.get_item(
            Key={
                "PK": _tenant_pk(tenant_id),
                "SK": SK_MOUNT.format(profile_id=profile_id, path=path),
            }
        ).get("Item")
        return Mount.model_validate(strip_dynamo_keys(item)) if item else None

    def list_mounts(
        self, tenant_id: str, profile_id: str, *, consistent: bool = False
    ) -> list[Mount]:
        """Every mount of a profile — path mounts and slot mounts both.

        Two queries rather than one prefix, because slot mounts key on a
        different tuple entirely. A single ``PROFILE#{id}#`` prefix would
        also sweep in the profile's own row, and filtering by ``Type`` after the
        fact is how a listing quietly starts depending on the discriminator.
        """
        mounts: list[Mount] = []
        for prefix in (
            SK_MOUNT_PREFIX.format(profile_id=profile_id),
            SK_SLOT_MOUNT_PREFIX.format(profile_id=profile_id),
        ):
            start_key: dict[str, Any] | None = None
            while True:
                params: dict[str, Any] = {
                    "KeyConditionExpression": "PK = :pk AND begins_with(SK, :prefix)",
                    "ExpressionAttributeValues": {
                        ":pk": _tenant_pk(tenant_id),
                        ":prefix": prefix,
                    },
                }
                if consistent:
                    params["ConsistentRead"] = True
                if start_key:
                    params["ExclusiveStartKey"] = start_key
                result = self.table.query(**params)
                mounts.extend(
                    Mount.model_validate(strip_dynamo_keys(i)) for i in result.get("Items", [])
                )
                start_key = result.get("LastEvaluatedKey")
                if not start_key:
                    break
        return mounts

    def delete_mount(self, tenant_id: str, profile_id: str, mount: Mount) -> None:
        """Unconditional single-row delete, for :meth:`delete_profile` (seeder retirement).

        The mount routes delete through :meth:`commit_profile_change` instead.
        """
        self.table.delete_item(
            Key={"PK": _tenant_pk(tenant_id), "SK": mount_sort_key(profile_id, mount)}
        )

    # ------------------------------------------------------------------
    # Axis
    # ------------------------------------------------------------------

    def delete_profile(self, tenant_id: str, profile_id: str) -> int:
        """Delete a profile AND every mount under it, in the partition named. Returns the
        number of mounts removed.

        Together, never the row alone: a mount whose profile is gone is still found by
        :meth:`list_mounts` on its prefix, so a later profile reusing the id would inherit
        it — which is also why retired ids are reserved in the catalog. Mounts first, so an
        interruption leaves a profile with fewer mounts (visible, retried on the next run)
        rather than orphaned mounts with no profile (invisible).

        Idempotent: deleting a profile that is not there removes nothing and returns 0.
        """
        mounts = self.list_mounts(tenant_id, profile_id)
        for mount in mounts:
            self.delete_mount(tenant_id, profile_id, mount)
        self.table.delete_item(
            Key={"PK": _tenant_pk(tenant_id), "SK": SK_PROFILE.format(profile_id=profile_id)}
        )
        return len(mounts)

    def put_axis(self, tenant_id: str, axis: Axis) -> Axis:
        item = self._item(
            tenant_id,
            SK_AXIS.format(axis_id=axis.axis_id),
            TYPE_AXIS,
            {
                **axis.model_dump(mode="json"),
                "GSI1PK": GSI1PK_RECORDS.format(tenant_id=tenant_id, record_type=TYPE_AXIS),
                "GSI1SK": GSI1SK_STATUS_NAME.format(
                    status="exclusive" if axis.exclusive else "inclusive", name=axis.axis_id
                ),
            },
        )
        self.table.put_item(Item=item)
        return axis

    def get_axis(self, tenant_id: str, axis_id: str) -> Axis | None:
        item = self._get_with_system_fallback(tenant_id, SK_AXIS.format(axis_id=axis_id))
        return Axis.model_validate(strip_dynamo_keys(item)) if item else None

    def list_axes(self, tenant_id: str) -> list[Axis]:
        items = self._list_with_system(tenant_id, TYPE_AXIS, id_key="axis_id")
        return [Axis.model_validate(strip_dynamo_keys(i)) for i in items]

    def record_path_removal(
        self,
        tenant_id: str,
        *,
        profile_id: str,
        mount_id: str,
        profile_revision: int,
        attributes: dict[str, Any],
    ) -> bool:
        """Record one mount removal's path-removal plan. Idempotent.

        A conditional put on the key that names the removal exactly, so an at-least-once
        redelivery of the same ``PathRemovalRequested`` writes nothing and reports
        ``False`` rather than failing the batch. ``True`` when this call wrote the row.
        """
        item = self._item(
            tenant_id,
            SK_PATH_REMOVAL.format(
                profile_id=profile_id, mount_id=mount_id, profile_revision=profile_revision
            ),
            TYPE_PATH_REMOVAL,
            {
                **attributes,
                "profile_id": profile_id,
                "mount_id": mount_id,
                "profile_revision": profile_revision,
                "recorded_at": utc_iso(),
            },
        )
        try:
            self.table.put_item(Item=item, ConditionExpression="attribute_not_exists(SK)")
        except self._conflict_exc:
            return False
        return True

    def put_dependent(
        self, tenant_id: str, target: str, dependent: str, attributes: dict[str, Any] | None = None
    ) -> None:
        """Record that ``dependent`` depends on ``target``.

        Storage only. **The impact traversal owns the key semantics** — what a target is,
        what a dependent is, and what the two-hop ``dependents`` report means.
        It lives here so the key model is settled in one place rather than
        appearing later with a different partition convention
        from everything around it.
        """
        self.table.put_item(
            Item=self._item(
                tenant_id,
                SK_DEPENDENT.format(target=target, dependent=dependent),
                TYPE_DEPENDENT,
                {"target": target, "dependent": dependent, **(attributes or {})},
            )
        )

    def list_dependents(self, tenant_id: str, target: str) -> list[dict[str, Any]]:
        """Everything depending on ``target``, one hop. Paged to exhaustion.

        A 1 MB truncation here would under-report dependents, and an archive
        refusal that under-reports is worse than none: it would let a major be
        archived out from under a mount that the truncated page did not name.
        """
        rows: list[dict[str, Any]] = []
        start_key: dict[str, Any] | None = None
        while True:
            params: dict[str, Any] = {
                "KeyConditionExpression": "PK = :pk AND begins_with(SK, :prefix)",
                "ExpressionAttributeValues": {
                    ":pk": _tenant_pk(tenant_id),
                    ":prefix": SK_DEPENDENT_PREFIX.format(target=target),
                },
            }
            if start_key:
                params["ExclusiveStartKey"] = start_key
            result = self.table.query(**params)
            rows.extend(strip_dynamo_keys(i) for i in result.get("Items", []))
            start_key = result.get("LastEvaluatedKey")
            if not start_key:
                return rows

    def delete_dependent(self, tenant_id: str, target: str, dependent: str) -> None:
        self.table.delete_item(
            Key={
                "PK": _tenant_pk(tenant_id),
                "SK": SK_DEPENDENT.format(target=target, dependent=dependent),
            }
        )
