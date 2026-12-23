"""DynamoDB repository for the schema records.

One table, one partition per tenant, and — the correction made here — **the
id is the key**. The retired model's identity was ``(scope, grain, name)``, none of which a
caller holds when it has an id, so it maintained a ``SCHEMAID#{id}`` lookup row
and spent two to three ``GetItem`` calls resolving a definition by id, plus an
extra write on every create and update to keep that row in step. Here a block
or field resolves in **one** ``GetItem`` and there is no lookup row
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
    NotDeletableError,
    SecondDraftError,
    StalePreconditionError,
)
from domain.records import (
    Block,
    BlockConfig,
    BlockVersion,
    Field,
    Presentation,
)
from domain.semver import padded_major, padded_version
from domain.vocabulary import VersionStatus
from infra.constants import (
    GSI1,
    GSI1_NAME_BLOCK_DRAFT,
    GSI1_NAME_BLOCK_VERSION,
    GSI1PK_RECORDS,
    GSI1SK_STATUS_NAME,
    GSI2,
    GSI2PK_NAMESPACE,
    GSI2SK_BLOCK,
    GSI2SK_BLOCK_VERSION,
    GSI2SK_DRAFT,
    MAX_SYSTEM_CATALOG_SIZE,
    MAX_TENANT_CATALOG_SIZE,
    SK_BLOCK,
    SK_BLOCK_CONFIG,
    SK_BLOCK_DRAFT,
    SK_BLOCK_MAJOR_PREFIX,
    SK_BLOCK_VERSION,
    SK_BLOCK_VERSION_PREFIX,
    SK_FIELD,
    SK_NAMESPACE_CLAIM,
    SYSTEM_TENANT_ID,
    TABLE_NAME_ENV_VAR,
    TYPE_BLOCK,
    TYPE_BLOCK_CONFIG,
    TYPE_BLOCK_VERSION,
    TYPE_FIELD,
    TYPE_NAMESPACE_CLAIM,
)

from shared_utilities import build_tenant_pk, name_history
from shared_utilities.dynamo_utils import floats_to_decimal, strip_dynamo_keys
from shared_utilities.outbox import OutboxEntry, outbox_table_name
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)
_dynamodb = boto3.resource("dynamodb")

__all__ = ["RecordRepository"]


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
    and assuming its own is how a system block's rows get looked for under the tenant.

    Falls back to ``default`` rather than raising. A row whose ``PK`` does not parse is a row
    this code did not write; the caller's own partition is the safe guess because it can only
    under-report and can never read another tenant's rows.
    """
    if not isinstance(partition_key, str):
        return default
    prefix = build_tenant_pk("")
    if not partition_key.startswith(prefix):
        return default
    return partition_key[len(prefix) :] or default


#: The stored attribute every guarded write conditions on. See ``Block.revision``.
REVISION_ATTR = "revision"


