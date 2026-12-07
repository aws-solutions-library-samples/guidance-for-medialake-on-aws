"""DynamoDB repository for the entity-views table.

The entity-views table (``ENTITY_VIEWS_TABLE_NAME``) holds View Definitions
under provenance partitions with five row kinds per entity type:

    PK = TENANT#{partition_tenant_id}     (SYSTEM = shipped seeds; TENANT#{t})
    SK = VIEW#{entityTypeId}#DRAFT | VERSION#{n} | ACTIVE | FLAGS | WIZARD

Draft CRUD writes only the DRAFT kind; ``get_active`` / the ``VIEW#`` list
already read the shapes the lifecycle publishes. Optimistic concurrency on the
draft is a **conditional write** — never read-then-write:

* create (``expected_revision=None``) — ``attribute_not_exists`` guard; a
  loser re-reads the winner and raises ``DraftAlreadyExistsError``
  (ENTITYVIEW-004) naming the draft's author + last update.
* save (``expected_revision=n``) — ``revision = :expected`` guard; a stale
  save re-reads and raises ``DraftRevisionConflictError`` (ENTITYVIEW-003)
  carrying the current revision, or ``ViewNotFoundError`` (ENTITYVIEW-006)
  when the draft vanished underneath the caller.

Tenant partition keys come from the shared bare-PK builder
(``shared_utilities.runtime_registry.build_tenant_pk``) — never
hand-concatenated.
"""

from __future__ import annotations

import os
from decimal import Decimal
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from boto3.dynamodb.conditions import Attr, Key
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError
from domain.errors import (
    DraftAlreadyExistsError,
    DraftRevisionConflictError,
    PublishVersionConflictError,
    ViewNotFoundError,
    WizardProgressConflictError,
)
from domain.view_definitions import (
    ROW_KIND_ACTIVE,
    ROW_KIND_DRAFT,
    ROW_KIND_FLAGS,
    ROW_KIND_VERSION,
    ROW_KIND_WIZARD,
    VIEW_SK_PREFIX,
    active_sk,
    draft_sk,
    flags_sk,
    next_version_number,
    rebuild_sk,
    version_prefix,
    version_sk,
    wizard_sk,
)

from shared_utilities import build_tenant_pk, decode_cursor, encode_cursor
from shared_utilities.dynamo_utils import floats_to_decimal, strip_dynamo_keys

logger = Logger(child=True)

#: The partition-key prefix, derived from the shared builder rather than restated, so the
#: sweep's discovery scan cannot start stripping a prefix the writers stopped using.
_TENANT_PK_PREFIX = build_tenant_pk("")

_dynamodb_resource: Any = None
_ll_client: Any = None
_serializer = TypeSerializer()


def _decimals_to_native(value: Any) -> Any:
    """The read-side inverse of ``floats_to_decimal``: Decimal → int/float.

    DynamoDB has no float type, so every number in a stored definition comes
    back as ``Decimal``. The definition rides Pydantic ``Any``-typed fields
    verbatim, and Pydantic v2's JSON serialization renders a nested ``Decimal``
    as a **string** — so a GET would leak ``"25"`` where the author wrote
    ``25``, and a GET→PUT of an unchanged definition would then fail the
    jsonschema integer checks (400). Numbers therefore come back as numbers,
    with the same normalization ``shared_utilities.api_helpers._json_default``
    applies: an integral value is an ``int`` (``1.0`` → ``1``), a fractional
    one a ``float``. Kept local (templates-domain precedent —
    ``templates/infra/repositories._decimals_to_native``): the conversion is
    only sound for values that originated as JSON, which is true for every row
    this repository reads.
    """
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _decimals_to_native(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_decimals_to_native(v) for v in value]
    return value


def _table() -> Any:
    """Return a cached DynamoDB Table resource for the entity-views table."""
    global _dynamodb_resource  # noqa: PLW0603
    if _dynamodb_resource is None:
        _dynamodb_resource = boto3.resource("dynamodb")
    return _dynamodb_resource.Table(os.environ["ENTITY_VIEWS_TABLE_NAME"])