def revision_condition(expected: int) -> tuple[str, dict[str, str], dict[str, Any]]:
    """``(ConditionExpression, names, values)`` for "the row exists at ``expected``".

    An existing row with no ``revision`` attribute was written before the attribute existed
    and reads as revision 0 , so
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
    # EMPTY catalog: `GET /schemas/blocks` answers `items: 0` and no seeded block
    # resolves.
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
        self._refuse_platform_owned(tenant_id, namespace, block_id)
        item = self._claim_item(tenant_id, namespace, block_id)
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

    def _refuse_platform_owned(self, tenant_id: str, namespace: str, block_id: str) -> None:
        """Refuse a tenant claim on a namespace the platform catalog already owns."""
        if tenant_id == SYSTEM_TENANT_ID:
            return
        platform_owner = self._namespace_claim_in(SYSTEM_TENANT_ID, namespace)
        if platform_owner is not None and platform_owner != block_id:
            raise BlockNamespaceCollisionError(
                f"Namespace {namespace!r} belongs to the platform catalog (block "
                f"{platform_owner!r}) and is shared by every tenant, so it cannot be claimed "
                "here. A namespace is the _block stamp, the grant vocabulary and the storage "
                "key: two blocks at one namespace generate into the same mapping path. Copy "
                "the platform block into a tenant fork instead, or add an extension block "
                "that extends it (SCHEMA-043)."
            )

    def _claim_item(self, tenant_id: str, namespace: str, block_id: str) -> dict[str, Any]:
        return self._item(
            tenant_id,
            SK_NAMESPACE_CLAIM.format(namespace=namespace),
            TYPE_NAMESPACE_CLAIM,
            {"namespace": namespace, "block_id": block_id},
        )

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
        expect_new: bool = False,
        outbox: Sequence[OutboxEntry] = (),
    ) -> Block:
        """Write a block, keeping its GSI1 listing key and GSI2 namespace key in step.

        For a NEW block use :meth:`create_block`; for a display-name change use
        :meth:`rename_block` — both carry the name timeline. This is the plain
        replacement for every other mutable attribute.

        ``expected_revision`` (a ``PATCH`` carrying ``If-Match``) conditions the put on the
        stored row still being at the revision the caller read; a lost race is ``SCHEMA-060``.
        Absent, the put is unconditional. That is a whole-item write, so from a stale read it can
        LOWER ``publish_seq`` or ``latest_major``: a caller that has no precondition and may race a
        publish uses ``expect_new`` (the put only creates) or :meth:`advance_seeded_major`.

        ``expect_new`` conditions the put on no row existing, and a lost race raises
        ``SCHEMA-060``.
        """
        block = block.model_copy(update={"revision": block.revision + 1})
        if expect_new:
            try:
                self._write(
                    "Put",
                    {
                        "Item": self._block_item(tenant_id, block),
                        "ConditionExpression": "attribute_not_exists(SK)",
                    },
                    outbox,
                )
            except self._conflict_exc as exc:
                raise _stale(f"Block {block.block_id!r}") from exc
            return block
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
        block, items = self._create_block_items(tenant_id, block)
        self.table.meta.client.transact_write_items(TransactItems=items)
        return block

    def create_block_with_claim(
        self,
        claim_tenant_id: str,
        block_tenant_id: str,
        block: Block,
        *,
        applies_to: Sequence[str] = (),
    ) -> Block:
        """Claim the namespace, write the block and its first config row in ONE transaction.

        Creating an extension block used to be three writes (claim, block, config), and a failure
        after the block left an extension block with no ``applies_to``, which reads as a type. A
        failure now leaves nothing: no block row, no claim, no config. The platform-owned check
        stays a read before the transaction (see :meth:`claim_namespace`); the claim's own
        condition is inside it, so a namespace another block holds cancels the whole write as
        :class:`BlockNamespaceCollisionError`.
        """
        self._refuse_platform_owned(claim_tenant_id, block.namespace, block.block_id)
        block, items = self._create_block_items(block_tenant_id, block)
        claim = {
            "Put": {
                "TableName": self.table.table_name,
                "Item": self._claim_item(claim_tenant_id, block.namespace, block.block_id),
                "ConditionExpression": "attribute_not_exists(SK) OR block_id = :block_id",
                "ExpressionAttributeValues": {":block_id": block.block_id},
            }
        }
        transaction = [claim, *items]
        if applies_to:
            config = BlockConfig(applies_to=list(applies_to), revision=1)
            transaction.append(
                {
                    "Put": {
                        "TableName": self.table.table_name,
                        "Item": self._block_config_item(block_tenant_id, block.block_id, config),
                        "ConditionExpression": "attribute_not_exists(SK)",
                    }
                }
            )
        client = self.table.meta.client
        try:
            client.transact_write_items(TransactItems=transaction)
        except client.exceptions.TransactionCanceledException as exc:
            reasons = getattr(exc, "response", {}).get("CancellationReasons") or []
            claim_failed = (
                bool(reasons) and str(reasons[0].get("Code", "")) == "ConditionalCheckFailed"
            )
            if claim_failed:
                raise BlockNamespaceCollisionError(
                    f"Namespace {block.namespace!r} is already claimed by another block in this "
                    "tenant. A namespace is the _block stamp, the grant vocabulary and the "
                    "storage key, so it cannot be shared (SCHEMA-043)."
                ) from exc
            raise
        return block

    def _create_block_items(
        self, tenant_id: str, block: Block
    ) -> tuple[Block, list[dict[str, Any]]]:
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
        return block, [
            {
                "Put": {
                    "TableName": self.table.table_name,
                    "Item": self._block_item(tenant_id, block),
                    "ConditionExpression": "attribute_not_exists(SK)",
                }
            },
            name_history.transact_put(self.table.table_name, history, lambda item: item),
        ]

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

        One status per major: the status of the major's newest published row, which is its
        live row. Drafts are not versions and are left out. Two paged GSI1 reads (tenant,
        then system) instead of one base-table query per block, so a list route can derive
        every block's live major without N+1 reads. The majors of a block come from ONE
        partition, the tenant's when it holds any and the system's otherwise, matching
        :meth:`_query_prefix_with_system_fallback`. GSI1 is eventually consistent, which is
        acceptable for a listing; the single-block route reads the base table.
        """

        def _by_block(rows: list[dict[str, Any]]) -> dict[str, list[tuple[int, str]]]:
            newest: dict[tuple[str, int], tuple[tuple[int, int], str]] = {}
            for row in rows:
                block_id = row.get("block_id")
                major = row.get("major")
                status = str(row.get("status"))
                if not block_id or major is None or status == "draft":
                    continue
                rank = (int(row.get("minor", 0)), int(row.get("patch", 0)))
                key = (str(block_id), int(major))
                if key not in newest or rank > newest[key][0]:
                    newest[key] = (rank, status)
            grouped: dict[str, list[tuple[int, str]]] = {}
            for (block_id, major), (_rank, status) in sorted(newest.items()):
                grouped.setdefault(block_id, []).append((major, status))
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

    @staticmethod
    def _version_keys(version: BlockVersion) -> dict[str, str]:
        """The base-table sort key and both index keys of a version row or a block's draft."""
        if version.status is VersionStatus.DRAFT:
            return {
                "SK": SK_BLOCK_DRAFT.format(block_id=version.block_id),
                "GSI1SK": GSI1SK_STATUS_NAME.format(
                    status=version.status,
                    name=GSI1_NAME_BLOCK_DRAFT.format(block_id=version.block_id),
                ),
                "GSI2SK": GSI2SK_DRAFT,
            }
        padded = padded_version(version.major, version.minor, version.patch)
        return {
            "SK": SK_BLOCK_VERSION.format(block_id=version.block_id, padded_version=padded),
            "GSI1SK": GSI1SK_STATUS_NAME.format(
                status=version.status,
                name=GSI1_NAME_BLOCK_VERSION.format(
                    block_id=version.block_id, padded_version=padded
                ),
            ),
            "GSI2SK": GSI2SK_BLOCK_VERSION.format(padded_version=padded),
        }

    def _version_item(self, tenant_id: str, version: BlockVersion) -> dict[str, Any]:
        keys = self._version_keys(version)
        return self._item(
            tenant_id,
            keys["SK"],
            TYPE_BLOCK_VERSION,
            {
                **version.model_dump(mode="json"),
                "GSI1PK": GSI1PK_RECORDS.format(
                    tenant_id=tenant_id, record_type=TYPE_BLOCK_VERSION
                ),
                "GSI1SK": keys["GSI1SK"],
                "GSI2PK": GSI2PK_NAMESPACE.format(tenant_id=tenant_id, namespace=version.block_id),
                "GSI2SK": keys["GSI2SK"],
            },
        )

    def put_block_version(
        self,
        tenant_id: str,
        version: BlockVersion,
        *,
        expect_new: bool = False,
        expected_status: str | None = None,
        expected_hash: str | None = None,
        outbox: Sequence[OutboxEntry] = (),
    ) -> BlockVersion:
        """Write one version row, conditionally when asked.

        Each published version has its own row, keyed by the zero-padded
        ``major.minor.patch`` so lexical order equals version order. ``expect_new``
        conditions the put on the row not existing yet; ``expected_status`` (and
        ``expected_hash``) condition it on the stored row still being the one the caller
        read (lifecycle transitions). A failed condition raises
        :class:`BlockVersionWriteConflictError` instead of silently replacing the winner.

        Publishing goes through :meth:`publish_version`, which writes several rows at once.
        """
        item = self._version_item(tenant_id, version)
        kwargs: dict[str, Any] = {"Item": item}
        if expect_new and expected_status is not None:
            raise ValueError("expect_new and expected_status are mutually exclusive")
        if expect_new:
            kwargs["ConditionExpression"] = "attribute_not_exists(SK)"
        elif expected_status is not None:
            condition = "#status = :expected"
            values: dict[str, Any] = {":expected": expected_status}
            if expected_hash is not None:
                condition += " AND content_hash = :hash"
                values[":hash"] = expected_hash
            kwargs["ConditionExpression"] = condition
            kwargs["ExpressionAttributeNames"] = {"#status": "status"}
            kwargs["ExpressionAttributeValues"] = values
        label = f"{version.block_id}@{version.major}.{version.minor}.{version.patch}"
        try:
            self._write("Put", kwargs, outbox)
        except self._conflict_exc as exc:
            if expect_new:
                raise BlockVersionWriteConflictError(
                    f"{label} was created concurrently (SCHEMA-063)."
                ) from exc
            raise BlockVersionWriteConflictError(
                f"{label} is no longer {expected_status}; another request changed it first "
                "(SCHEMA-063)."
            ) from exc
        return version

    def publish_version(
        self,
        tenant_id: str,
        block: Block,
        published: BlockVersion,
        *,
        supersedes: BlockVersion | None,
        publish_seq: int,
        outbox: Sequence[OutboxEntry] = (),
        pruned_presentation: Presentation | None = None,
    ) -> BlockVersion:
        """Publish ``published`` in ONE transaction.

        1. Put the new immutable row (it must not exist).
        2. Mark the previous live row of the same major ``superseded``, conditional on its
           hash and status, so two publishes of one major cannot both win.
        3. Delete the block's draft.
        4. Move the block's counters: ``publish_seq`` to ``publish_seq`` (conditional on the
           value the caller read, which serializes publishes of one block) and
           ``latest_major`` forward when this is a new major.
        5. Write the outbox entry.

        ``pruned_presentation`` (set only when the new version dropped a field the block's
        display list named) is written to the block in the same Update, conditioned on the
        block's revision still being the one ``block`` carries, so it cannot overwrite a
        presentation PATCH that landed after the caller read the block.

        A lost condition anywhere cancels the whole transaction and raises
        :class:`BlockVersionWriteConflictError` (SCHEMA-063).
        """
        client = self.table.meta.client
        table_name = self.table.table_name
        pk = _tenant_pk(tenant_id)
        items: list[dict[str, Any]] = [
            {
                "Put": {
                    "TableName": table_name,
                    "Item": self._version_item(tenant_id, published),
                    "ConditionExpression": "attribute_not_exists(SK)",
                }
            }
        ]
        if supersedes is not None:
            old_keys = self._version_keys(
                supersedes.model_copy(update={"status": VersionStatus.SUPERSEDED})
            )
            old_sk = self._version_keys(supersedes)["SK"]
            items.append(
                {
                    "Update": {
                        "TableName": table_name,
                        "Key": {"PK": pk, "SK": old_sk},
                        "UpdateExpression": "SET #status = :superseded, GSI1SK = :gsi1sk",
                        "ConditionExpression": "#status = :expected AND content_hash = :hash",
                        "ExpressionAttributeNames": {"#status": "status"},
                        "ExpressionAttributeValues": {
                            ":superseded": str(VersionStatus.SUPERSEDED),
                            ":expected": str(supersedes.status),
                            ":hash": supersedes.content_hash,
                            ":gsi1sk": old_keys["GSI1SK"],
                        },
                    }
                }
            )
        items.append(
            {
                "Delete": {
                    "TableName": table_name,
                    "Key": {"PK": pk, "SK": SK_BLOCK_DRAFT.format(block_id=block.block_id)},
                    "ConditionExpression": "attribute_exists(SK)",
                }
            }
        )
        values = {
            ":seq": publish_seq,
            ":prev": publish_seq - 1,
            ":zero": 0,
            ":one": 1,
        }
        names = {"#rev": REVISION_ATTR}
        update = "SET publish_seq = :seq, #rev = if_not_exists(#rev, :zero) + :one"
        condition = "attribute_exists(SK) AND (publish_seq = :prev"
        if publish_seq - 1 == 0:
            condition += " OR attribute_not_exists(publish_seq)"
        condition += ")"
        if published.major > block.latest_major:
            update += ", latest_major = :major"
            condition += " AND (attribute_not_exists(latest_major) OR latest_major < :major)"
            values[":major"] = published.major
        if pruned_presentation is not None:
            update += ", presentation = :presentation, updated_at = :updated_at"
            values[":presentation"] = floats_to_decimal(pruned_presentation.model_dump(mode="json"))
            values[":updated_at"] = published.published_at
            if block.revision:
                condition += " AND #rev = :read_rev"
                values[":read_rev"] = block.revision
            else:
                condition += " AND (attribute_not_exists(#rev) OR #rev = :zero)"
        items.append(
            {
                "Update": {
                    "TableName": table_name,
                    "Key": {"PK": pk, "SK": SK_BLOCK.format(block_id=block.block_id)},
                    "UpdateExpression": update,
                    "ConditionExpression": condition,
                    "ExpressionAttributeNames": names,
                    "ExpressionAttributeValues": values,
                }
            }
        )
        items.extend(_outbox_puts(outbox))
        label = f"{published.block_id}@{published.major}.{published.minor}.{published.patch}"
        try:
            client.transact_write_items(TransactItems=items)
        except client.exceptions.TransactionCanceledException as exc:
            if _transaction_lost_a_race(exc):
                raise BlockVersionWriteConflictError(
                    f"Publishing {label} lost a race: the block or its live row of this major "
                    "changed after the draft was read. Re-read the block and publish again "
                    "(SCHEMA-063)."
                ) from exc
            raise
        return published

    # -- the draft -----------------------------------------------------------------

    def get_draft(self, tenant_id: str, block_id: str) -> BlockVersion | None:
        """The block's one draft, or ``None``. A strongly consistent read of one row."""
        result = self.table.get_item(
            Key={"PK": _tenant_pk(tenant_id), "SK": SK_BLOCK_DRAFT.format(block_id=block_id)},
            ConsistentRead=True,
        )
        item = result.get("Item")
        return BlockVersion.model_validate(strip_dynamo_keys(item)) if item else None

    def put_draft(
        self,
        tenant_id: str,
        draft: BlockVersion,
        *,
        expect_new: bool = False,
        expected_revision: int | None = None,
    ) -> BlockVersion:
        """Write the draft. A create conditions on no draft existing (SCHEMA-021); a replace on
        the stored revision still being the one the caller read (SCHEMA-060).

        Every write stores ``draft.revision + 1``, which is the draft's ETag.
        """
        if draft.status is not VersionStatus.DRAFT:
            raise ValueError("put_draft writes a draft; use put_block_version for a published row")
        stored = draft.model_copy(update={"revision": draft.revision + 1})
        item = self._version_item(tenant_id, stored)
        if expect_new:
            try:
                self.table.put_item(Item=item, ConditionExpression="attribute_not_exists(SK)")
            except self._conflict_exc as exc:
                raise SecondDraftError(
                    f"Block {draft.block_id!r} already has a draft. Edit or drop it before "
                    "starting another (SCHEMA-021)."
                ) from exc
            return stored
        if expected_revision is None:
            raise ValueError("a draft replace needs expected_revision")
        condition, names, values = revision_condition(expected_revision)
        try:
            self.table.put_item(
                Item=item,
                ConditionExpression=condition,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except self._conflict_exc as exc:
            raise _stale(f"The draft of {draft.block_id!r}") from exc
        return stored

    def delete_draft(self, tenant_id: str, block_id: str) -> bool:
        """Drop the block's draft. ``True`` when one existed."""
        try:
            self.table.delete_item(
                Key={"PK": _tenant_pk(tenant_id), "SK": SK_BLOCK_DRAFT.format(block_id=block_id)},
                ConditionExpression="attribute_exists(SK)",
            )
        except self._conflict_exc:
            return False
        return True

    def advance_seeded_major(
        self, tenant_id: str, block_id: str, major: int, *, updated_at: str
    ) -> bool:
        """Record that the catalog seeded ``major``: raise ``latest_major`` and ``publish_seq``.

        One update that can only raise: ``latest_major`` is set when it is below ``major`` and
        ``publish_seq`` is incremented in the same write (an atomic ``ADD``, never a ``SET`` from
        a value read earlier). Unlike a whole-item put from a stale read, a tenant publish that
        landed in between keeps its counters. Returns ``False`` when ``latest_major`` was already
        at or past ``major``, in which case nothing changed.
        """
        try:
            self.table.update_item(
                Key={"PK": _tenant_pk(tenant_id), "SK": SK_BLOCK.format(block_id=block_id)},
                UpdateExpression=(
                    "SET latest_major = :m, updated_at = :now, "
                    "#rev = if_not_exists(#rev, :zero) + :one "
                    "ADD publish_seq :one"
                ),
                ConditionExpression=(
                    "attribute_exists(SK) AND "
                    "(attribute_not_exists(latest_major) OR latest_major < :m)"
                ),
                ExpressionAttributeNames={"#rev": REVISION_ATTR},
                ExpressionAttributeValues={":m": major, ":now": updated_at, ":zero": 0, ":one": 1},
            )
        except self._conflict_exc:
            return False
        return True

    def advance_latest_major(self, tenant_id: str, block_id: str, major: int) -> None:
        """Move ``latest_major`` forward to ``major`` — never backward.

        A targeted conditional update rather than a whole-record put, so two
        publishes of different majors cannot regress the counter: the one whose
        major is lower simply finds the condition false and leaves the higher
        value in place. Publishing moves the counter inside its own transaction; this is
        for a writer that stores a row outside a publish (the catalog seeder).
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

    def get_block_version(
        self,
        tenant_id: str,
        block_id: str,
        major: int,
        minor: int | None = None,
        patch: int | None = None,
    ) -> BlockVersion | None:
        """One published row.

        With only ``major``: the major's newest row, which is its live row (an older row of
        the same major is ``superseded``). With all three: that exact row, one ``GetItem``.
        """
        if minor is not None and patch is not None:
            item = self._get_with_system_fallback(
                tenant_id,
                SK_BLOCK_VERSION.format(
                    block_id=block_id, padded_version=padded_version(major, minor, patch)
                ),
            )
            return BlockVersion.model_validate(strip_dynamo_keys(item)) if item else None
        rows = self._query_prefix_with_system_fallback(
            tenant_id,
            SK_BLOCK_MAJOR_PREFIX.format(block_id=block_id, padded_major=padded_major(major)),
        )
        if not rows:
            return None
        newest = max(
            (BlockVersion.model_validate(strip_dynamo_keys(row)) for row in rows),
            key=lambda version: (version.minor, version.patch),
        )
        return newest

    def list_block_versions(self, tenant_id: str, block_id: str) -> list[BlockVersion]:
        """Every published row of one block, ascending by version, from the partition that owns it.

        The draft is not a version and is not returned; read it with :meth:`get_draft`.

        A base-table query on the block's own prefix, not a GSI: the rows sort beneath
        their block by construction, so the answer needs no index and is strongly
        consistent — which matters when the caller is about to publish the next version.

        **The system fallback is what makes a seeded block resolvable.** Without it this read
        addressed the caller's partition only, so ``GET /schemas/blocks/{id}/versions``
        answered ``0`` for every catalog block while their ACTIVE rows sat in the system
        partition.
        """
        return sorted(
            (
                BlockVersion.model_validate(strip_dynamo_keys(row))
                for row in self._query_prefix_with_system_fallback(
                    tenant_id, SK_BLOCK_VERSION_PREFIX.format(block_id=block_id)
                )
            ),
            key=lambda version: (version.major, version.minor, version.patch),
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

    def _block_config_item(
        self, tenant_id: str, block_id: str, config: BlockConfig
    ) -> dict[str, Any]:
        return self._item(
            tenant_id,
            SK_BLOCK_CONFIG.format(block_id=block_id),
            TYPE_BLOCK_CONFIG,
            {
                "block_id": block_id,
                **config.model_dump(mode="json"),
                "GSI1PK": GSI1PK_RECORDS.format(tenant_id=tenant_id, record_type=TYPE_BLOCK_CONFIG),
                "GSI1SK": GSI1SK_STATUS_NAME.format(status="config", name=block_id),
            },
        )

    def put_block_config_and_bump_publish_seq(
        self,
        tenant_id: str,
        block: Block,
        config: BlockConfig,
        *,
        expected_revision: int,
        outbox: Sequence[OutboxEntry] = (),
    ) -> tuple[BlockConfig, int]:
        """Write a block's settings and raise its ``publish_seq`` by one, in ONE transaction.

        For a settings change that affects an index (``indexing``, ``loose_blob_index``,
        ``applies_to``). The config put is conditioned on the revision the caller read
        (``If-Match``); the block row's ``publish_seq`` is conditioned on the value ``block``
        was read with, so a concurrent publish or settings change cancels the whole write
        (``SCHEMA-060``). The outbox rows (``BlockSettingsUpdated``) join the transaction.

        Returns ``(stored config, the new publish_seq)``.
        """
        publish_seq = block.publish_seq + 1
        stored = config.model_copy(update={"revision": expected_revision + 1})
        if expected_revision == 0:
            cond = "attribute_not_exists(SK) OR attribute_not_exists(#rev) OR #rev = :zero"
            cond_names: dict[str, str] = {"#rev": REVISION_ATTR}
            cond_values: dict[str, Any] = {":zero": 0}
        else:
            cond, cond_names, cond_values = revision_condition(expected_revision)
        pk = _tenant_pk(tenant_id)
        seq_condition = "attribute_exists(SK) AND (publish_seq = :prev"
        if block.publish_seq == 0:
            seq_condition += " OR attribute_not_exists(publish_seq)"
        seq_condition += ")"
        items: list[dict[str, Any]] = [
            {
                "Put": {
                    "TableName": self.table.table_name,
                    "Item": self._block_config_item(tenant_id, block.block_id, stored),
                    "ConditionExpression": cond,
                    "ExpressionAttributeNames": cond_names,
                    "ExpressionAttributeValues": cond_values,
                }
            },
            {
                "Update": {
                    "TableName": self.table.table_name,
                    "Key": {"PK": pk, "SK": SK_BLOCK.format(block_id=block.block_id)},
                    "UpdateExpression": (
                        "SET publish_seq = :seq, #rev = if_not_exists(#rev, :zero) + :one"
                    ),
                    "ConditionExpression": seq_condition,
                    "ExpressionAttributeNames": {"#rev": REVISION_ATTR},
                    "ExpressionAttributeValues": {
                        ":seq": publish_seq,
                        ":prev": block.publish_seq,
                        ":zero": 0,
                        ":one": 1,
                    },
                }
            },
            *_outbox_puts(outbox),
        ]
        client = self.table.meta.client
        try:
            client.transact_write_items(TransactItems=items)
        except client.exceptions.TransactionCanceledException as exc:
            if _transaction_lost_a_race(exc):
                raise _stale(f"The settings of block {block.block_id!r}") from exc
            raise
        return stored, publish_seq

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
        item = self._block_config_item(tenant_id, block_id, config)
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

    def delete_block(self, tenant_id: str, block: Block) -> None:
        """Remove a never-published block: its row, its draft, its config and its namespace claim.

        One transaction, conditioned on the block row still having no publish. The route reads
        "never published" before it calls this, and a publish moves ``publish_seq`` on the block
        row inside its own transaction, so a publish that lands between that read and this
        write fails the condition and nothing is removed (``SCHEMA-075``). Without the condition
        the published row would outlive its block and its namespace claim.

        The claim goes with the block so the namespace is free again; the display-name timeline
        is left to the name history relay, which records the deletion from the table stream.
        """
        pk = _tenant_pk(tenant_id)
        client = self.table.meta.client

        def _delete(sort_key: str) -> dict[str, Any]:
            return {"Delete": {"TableName": self._table_name, "Key": {"PK": pk, "SK": sort_key}}}

        guarded = _delete(SK_BLOCK.format(block_id=block.block_id))
        guarded["Delete"].update(
            {
                "ConditionExpression": (
                    "attribute_exists(SK) AND "
                    "(attribute_not_exists(publish_seq) OR publish_seq = :zero)"
                ),
                "ExpressionAttributeValues": {":zero": 0},
            }
        )
        items = [
            guarded,
            # A never-published block has at most one version row: its draft.
            _delete(SK_BLOCK_DRAFT.format(block_id=block.block_id)),
            _delete(SK_BLOCK_CONFIG.format(block_id=block.block_id)),
            _delete(SK_NAMESPACE_CLAIM.format(namespace=block.namespace)),
        ]
        try:
            client.transact_write_items(TransactItems=items)
        except client.exceptions.TransactionCanceledException as exc:
            if _transaction_lost_a_race(exc):
                raise NotDeletableError(
                    f"Block {block.block_id!r} was published or removed while it was being "
                    "deleted, so nothing was deleted. Re-read it; a published block is "
                    "deprecated and archived instead (SCHEMA-075)."
                ) from exc
            raise

    def published_versions_using_field(self, tenant_id: str, field_id: str) -> list[str]:
        """``blockId@MAJOR.MINOR.PATCH`` of every published row in ``tenant_id`` that uses a field.

        Read from the version rows themselves, one paged GSI1 listing, because a publish does
        not stamp the field record. Drafts are left out: a draft is not a version. Only the
        named partition is read, so a system field is checked against the system catalog.
        """
        used: list[str] = []
        for row in self._query_listing(tenant_id, TYPE_BLOCK_VERSION, cap=MAX_TENANT_CATALOG_SIZE):
            if str(row.get("status")) == str(VersionStatus.DRAFT):
                continue
            refs = row.get("fields") or []
            if any(isinstance(r, dict) and r.get("field_id") == field_id for r in refs):
                used.append(
                    f"{row.get('block_id')}@{row.get('major')}."
                    f"{row.get('minor', 0)}.{row.get('patch', 0)}"
                )
        return sorted(used)

    def delete_field(self, tenant_id: str, field_id: str) -> None:
        """Remove a field. The caller has established that no published version references it."""
        self.table.delete_item(
            Key={"PK": _tenant_pk(tenant_id), "SK": SK_FIELD.format(field_id=field_id)}
        )

    def list_block_configs(self, tenant_id: str) -> dict[str, BlockConfig]:
        """Every stored block config visible to ``tenant_id``, keyed by block id.

        The tenant's own rows shadow the system catalog's, as for blocks. A block with no
        row is absent from the map; callers read that as the default config.
        """
        items = self._list_with_system(tenant_id, TYPE_BLOCK_CONFIG, id_key="block_id")
        return {
            str(item["block_id"]): BlockConfig.model_validate(strip_dynamo_keys(item))
            for item in items
        }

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