def _client() -> Any:
    """A cached standalone low-level client for ``TransactWriteItems``.

    Standalone (not ``table.meta.client``) per the prompts/assets precedent: a
    resource-derived client injects document transforms that double-process
    pre-marshalled ``TransactItems``.
    """
    global _ll_client  # noqa: PLW0603
    if _ll_client is None:
        _ll_client = boto3.client("dynamodb")
    return _ll_client


def _marshal(item: dict[str, Any]) -> dict[str, Any]:
    """Serialize an item dict to DynamoDB AttributeValue form for transactions.

    ``floats_to_decimal`` first — definition bodies carry JSON floats and the
    serializer rejects bare ``float``.
    """
    return {k: _serializer.serialize(v) for k, v in floats_to_decimal(item).items()}


class _VersionCollision(Exception):
    """Internal signal: the VERSION#{n} conditional put failed, draft intact.

    Never leaves this module — ``publish_transaction`` converts it into one
    recompute-and-retry, then ``PublishVersionConflictError`` (ENTITYVIEW-008).
    """


class ViewsRepository:
    """Reads and writes View Definition rows in the entity-views table."""

    def get_draft(self, partition_tenant_id: str, entity_type_id: str) -> dict[str, Any] | None:
        """Point-read the DRAFT row for an entity type, or ``None``.

        Strongly consistent: the occ conflict path re-reads through here and
        must see the write that just beat the caller.
        """
        response = _table().get_item(
            Key={"PK": build_tenant_pk(partition_tenant_id), "SK": draft_sk(entity_type_id)},
            ConsistentRead=True,
        )
        item = response.get("Item")
        return _decimals_to_native(strip_dynamo_keys(item)) if item else None

    def put_draft(
        self,
        partition_tenant_id: str,
        entity_type_id: str,
        row: dict[str, Any],
        *,
        expected_revision: int | None,
    ) -> None:
        """Conditionally write the DRAFT row (create or occ save).

        ``row`` is the domain-built attribute dict (``build_draft_row``); the
        tenant PK is stamped here. ``expected_revision=None`` is a create;
        an integer is an occ save against that revision.

        Raises:
            DraftAlreadyExistsError: create hit an existing draft (ENTITYVIEW-004).
            DraftRevisionConflictError: save hit a different revision (ENTITYVIEW-003).
            ViewNotFoundError: save hit no draft at all (ENTITYVIEW-006).
        """
        item = floats_to_decimal(
            {**row, "PK": build_tenant_pk(partition_tenant_id), "tenant_id": partition_tenant_id}
        )
        try:
            if expected_revision is None:
                _table().put_item(
                    Item=item,
                    ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
                )
            else:
                _table().put_item(
                    Item=item,
                    ConditionExpression=Attr("revision").eq(expected_revision),
                )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            existing = self.get_draft(partition_tenant_id, entity_type_id)
            if expected_revision is None:
                raise DraftAlreadyExistsError(
                    f"A draft already exists for entity type '{entity_type_id}'",
                    draft_author=(existing or {}).get("updated_by"),
                    draft_updated_at=(existing or {}).get("updated_at"),
                ) from exc
            if existing is None:
                raise ViewNotFoundError(
                    f"No draft exists for entity type '{entity_type_id}'"
                ) from exc
            raise DraftRevisionConflictError(
                current_revision=int(existing.get("revision", 0)),
                updated_by=existing.get("updated_by"),
            ) from exc

    def replace_draft(self, partition_tenant_id: str, row: dict[str, Any]) -> None:
        """Write the DRAFT row UNCONDITIONALLY, replacing whatever is there.

        The one write with no condition on this plane, and it exists for exactly one caller:
        the wizard's discard-and-recreate, where the author has been shown the
        existing draft — its author and its last edit — and chose to replace it.

        Why not delete-then-create, which is what the client did first: those are two writes
        with a window between them where the author has NEITHER draft, and the create can
        legitimately be refused by the publish gate. One unconditional put has no such window,
        and the caller validates before reaching it, so a refusal costs the author nothing.

        Deliberately NOT reachable from ``put_draft``: that method's three conditional
        outcomes (already-exists / stale / vanished) are the draft plane's whole concurrency
        story, and adding an "ignore all that" mode to it would make the guarantee a
        parameter.

        Takes no ``entity_type_id``: the SK is already on the domain-built row, and a second
        copy of it here would be a second thing to keep in step.
        """
        _table().put_item(
            Item=floats_to_decimal(
                {
                    **row,
                    "PK": build_tenant_pk(partition_tenant_id),
                    "tenant_id": partition_tenant_id,
                }
            )
        )

    def delete_draft(self, partition_tenant_id: str, entity_type_id: str) -> bool:
        """Delete the DRAFT row. Returns ``False`` when no draft existed."""
        response = _table().delete_item(
            Key={"PK": build_tenant_pk(partition_tenant_id), "SK": draft_sk(entity_type_id)},
            ReturnValues="ALL_OLD",
        )
        return "Attributes" in response and bool(response["Attributes"])

    # -- the WIZARD answers row ---------------------------------
    #
    # Same occ shape as the draft plane and deliberately NOT the same methods: the
    # wizard row holds `answers`, carries no `definition`, and its conflict is a
    # different error (ENTITYVIEW-029) because its remedy is different. A shared
    # `put_row(kind)` helper was the alternative and was rejected — it would have
    # made the draft plane's three distinct conflict outcomes (already-exists /
    # stale / vanished) configuration rather than code, on the one write path where
    # telling them apart is the whole point.

    def get_wizard(self, partition_tenant_id: str, entity_type_id: str) -> dict[str, Any] | None:
        """Point-read the saved wizard-answers row, or ``None``.

        Strongly consistent for the same reason ``get_draft`` is: the conflict path
        below re-reads through here to report the revision the caller must adopt.
        """
        response = _table().get_item(
            Key={"PK": build_tenant_pk(partition_tenant_id), "SK": wizard_sk(entity_type_id)},
            ConsistentRead=True,
        )
        item = response.get("Item")
        return _decimals_to_native(strip_dynamo_keys(item)) if item else None

    def put_wizard(
        self,
        partition_tenant_id: str,
        entity_type_id: str,
        row: dict[str, Any],
        *,
        expected_revision: int | None,
    ) -> None:
        """Conditionally write the WIZARD row (create or occ save).

        ``expected_revision=None`` is a create guarded on absence; an integer is an
        occ save. Both conflicts raise ``WizardProgressConflictError`` carrying the
        current revision, because both have the same remedy — adopt it and retry.

        Raises:
            WizardProgressConflictError: the row moved under this write (ENTITYVIEW-029).
        """
        item = floats_to_decimal(
            {**row, "PK": build_tenant_pk(partition_tenant_id), "tenant_id": partition_tenant_id}
        )
        try:
            if expected_revision is None:
                _table().put_item(
                    Item=item,
                    ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
                )
            else:
                _table().put_item(
                    Item=item,
                    ConditionExpression=Attr("revision").eq(expected_revision),
                )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            existing = self.get_wizard(partition_tenant_id, entity_type_id)
            if existing is None:
                # The row was DISCARDED between the caller's read and this write. There is
                # no revision to adopt, and reporting one (or reporting `None` under a
                # message that says "adopt it") would send the client into a retry loop
                # against a row that no longer exists. The remedy is a create.
                raise WizardProgressConflictError(
                    "Your saved wizard progress was discarded elsewhere; save again to "
                    "start a new record",
                ) from exc
            raise WizardProgressConflictError(
                current_revision=int(existing.get("revision", 0)) or None,
                updated_by=existing.get("updated_by"),
            ) from exc

    def delete_wizard(self, partition_tenant_id: str, entity_type_id: str) -> bool:
        """Delete the WIZARD row. Returns ``False`` when none existed.

        Unconditional, like ``delete_draft``: discarding saved answers has one
        outcome and re-discarding is not an error worth a conflict.
        """
        response = _table().delete_item(
            Key={"PK": build_tenant_pk(partition_tenant_id), "SK": wizard_sk(entity_type_id)},
            ReturnValues="ALL_OLD",
        )
        return "Attributes" in response and bool(response["Attributes"])

    def get_rebuild(self, partition_tenant_id: str, entity_type_id: str) -> dict[str, Any] | None:
        """Point-read the REBUILD candidate row, or ``None``.

        Strongly consistent, like the draft and wizard reads: the accept path reads through
        here immediately before promoting, and a stale read there would promote a candidate the
        author had just discarded.
        """
        response = _table().get_item(
            Key={"PK": build_tenant_pk(partition_tenant_id), "SK": rebuild_sk(entity_type_id)},
            ConsistentRead=True,
        )
        item = response.get("Item")
        return _decimals_to_native(strip_dynamo_keys(item)) if item else None

    def put_rebuild(self, partition_tenant_id: str, row: dict[str, Any]) -> None:
        """Write the REBUILD candidate row UNCONDITIONALLY, replacing any previous one.

        Takes the ROW rather than an entity-type id, like ``replace_draft``: the row already
        carries its own ``SK`` from ``build_rebuild_row``, and a second source for the key is a
        second chance for the key and the body to disagree about which type they describe.

        Deliberately not occ-protected, and deliberately not guarded on absence. A rebuild is
        a fresh answer about the CURRENT schema, so the newest one is always the one the author
        wants — an older candidate is stale by construction, and a 409 telling them "a rebuild
        already exists" would make them delete something they have no reason to keep.

        The write that DOES need a guard is the accept, which promotes this row into the draft
        and is conditioned on the draft's own revision.
        """
        _table().put_item(
            Item=floats_to_decimal(
                {
                    **row,
                    "PK": build_tenant_pk(partition_tenant_id),
                    "tenant_id": partition_tenant_id,
                }
            )
        )

    def delete_rebuild(self, partition_tenant_id: str, entity_type_id: str) -> bool:
        """Delete the REBUILD row. Returns ``False`` when none existed.

        Unconditional. Discarding a candidate has one outcome, and re-discarding is not an
        error worth a conflict — the same reasoning as ``delete_wizard``.
        """
        response = _table().delete_item(
            Key={"PK": build_tenant_pk(partition_tenant_id), "SK": rebuild_sk(entity_type_id)},
            ReturnValues="ALL_OLD",
        )
        return "Attributes" in response and bool(response["Attributes"])

    def get_active(self, partition_tenant_id: str, entity_type_id: str) -> dict[str, Any] | None:
        """Point-read the ACTIVE pointer row for an entity type, or ``None``."""
        response = _table().get_item(
            Key={"PK": build_tenant_pk(partition_tenant_id), "SK": active_sk(entity_type_id)},
        )
        item = response.get("Item")
        return _decimals_to_native(strip_dynamo_keys(item)) if item else None

    # ------------------------------------------------------------------
    # Lifecycle (publish / rollback / archive)
    # ------------------------------------------------------------------

    def get_version(
        self, partition_tenant_id: str, entity_type_id: str, version: int
    ) -> dict[str, Any] | None:
        """Point-read the immutable VERSION#{n} row, or ``None``."""
        response = _table().get_item(
            Key={
                "PK": build_tenant_pk(partition_tenant_id),
                "SK": version_sk(entity_type_id, version),
            },
        )
        item = response.get("Item")
        return _decimals_to_native(strip_dynamo_keys(item)) if item else None

    def list_versions(self, partition_tenant_id: str, entity_type_id: str) -> list[dict[str, Any]]:
        """All VERSION rows for one entity type (``SK begins_with …#VERSION#``).

        Walks every page internally — callers need the complete set (max
        version computation, history reads); version counts are unbounded in
        principle but small in practice (the design accepts unbounded retention).
        """
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(build_tenant_pk(partition_tenant_id))
            & Key("SK").begins_with(version_prefix(entity_type_id)),
        }
        while True:
            response = _table().query(**kwargs)
            items.extend(_decimals_to_native(item) for item in response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return items
            kwargs["ExclusiveStartKey"] = last_key

    def publish_transaction(
        self,
        partition_tenant_id: str,
        entity_type_id: str,
        *,
        version_row: dict[str, Any],
        active_row: dict[str, Any],
        expected_draft_revision: int,
    ) -> int:
        """Atomically publish: put VERSION#{n} + swap ACTIVE + consume the DRAFT.

        One ``TransactWriteItems`` (never a moment with two active
        views, never a dangling pointer):

        1. ``Put`` the VERSION row, ``attribute_not_exists`` guarded (versions
           are immutable — a collision means a concurrent publish or a seeded
           row);
        2. ``Put`` the ACTIVE row (unconditional overwrite — the swap);
        3. ``Delete`` the DRAFT, ``revision = :expected`` guarded — publish
           consumes exactly the draft it validated, so a save that lands
           mid-publish rejects the whole transaction.

        On a pure version collision (draft untouched), recomputes ``max+1``
        from a fresh read ONCE, patches both rows, and retries; a second
        collision is ``PublishVersionConflictError`` (ENTITYVIEW-008).

        Returns the version number actually published (the recompute may have
        advanced it past ``version_row['version']``).

        Raises:
            DraftRevisionConflictError: the draft changed mid-publish (ENTITYVIEW-003).
            ViewNotFoundError: the draft vanished mid-publish (ENTITYVIEW-006).
            PublishVersionConflictError: version race lost twice (ENTITYVIEW-008).
        """
        try:
            self._transact_publish(
                partition_tenant_id,
                entity_type_id,
                version_row=version_row,
                active_row=active_row,
                expected_draft_revision=expected_draft_revision,
            )
            return int(version_row["version"])
        except _VersionCollision:
            pass

        # Pure version collision — recompute from a fresh max+1 read ONCE.
        fresh = next_version_number(
            [int(row["version"]) for row in self.list_versions(partition_tenant_id, entity_type_id)]
        )
        version_row = {**version_row, "SK": version_sk(entity_type_id, fresh), "version": fresh}
        active_row = {**active_row, "version": fresh}
        try:
            self._transact_publish(
                partition_tenant_id,
                entity_type_id,
                version_row=version_row,
                active_row=active_row,
                expected_draft_revision=expected_draft_revision,
            )
            return fresh
        except _VersionCollision as exc:
            raise PublishVersionConflictError(
                f"Publish version conflict for entity type '{entity_type_id}'; retry the publish"
            ) from exc

    def _transact_publish(
        self,
        partition_tenant_id: str,
        entity_type_id: str,
        *,
        version_row: dict[str, Any],
        active_row: dict[str, Any],
        expected_draft_revision: int,
    ) -> None:
        """One publish transaction attempt; maps cancellation reasons.

        Raises the typed draft errors directly; a pure version collision is
        the internal ``_VersionCollision`` signal for the caller's single
        recompute-and-retry.
        """
        pk = build_tenant_pk(partition_tenant_id)
        table_name = os.environ["ENTITY_VIEWS_TABLE_NAME"]
        stamp = {"PK": pk, "tenant_id": partition_tenant_id}
        client = _client()
        try:
            client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": table_name,
                            "Item": _marshal({**version_row, **stamp}),
                            "ConditionExpression": (
                                "attribute_not_exists(PK) AND attribute_not_exists(SK)"
                            ),
                        }
                    },
                    {
                        "Put": {
                            "TableName": table_name,
                            "Item": _marshal({**active_row, **stamp}),
                        }
                    },
                    {
                        "Delete": {
                            "TableName": table_name,
                            "Key": _marshal({"PK": pk, "SK": draft_sk(entity_type_id)}),
                            "ConditionExpression": "revision = :expected",
                            "ExpressionAttributeValues": {
                                ":expected": _serializer.serialize(expected_draft_revision)
                            },
                        }
                    },
                ]
            )
        except client.exceptions.TransactionCanceledException as exc:
            reasons = exc.response.get("CancellationReasons", []) or []

            def _failed(idx: int) -> bool:
                return idx < len(reasons) and reasons[idx].get("Code") == "ConditionalCheckFailed"

            # Draft guard first — it names the caller-meaningful conflict (the
            # draft this publish validated is stale or gone; a concurrent
            # publish that won trips BOTH conditions and lands here).
            if _failed(2):
                existing = self.get_draft(partition_tenant_id, entity_type_id)
                if existing is None:
                    raise ViewNotFoundError(
                        f"No draft exists for entity type '{entity_type_id}'"
                    ) from exc
                raise DraftRevisionConflictError(
                    "Draft was modified during publish; re-read and publish again",
                    current_revision=int(existing.get("revision", 0)),
                    updated_by=existing.get("updated_by"),
                ) from exc
            if _failed(0):
                raise _VersionCollision() from exc
            # TransactionConflict = this attempt LOST in-flight contention with
            # a concurrent transaction on the same items (no condition actually
            # failed — DynamoDB cancels the loser outright). Route it into the
            # caller's single recompute-and-retry: a repeat becomes the typed
            # retryable ENTITYVIEW-008, and if the concurrent winner consumed
            # the draft the retry surfaces the draft-guard typed errors instead.
            if any(reason.get("Code") == "TransactionConflict" for reason in reasons):
                raise _VersionCollision() from exc
            raise

    def put_active(
        self, partition_tenant_id: str, entity_type_id: str, active_row: dict[str, Any]
    ) -> None:
        """Overwrite the ACTIVE pointer row (the rollback re-promote write).

        Unconditional by design: rollback swaps the pointer to a prior
        version's snapshot; the target-exists check happened against the
        immutable VERSION row this ``active_row`` was built from. The SK is
        stamped here from ``entity_type_id`` so the pointer written can never
        disagree with the type being rolled back.
        """
        _table().put_item(
            Item=floats_to_decimal(
                {
                    **active_row,
                    "PK": build_tenant_pk(partition_tenant_id),
                    "SK": active_sk(entity_type_id),
                    "tenant_id": partition_tenant_id,
                }
            )
        )

    def archive_active(self, partition_tenant_id: str, entity_type_id: str) -> dict[str, Any]:
        """Atomically remove the ACTIVE pointer; return the removed row.

        Conditional on existence so two racing archives cannot both report
        success — the loser gets the typed 404.

        Raises:
            ViewNotFoundError: no active view exists (ENTITYVIEW-006).
        """
        try:
            response = _table().delete_item(
                Key={
                    "PK": build_tenant_pk(partition_tenant_id),
                    "SK": active_sk(entity_type_id),
                },
                ConditionExpression="attribute_exists(PK) AND attribute_exists(SK)",
                ReturnValues="ALL_OLD",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            raise ViewNotFoundError(
                f"No active view exists for entity type '{entity_type_id}'"
            ) from exc
        return _decimals_to_native(strip_dynamo_keys(response.get("Attributes") or {}))

    # -----------------------------------------------------------------
    # The FLAGS carrier row
    # -----------------------------------------------------------------

    def get_flags(self, partition_tenant_id: str, entity_type_id: str) -> dict[str, Any] | None:
        """The drift-plane FLAGS row for one entity type, or ``None`` if never checked.

        ``None`` and a row carrying ``flags: []`` are different answers — "never
        checked" and "checked, clean" — and the management surface needs both, so a
        clean revalidation writes the row rather than deleting it.
        """
        response = _table().get_item(
            Key={
                "PK": build_tenant_pk(partition_tenant_id),
                "SK": flags_sk(entity_type_id),
            }
        )
        item = response.get("Item")
        return _decimals_to_native(strip_dynamo_keys(item)) if item else None

    def put_flags(self, partition_tenant_id: str, attributes: dict[str, Any]) -> None:
        """Write the FLAGS row, unless a NEWER check already wrote one.

        ## A put, not an update

        Every field on this row is one revalidation's conclusion, so a check that no
        longer finds a problem MUST clear the previous one. Merging would leave a resolved
        flag on the row forever. This is the opposite choice from the workflow projection,
        which merges — and for the opposite reason: there, each event knows different
        things and none of them supersedes the others.

        ## Conditional on ``checked_at``, because two writers race

        The event-driven worker and the scheduled sweep both write this row, and so do two
        concurrent events about the same partition. Ordering is not guaranteed, so an
        unconditional put lets an OLDER check land last and reinstate a state that has
        since been resolved — ``PipelineDeleted`` and ``PipelineCreated`` for the same id,
        delivered in either order, is the case with teeth. ``checked_version`` cannot
        adjudicate it: both checks read the same view at the same lifecycle version, so
        the value is identical.

        ``checked_at`` can, because it is the only thing that differs. The condition is
        write-if-newer, and losing it is a no-op rather than an error: the row already
        holds a more recent conclusion, which is what this write was trying to produce.

        The row is written on the first check because the condition also passes when no
        row exists at all.
        """
        item = {
            "PK": build_tenant_pk(partition_tenant_id),
            **floats_to_decimal(attributes),
        }
        checked_at = attributes.get("checked_at")
        if not checked_at:
            # No timestamp to compare, so there is nothing to adjudicate. Callers all pass
            # one; this keeps a caller that forgot from silently never writing.
            _table().put_item(Item=item)
            return
        try:
            _table().put_item(
                Item=item,
                ConditionExpression=(
                    Attr("checked_at").not_exists() | Attr("checked_at").lt(checked_at)
                ),
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            logger.info(
                "A newer drift check already wrote this row; keeping it",
                extra={
                    "partition": partition_tenant_id,
                    "entity_type_id": attributes.get("entity_type_id"),
                    "checked_at": checked_at,
                },
            )

    #: The attributes the management overview reads, named explicitly.
    #:
    #: A `ProjectionExpression` is an allowlist, and spelling it out is the point: what it
    #: leaves out is ``definition``, which is every stored body in the partition and an
    #: order of magnitude larger than everything else combined. The overview renders
    #: status, lineage and flags — it needs no body at all — so naming the fields turns a
    #: whole-partition read of documents into a whole-partition read of scalars.
    #:
    #: ``status``, ``version`` and ``flags`` are DynamoDB reserved words, hence the aliases.
    _OVERVIEW_ATTRIBUTES = (
        "SK",
        "row_kind",
        "entity_type_id",
        "scope",
        "status",
        "version",
        "revision",
        "schema_version",
        "created_at",
        "created_by",
        "updated_at",
        "updated_by",
        "published_at",
        "published_by",
        "generation_provenance",
        #: ``_rebuild_refusal`` reads it to tell "this view has a recipe" from
        #: "its provenance claims one and the answers are gone". Projecting the provenance
        #: without the answers made that second case the answer for EVERY wizard- and
        #: AI-generated view: the fold saw a rebuildable provenance and no answers, so the
        #: management surface told authors a view created minutes ago "was made before the
        #: platform started recording how" while the rebuild route accepted a rebuild for it.
        #: It is the wizard ANSWERS map, not a body — a handful of scalars — so it does not
        #: change what this projection is for. See ``_OVERVIEW_READS`` for the guard that
        #: keeps this list and the fold's readers from drifting apart again.
        "generation_answers",
        "source_template",
        "source_version",
        "flags",
        "needs_attention",
        "field_set_resolved",
        "checked_at",
        "checked_version",
        "trigger",
    )

    def list_overview_rows(self, partition_tenant_id: str) -> list[dict[str, Any]]:
        """Every DRAFT / ACTIVE / VERSION / FLAGS / WIZARD row in a partition, bodies excluded.

        The management surface's one read per partition. It returns VERSION rows as well
        as the live ones because two of the surface's facts are only knowable from them:
        a view that was published and then ARCHIVED has neither an active nor a draft row
        (``archive_active`` deletes the pointer), and its lineage lives on its last
        version. Without them an archived type would be indistinguishable from a type
        that never had a view, which is the distinction the overview is about.

        Unpaginated, for the same reason ``list_active_views`` is: the caller needs the
        whole partition to fold one row per entity type, and a partition holds a single
        digit of types. The loop still walks ``LastEvaluatedKey`` because a filtered Query
        can return an empty page with more to come, and because the VERSION rows make this
        the largest row count in the partition even after the projection.

        WIZARD rows join the read for the wizard, which is the surface they were held back
        for: the ``◔ Wizard in progress`` chip and its resume/discard actions are facts
        about a row's existence, so excluding the row made the chip unrenderable. Their
        ``answers`` attribute is NOT projected — ``_OVERVIEW_ATTRIBUTES`` is an allowlist
        and ``answers`` is not on it, so the list read stays a read of scalars while the
        answers themselves need the point read the resume path already does.
        """
        names = {f"#a{i}": attribute for i, attribute in enumerate(self._OVERVIEW_ATTRIBUTES)}
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(build_tenant_pk(partition_tenant_id))
            & Key("SK").begins_with(VIEW_SK_PREFIX),
            "FilterExpression": Attr("row_kind").is_in(
                [
                    ROW_KIND_DRAFT,
                    ROW_KIND_ACTIVE,
                    ROW_KIND_VERSION,
                    ROW_KIND_FLAGS,
                    ROW_KIND_WIZARD,
                ]
            ),
            "ProjectionExpression": ", ".join(names),
            "ExpressionAttributeNames": names,
        }
        while True:
            response = _table().query(**kwargs)
            items.extend(_decimals_to_native(item) for item in response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            kwargs["ExclusiveStartKey"] = last_key
        return items

    def list_active_view_partitions(self) -> set[str]:
        """Every partition holding at least one ACTIVE view — the sweep's discovery read.

        ## Why a Scan, and why that is acceptable here

        This is the only question in the domain that is not tenant-scoped, so no Query can
        express it: "which tenants have published a view" is a question ABOUT partitions.
        The alternatives were worse. Enumerating tenants from another domain adds a
        cross-domain dependency for a cron job; a hand-maintained partition list in the
        schedule's payload is what the first version of the sweep did, and it swept zero
        tenant views because the list said only ``SYSTEM``.

        The cost is bounded by what it projects and how it filters. ``ProjectionExpression``
        returns the key attributes only, so the read is over key data rather than stored
        definition bodies — the largest items in the table by an order of magnitude — and
        the ``row_kind`` filter is server-side. It runs on a schedule, not on a request
        path, and one ACTIVE row exists per entity type per tenant.

        Returns a set of partition ids with the ``TENANT#`` prefix stripped, so callers
        pass them straight back into the tenant-scoped reads.
        """
        partitions: set[str] = set()
        kwargs: dict[str, Any] = {
            "FilterExpression": Attr("row_kind").eq(ROW_KIND_ACTIVE),
            "ProjectionExpression": "PK",
        }
        while True:
            response = _table().scan(**kwargs)
            for item in response.get("Items", []):
                pk = item.get("PK")
                if isinstance(pk, str) and pk.startswith(_TENANT_PK_PREFIX):
                    partitions.add(pk[len(_TENANT_PK_PREFIX) :])
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            kwargs["ExclusiveStartKey"] = last_key
        return partitions

    def list_active_views(self, partition_tenant_id: str) -> list[dict[str, Any]]:
        """Every PUBLISHED view in a partition — the drift plane's fan-out set.

        ACTIVE only. The AC scopes revalidation to "published views", and that is the
        right scope for two reasons beyond the wording: a draft is re-validated on
        every save by the semantic gate (so a stale draft finding cannot survive), and
        a draft mid-composition legitimately fails the publish-only rules, so flagging
        one would report a defect that is just an author at work.

        Unpaginated, deliberately: the caller needs the whole set to decide what to
        re-check, and a partition holds one ACTIVE row per entity type — single digits
        in every real tenant. The loop still walks ``LastEvaluatedKey`` because a
        filtered Query can return an empty page with more to come.
        """
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(build_tenant_pk(partition_tenant_id))
            & Key("SK").begins_with(VIEW_SK_PREFIX),
            "FilterExpression": Attr("row_kind").eq(ROW_KIND_ACTIVE),
        }
        while True:
            response = _table().query(**kwargs)
            items.extend(_decimals_to_native(item) for item in response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            kwargs["ExclusiveStartKey"] = last_key
        return items

    def list_views_for_tenant(
        self,
        partition_tenant_id: str,
        *,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """List a partition's DRAFT/ACTIVE view rows, paginated.

        One tenant-partition Query (``SK begins_with VIEW#``) with a
        server-side ``FilterExpression`` restricting ``row_kind`` to
        DRAFT/ACTIVE — VERSION/FLAGS/WIZARD rows are internal shapes and no
        longer thin the page client-side. DynamoDB filters AFTER ``Limit``
        (accepted): a page may return fewer than ``limit`` items, but the
        ``LastEvaluatedKey`` passes through as before so cursor-walking pages
        reaches every listed row.

        Returns ``(items, next_cursor)`` — the cursor is the shared opaque
        base64 encoding of DynamoDB's ``LastEvaluatedKey`` (``None`` on the
        last page).
        """
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(build_tenant_pk(partition_tenant_id))
            & Key("SK").begins_with(VIEW_SK_PREFIX),
            "FilterExpression": Attr("row_kind").is_in([ROW_KIND_DRAFT, ROW_KIND_ACTIVE]),
            "Limit": limit,
        }
        if cursor:
            kwargs["ExclusiveStartKey"] = decode_cursor(cursor)

        response = _table().query(**kwargs)
        items = [_decimals_to_native(item) for item in response.get("Items", [])]
        next_cursor = encode_cursor(response.get("LastEvaluatedKey"))
        return items, next_cursor
