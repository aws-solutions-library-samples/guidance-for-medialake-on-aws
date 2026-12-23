"""DynamoDB repository for the four-axis Asset model.

Single table, ``PK = TENANT#{tenantId}#ASSET#{assetId}`` co-locates the whole
asset tree (core + representations + components + locations + versions + editions
+ relationships). One overloaded GSI1:

    GSI1PK = TENANT#{t}#LOC#{provider}#{uri}      GSI1SK = ASSET#{assetId}   (Location)
    GSI1PK = TENANT#{t}#HASH#{algo}:{value}       GSI1SK = COMP#{compId}     (Component)
    GSI1PK = TENANT#{t}#REFASSET#{targetAssetId}  GSI1SK = {type}#{srcId}    (Relationship)

There is NO inventory partition, no GSI2-5. Filter/facet/sort -> OpenSearch;
traverse/lineage -> Neptune (projected by Entity Service); purge/expiry -> TTL
(``purge_at``) + Streams. Business attributes are snake_case; structural keys
(PK/SK/GSI*) are UPPERCASE.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr, Key
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError
from domain.lifecycle import RevisionConflict
from domain.original_location import is_external, without_external
from infra import keys
from infra.review_repository import review_purge_at

from shared_utilities import outbox as outbox_lib
from shared_utilities.collection_membership import ITEMS_ATTRIBUTE
from shared_utilities.time_utils import utc_iso

_dynamodb = None
_serializer = TypeSerializer()

#: Sentinel tenant the shared schema catalog projects under.
#:
#: TWO independent reasons a row lands here, and both are load-bearing:
#:
#: * A seeded (``origin == "system"``) V1 schema emits its lifecycle events scoped to this id
#:   rather than to whoever published it, so the SHARED projection moves exactly once — see
#:   ``schema/api/permissions.read_tenant_for_record``.
#: * The V2 catalog seeder announces every published major under this sentinel because the
#:   mapping fan-out consumes the same event and fans out per tenant, so a tenant-scoped
#:   announcement would apply the platform's mapping to exactly one projection.
#:
#: Consumers of those projections must therefore read this partition in addition to the
#: caller's own. Spelled here rather than imported from the schema domain because the two
#: services are separate Lambda packages with separate layers — the same reason
#: ``mapping_generator`` declares its own copy of the search spine. Asserted equal to the
#: schema side by a test rather than trusted to stay in step, since a divergence would
#: silently hide every platform lane from the indexer.
SYSTEM_TENANT = "SYSTEM"


class WriteConflict(ValueError):
    """A conditional write lost a race (``ConditionalCheckFailedException``).

    Still a ``ValueError`` so every existing ``except ValueError`` keeps working,
    but typed so routes can answer 409 instead of 404 and the versioned-write
    core can retry allocation. ``colliding_version`` is set when the
    collision was a ``VERSION#n`` append, so the retry can skip past the orphan.
    """

    def __init__(self, message: str, *, colliding_version: int | None = None) -> None:
        super().__init__(message)
        self.colliding_version = colliding_version


class MetaAliasMoved(WriteConflict):
    """An expected-version alias move found production at another version."""


class UploadAlreadyFinalized(Exception):
    """The ``receiving`` Location was finalized by a concurrent completion registration.

    Raised by ``finalize_upload_location`` when its ``storage_status = receiving``
    condition fails. The completed bytes are already recorded, so the caller answers
    the idempotent ``no_op``.
    """

    def __init__(self, location_id: str) -> None:
        super().__init__(f"location {location_id} is no longer receiving")
        self.location_id = location_id


class VersionsRevMoved(WriteConflict):
    """A supersede found the representation's current version as expected, but its
    version set changed since it was read (``versions_rev`` moved): re-read and retry."""


class LocptrConflict(Exception):
    """A concurrent mint committed the LOCPTR first (same-key race).

    Raised by ``mint_asset_atomic`` when the ``attribute_not_exists`` condition on the
    base-table identity pointer fails. The caller re-reads the committed pointer and
    resolves ``no_op`` / ``new_version`` in a bounded single retry (no sweep, no lease).
    """

    def __init__(self, provider: str, uri: str) -> None:
        self.provider = provider
        self.uri = uri
        super().__init__(f"LOCPTR already exists for {provider}://{uri}")


class HashclaimConflict(Exception):
    """A concurrent mint claimed this content for the connector first (content race).

    Raised by ``mint_asset_atomic`` when the per-connector ``HASHCLAIM#{connectorId}#{crc}``
    ``attribute_not_exists`` condition fails: two concurrent same-content, different-key
    registrations in one connector raced. The loser re-reads ``by-checksum`` and resolves
    against the committed state (dedup outcome) rather than minting a second Asset.
    """

    def __init__(self, connector_id: str, content_hash: str) -> None:
        self.connector_id = connector_id
        self.content_hash = content_hash
        super().__init__(
            f"HASHCLAIM already exists for connector {connector_id} content {content_hash}"
        )


class MediaTimelineRaced(Exception):
    """Another write changed the asset's media timeline first (or the asset went away)."""


class SourceFactsRaced(Exception):
    """Another write changed the asset's source facts first (or the asset went away)."""


class DerivedClaimHeld(Exception):
    """The derivation ``(source, rule, start)`` is already claimed (``domain.derivation``).

    Raised by ``mint_derived_asset_atomic`` when the claim's ``attribute_not_exists``
    fails; the caller re-reads the claim to answer with the asset that holds it (or a
    conflict when its range differs).
    """


class SourceRenditionsRaced(Exception):
    """A renditions write lost a condition (step 9).

    ``reason`` is ``core`` (the core guard: another writer, a newer snapshot, a lost
    ownership or a trashed asset), ``identity`` (the identity location changed since it
    was read), ``pointer`` (the identity ``LOCPTR`` names another asset; never
    overwritten) or ``conflict`` (a transaction conflict: retry).
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class SourceLocationAttachRefused(Exception):
    """The asset cannot take a source location: gone, in the trash, or already holding one.

    Raised by ``attach_source_location_atomic`` when its core condition fails; the
    caller re-reads the core to say which.
    """


#: Page size of the derived-claim range read: a window meets one or two cuts of a rule,
#: plus the one claim that ends the read.
_DERIVED_CLAIM_PAGE = 4


def _get_dynamodb():
    global _dynamodb
    if _dynamodb is None:
        _dynamodb = boto3.resource("dynamodb")
    return _dynamodb


def _coerce(v):
    """Recursively drop ``None``s and convert floats to ``Decimal`` for DynamoDB."""
    if isinstance(v, dict):
        return {k: _coerce(x) for k, x in v.items() if x is not None}
    if isinstance(v, list):
        return [_coerce(x) for x in v]
    if isinstance(v, bool):
        return v
    if isinstance(v, float):
        return Decimal(str(v))
    return v


def _clean(item: dict) -> dict:
    """Drop ``None`` values and convert floats to ``Decimal`` for DynamoDB.

    DynamoDB's document client rejects Python ``float`` (``TypeError: Float
    types are not supported. Use Decimal types instead.``), which otherwise
    surfaces for any numeric technical metadata (bitrate, duration, fps, …).
    ``Decimal(str(v))`` avoids binary-float precision artifacts.
    """
    return {k: _coerce(v) for k, v in item.items() if v is not None}


def _strip_keys(item: dict) -> dict:
    """Remove DynamoDB structural keys from a returned item."""
    return {k: v for k, v in item.items() if k not in ("PK", "SK", "GSI1PK", "GSI1SK")}


def _rev_clause(expected: int) -> str:
    """Condition on a representation META's ``versions_rev`` (``#rev``) being
    ``:rev``; a row written before the counter existed has none, which counts as 0."""
    if int(expected) == 0:
        return "(attribute_not_exists(#rev) OR #rev = :rev)"
    return "#rev = :rev"


class AssetRepository:
    """DynamoDB adapter for the four-axis asset tree."""

    def __init__(self, table_name: str) -> None:
        self._table_name = table_name
        self._table = _get_dynamodb().Table(table_name)
        self._client = None

    # ------------------------------------------------------------------
    # Generic helpers
    # ------------------------------------------------------------------

    def _put(self, item: dict) -> None:
        self._table.put_item(Item=_clean(item))

    @property
    def _ll_client(self):
        """Standalone low-level client for ``TransactWriteItems``.

        A resource-derived client (``table.meta.client``) injects document transforms
        that double-process pre-marshalled ``TransactItems``; a standalone client takes
        the marshalled form as-is (mirrors the prompts/entities repositories).
        """
        if self._client is None:
            region = None
            try:
                region = self._table.meta.client.meta.region_name
            except Exception:  # pragma: no cover — defensive
                region = None
            self._client = boto3.client("dynamodb", region_name=region)
        return self._client

    def _marshal(self, item: dict) -> dict:
        """Serialize a cleaned item dict to DynamoDB AttributeValue form for transactions."""
        return {k: _serializer.serialize(v) for k, v in _clean(item).items()}

    # ------------------------------------------------------------------
    # Identity pointer (LOCPTR) — strongly-consistent identity
    # ------------------------------------------------------------------

    def _locptr_item(
        self,
        tenant_id: str,
        provider: str,
        uri: str,
        *,
        asset_id: str,
        rep_id: str,
        comp_id: str,
        loc_id: str,
        content_hash: str | None = None,
        checksum_algorithm: str | None = None,
        connector_id: str | None = None,
    ) -> dict:
        return {
            "PK": keys.locptr_pk(tenant_id, provider, uri),
            "SK": keys.sk_locptr(),
            "entity_type": "location_pointer",
            "tenant_id": tenant_id,
            "provider": provider,
            "uri": uri,
            "asset_id": asset_id,
            "representation_id": rep_id,
            "component_id": comp_id,
            "location_id": loc_id,
            "content_hash": content_hash,
            "checksum_algorithm": checksum_algorithm,
            "connector_id": connector_id,
        }

    def _hashclaim_item(
        self,
        tenant_id: str,
        connector_id: str,
        crc: str,
        *,
        asset_id: str,
        rep_id: str,
        comp_id: str,
    ) -> dict:
        return {
            "PK": keys.hashclaim_pk(tenant_id, connector_id, crc),
            "SK": keys.sk_hashclaim(),
            "entity_type": "content_claim",
            "tenant_id": tenant_id,
            "connector_id": connector_id,
            "content_hash": crc,
            "asset_id": asset_id,
            "representation_id": rep_id,
            "component_id": comp_id,
        }

    def find_locptr(self, tenant_id: str, provider: str, uri: str) -> dict | None:
        """Strongly-consistent (``ConsistentRead``) read of the base-table identity pointer.

        This is the identity resolution — never the GSI (GSIs are eventually
        consistent and reject ``ConsistentRead``). Returns the raw pointer item or None.
        """
        resp = self._table.get_item(
            Key={"PK": keys.locptr_pk(tenant_id, provider, uri), "SK": keys.sk_locptr()},
            ConsistentRead=True,
        )
        # Deliberately key-shaped: callers (the create_asset decision path)
        # derive the asset id from PK. Never serialized into API responses.
        pointer_item = resp.get("Item")
        return pointer_item

    def put_locptr(
        self,
        tenant_id: str,
        provider: str,
        uri: str,
        *,
        asset_id: str,
        rep_id: str,
        comp_id: str,
        loc_id: str,
        content_hash: str | None = None,
        checksum_algorithm: str | None = None,
        connector_id: str | None = None,
    ) -> None:
        """Upsert the identity pointer (unconditional).

        Used to refresh the pointer ``content_hash`` after a ``new_version`` supersede and
        to register a merged/added Location's URI, so a later re-ingest of that URI resolves
        ``no_op`` against the current bytes rather than minting anew.
        """
        self._put(
            self._locptr_item(
                tenant_id,
                provider,
                uri,
                asset_id=asset_id,
                rep_id=rep_id,
                comp_id=comp_id,
                loc_id=loc_id,
                content_hash=content_hash,
                checksum_algorithm=checksum_algorithm,
                connector_id=connector_id,
            )
        )

    def mint_asset_atomic(
        self,
        tenant_id: str,
        asset_id: str,
        *,
        core: dict,
        representation: dict,
        component: dict,
        location: dict,
        provider: str,
        uri: str,
        claim_content: bool = True,
        version_row: dict | None = None,
        identifiers: dict[str, str] | None = None,
    ) -> None:
        """All-or-nothing mint: one ``TransactWriteItems`` that conditionally Puts
        the ``LOCPTR`` (``attribute_not_exists``) alongside META#CORE / REP / COMP / LOC,
        and the representation's first version row when given.

        When ``claim_content`` is set (a first-of-its-content mint) and both ``connector_id``
        and ``content_hash`` are present, the transaction also conditionally Puts a
        per-connector ``HASHCLAIM#{connectorId}#{crc}`` (``attribute_not_exists``) — the
        within-connector concurrent-duplicate guard. Intentional duplicate mints (the dedup
        path) pass ``claim_content=False`` so the guard never blocks them.

        Raises :class:`LocptrConflict` when a concurrent mint committed the pointer first,
        or :class:`HashclaimConflict` when a concurrent mint claimed the content first, so
        the caller can re-read and resolve in a bounded single retry. Structural keys,
        ``entity_type``, and the Component GSI1 HASH# projection are stamped here (mirrors
        the individual ``put_*`` methods) so callers pass plain business dicts.
        """
        pk = keys.asset_pk(tenant_id, asset_id)
        rep_id = representation["representation_id"]
        comp_id = component["component_id"]
        loc_id = location["location_id"]

        core_item = {
            **core,
            "PK": pk,
            "SK": keys.sk_meta_core(),
            "entity_type": "asset_core",
            "tenant_id": tenant_id,
        }
        rep_item = {
            **representation,
            "PK": pk,
            "SK": keys.sk_representation(rep_id),
            "entity_type": "representation",
            "tenant_id": tenant_id,
        }
        comp_item = {
            **component,
            "PK": pk,
            "SK": keys.sk_component(rep_id, comp_id),
            "entity_type": "component",
            "tenant_id": tenant_id,
            "representation_id": rep_id,
        }
        content_hash = component.get("content_hash")
        if content_hash:
            algorithm = component.get("checksum_algorithm") or "CRC64NVME"
            comp_item["GSI1PK"] = keys.gsi1_hash(tenant_id, algorithm, content_hash)
            comp_item["GSI1SK"] = f"COMP#{comp_id}"
        loc_item = {
            **location,
            "PK": pk,
            "SK": keys.sk_location(rep_id, comp_id, loc_id),
            "entity_type": "location",
            "tenant_id": tenant_id,
            "representation_id": rep_id,
        }
        locptr_item = self._locptr_item(
            tenant_id,
            provider,
            uri,
            asset_id=asset_id,
            rep_id=rep_id,
            comp_id=comp_id,
            loc_id=loc_id,
            content_hash=content_hash,
            checksum_algorithm=component.get("checksum_algorithm"),
            connector_id=location.get("connector_id"),
        )

        # LOCPTR is TransactItems[0] (the same-key guard). The optional HASHCLAIM is next
        # (the within-connector content guard). Both use attribute_not_exists; their
        # positions are tracked so a cancellation reason maps to the right conflict.
        connector_id = location.get("connector_id")
        transact = [
            {
                "Put": {
                    "TableName": self._table_name,
                    "Item": self._marshal(locptr_item),
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            },
        ]
        locptr_idx = 0
        hashclaim_idx = None
        if claim_content and connector_id and content_hash:
            hashclaim_item = self._hashclaim_item(
                tenant_id,
                connector_id,
                content_hash,
                asset_id=asset_id,
                rep_id=rep_id,
                comp_id=comp_id,
            )
            transact.append(
                {
                    "Put": {
                        "TableName": self._table_name,
                        "Item": self._marshal(hashclaim_item),
                        "ConditionExpression": "attribute_not_exists(PK)",
                    }
                }
            )
            hashclaim_idx = len(transact) - 1
        transact += [
            {"Put": {"TableName": self._table_name, "Item": self._marshal(core_item)}},
            {"Put": {"TableName": self._table_name, "Item": self._marshal(rep_item)}},
            {"Put": {"TableName": self._table_name, "Item": self._marshal(comp_item)}},
            {"Put": {"TableName": self._table_name, "Item": self._marshal(loc_item)}},
        ]
        if version_row is not None:
            rep_id = representation["representation_id"]
            version_item = {
                **{k: v for k, v in version_row.items() if v is not None},
                "PK": keys.rephist_pk(tenant_id, asset_id),
                "SK": keys.sk_rephist(rep_id, version_row["order_key"], version_row["version_id"]),
                "entity_type": "version",
                "tenant_id": tenant_id,
                "representation_id": rep_id,
            }
            transact.append(
                {"Put": {"TableName": self._table_name, "Item": self._marshal(version_item)}}
            )
        # The asset's registration identifiers (its filename and clip name) commit with it:
        # an asset that exists is findable by them, and a lost mint leaves none behind.
        # Unconditional — each pointer is this asset's own item under the shared value.
        for scope, value in (identifiers or {}).items():
            transact += [
                {"Put": {"TableName": self._table_name, "Item": self._marshal(item)}}
                for item in self.identifier_items(tenant_id, asset_id, scope, value)
            ]
        client = self._ll_client
        try:
            client.transact_write_items(TransactItems=transact)
        except client.exceptions.TransactionCanceledException as exc:
            reasons = exc.response.get("CancellationReasons", []) or []

            def _failed(idx: int) -> bool:
                return idx < len(reasons) and reasons[idx].get("Code") == "ConditionalCheckFailed"

            # Same-key (LOCPTR) wins precedence — a known uri resolves no_op/new_version.
            if _failed(locptr_idx):
                raise LocptrConflict(provider, uri) from exc
            if hashclaim_idx is not None and _failed(hashclaim_idx):
                raise HashclaimConflict(connector_id, content_hash) from exc
            # Defensive: a conditional failed but we could not localize it — treat as a
            # same-key conflict so the caller re-reads rather than silently dropping.
            if any(r.get("Code") == "ConditionalCheckFailed" for r in reasons):
                raise LocptrConflict(provider, uri) from exc
            raise

    def mint_derived_asset_atomic(
        self,
        tenant_id: str,
        *,
        source_asset_id: str,
        rule_id: str,
        start: str,
        end: str,
        core: dict,
        relationship: dict,
    ) -> None:
        """All-or-nothing mint of a DERIVED asset: claim + META#CORE + DERIVED_FROM edge.

        The claim (``sk_derived_claim``) sits under the SOURCE's partition with
        ``attribute_not_exists``, so two registrations of one derivation can never both
        mint; the loser gets :class:`DerivedClaimHeld` and reads the claim back. There is
        no LOCPTR: a derived asset has no location until one is added later.
        """
        derived_asset_id = core["asset_id"]
        claim_item = {
            "PK": keys.asset_pk(tenant_id, source_asset_id),
            "SK": keys.sk_derived_claim(rule_id, start),
            "entity_type": "derived_claim",
            "tenant_id": tenant_id,
            "source_asset_id": source_asset_id,
            "derived_asset_id": derived_asset_id,
            "rule_id": rule_id,
            "start": start,
            "end": end,
        }
        # The rule's directory row: lets placement list the source's rules. Same
        # content every time, so an unconditional put; it never fails the transaction.
        rule_item = {
            "PK": keys.asset_pk(tenant_id, source_asset_id),
            "SK": keys.sk_derived_rule(rule_id),
            "entity_type": "derived_rule",
            "tenant_id": tenant_id,
            "source_asset_id": source_asset_id,
            "rule_id": rule_id,
        }
        core_item = {
            **core,
            "PK": keys.asset_pk(tenant_id, derived_asset_id),
            "SK": keys.sk_meta_core(),
            "entity_type": "asset_core",
            "tenant_id": tenant_id,
        }
        rel_item = {
            **relationship,
            "PK": keys.asset_pk(tenant_id, relationship["source_asset_id"]),
            "SK": keys.sk_relationship(relationship["edge_type"], relationship["relationship_id"]),
            "entity_type": "relationship",
            "tenant_id": tenant_id,
            "GSI1PK": keys.gsi1_refasset(tenant_id, relationship["target_asset_id"]),
            "GSI1SK": (
                f"{relationship['edge_type']}#{relationship['source_asset_id']}#"
                f"{relationship['relationship_id']}"
            ),
        }
        client = self._ll_client
        try:
            client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._table_name,
                            "Item": self._marshal(claim_item),
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                    {"Put": {"TableName": self._table_name, "Item": self._marshal(core_item)}},
                    {"Put": {"TableName": self._table_name, "Item": self._marshal(rel_item)}},
                    {"Put": {"TableName": self._table_name, "Item": self._marshal(rule_item)}},
                ]
            )
        except client.exceptions.TransactionCanceledException as exc:
            reasons = exc.response.get("CancellationReasons", []) or []
            if any(r.get("Code") == "ConditionalCheckFailed" for r in reasons):
                raise DerivedClaimHeld(f"{source_asset_id} {rule_id} {start}") from exc
            raise

    def attach_source_location_atomic(
        self,
        tenant_id: str,
        asset_id: str,
        *,
        representation: dict,
        component: dict,
        location: dict,
        source_ref: str,
        updated_by: str,
        source_renditions: dict | None = None,
    ) -> None:
        """Give an existing (derived) asset its own source location, all or nothing.

        One ``TransactWriteItems``: the ``LOCPTR`` for the Location's uri
        (``attribute_not_exists``, so a uri held by another asset is refused), the
        representation, component and Location rows, and a core update that points
        ``source_ref`` at the new source and stamps ``source_location_attached_at``.
        The core update is conditional on the asset existing, not being in the trash
        and holding no source location yet, so a trashed asset or a second, different
        source uri never half-commits.

        ``source_renditions``, when given, is written on the core in the same update:
        the summary of the derived asset's one rendition, so the
        renditions route finds a summary and the identity on that rendition.

        Raises :class:`LocptrConflict` when the uri's pointer exists, and
        :class:`SourceLocationAttachRefused` when the core condition fails.
        """
        pk = keys.asset_pk(tenant_id, asset_id)
        rep_id = representation["representation_id"]
        comp_id = component["component_id"]
        loc_id = location["location_id"]
        provider, uri = location["provider"], location["uri"]
        locptr_item = self._locptr_item(
            tenant_id,
            provider,
            uri,
            asset_id=asset_id,
            rep_id=rep_id,
            comp_id=comp_id,
            loc_id=loc_id,
            connector_id=location.get("connector_id"),
        )
        rep_item = {
            **representation,
            "PK": pk,
            "SK": keys.sk_representation(rep_id),
            "entity_type": "representation",
            "tenant_id": tenant_id,
        }
        comp_item = {
            **component,
            "PK": pk,
            "SK": keys.sk_component(rep_id, comp_id),
            "entity_type": "component",
            "tenant_id": tenant_id,
            "representation_id": rep_id,
        }
        loc_item = {
            **location,
            "PK": pk,
            "SK": keys.sk_location(rep_id, comp_id, loc_id),
            "entity_type": "location",
            "tenant_id": tenant_id,
            "representation_id": rep_id,
        }
        now = utc_iso()
        update_expression = (
            "SET source_ref = :ref, source_location_attached_at = :now, "
            "updated_at = :now, updated_by = :by"
        )
        if source_renditions is not None:
            update_expression += ", source_renditions = :sr"
            if source_renditions.get("identity_representation_id"):
                update_expression += ", source_representation_id = :srid"
        core_update = {
            "Update": {
                "TableName": self._table_name,
                "Key": {
                    "PK": _serializer.serialize(pk),
                    "SK": _serializer.serialize(keys.sk_meta_core()),
                },
                "UpdateExpression": update_expression,
                "ConditionExpression": (
                    "attribute_exists(PK) AND attribute_not_exists(source_location_attached_at)"
                    " AND NOT (#st IN (:trashed, :purging))"
                ),
                "ExpressionAttributeNames": {"#st": "status"},
                "ExpressionAttributeValues": {
                    ":ref": _serializer.serialize(source_ref),
                    ":now": _serializer.serialize(now),
                    ":by": _serializer.serialize(updated_by or ""),
                    ":trashed": _serializer.serialize("trashed"),
                    ":purging": _serializer.serialize("purging"),
                },
            }
        }
        if source_renditions is not None:
            core_update["Update"]["ExpressionAttributeValues"][":sr"] = _serializer.serialize(
                _coerce(source_renditions)
            )
            if source_renditions.get("identity_representation_id"):
                core_update["Update"]["ExpressionAttributeValues"][":srid"] = _serializer.serialize(
                    str(source_renditions["identity_representation_id"])
                )
        client = self._ll_client
        try:
            client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._table_name,
                            "Item": self._marshal(locptr_item),
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                    core_update,
                    {"Put": {"TableName": self._table_name, "Item": self._marshal(rep_item)}},
                    {"Put": {"TableName": self._table_name, "Item": self._marshal(comp_item)}},
                    {"Put": {"TableName": self._table_name, "Item": self._marshal(loc_item)}},
                ]
            )
        except client.exceptions.TransactionCanceledException as exc:
            reasons = exc.response.get("CancellationReasons", []) or []

            def _failed(idx: int) -> bool:
                return idx < len(reasons) and reasons[idx].get("Code") == "ConditionalCheckFailed"

            if _failed(0):
                raise LocptrConflict(provider, uri) from exc
            if _failed(1):
                raise SourceLocationAttachRefused(asset_id) from exc
            raise

    def list_derived_rules(self, tenant_id: str, source_asset_id: str) -> list[str]:
        """The ids of every rule that has cut the source (its ``DERIVEDRULE#`` rows),
        strongly consistent: one small row per rule."""
        rows = self._query_all(
            KeyConditionExpression=Key("PK").eq(keys.asset_pk(tenant_id, source_asset_id))
            & Key("SK").begins_with(keys.sk_derived_rule_prefix()),
            ConsistentRead=True,
        )
        return [str(r["rule_id"]) for r in rows if r.get("rule_id")]

    def find_derived_claims_meeting(
        self,
        tenant_id: str,
        source_asset_id: str,
        *,
        rule_id: str,
        start: int,
        end: int,
    ) -> list[dict]:
        """One rule's claims whose ``[start, end)`` meets ``[start, end)``, oldest first.

        Reads the claims that START before ``end``, newest first and strongly
        consistent, and stops at the first one starting at or before ``start``: a rule's
        cuts never overlap (``live_sources.derivation`` clips them at the day's anchor),
        so no earlier claim can reach into the range. Cost: O(claims starting inside the
        range) + 1, whatever the source's age (R7). Placement used to read every
        incoming edge of the source through GSI1 — one per derived asset ever cut — and
        an eventually consistent one at that (requirements problem 12).
        """
        prefix = keys.sk_derived_claim_prefix(rule_id)
        low = keys.sk_derived_claim(rule_id, "0")
        high = f"{prefix}{int(end) - 1:0{keys.DERIVED_CLAIM_START_WIDTH}d}"
        kwargs: dict = {
            "KeyConditionExpression": Key("PK").eq(keys.asset_pk(tenant_id, source_asset_id))
            & Key("SK").between(low, high),
            "ScanIndexForward": False,
            "ConsistentRead": True,
            # Without a Limit DynamoDB returns up to 1 MB of claims per page — every cut
            # the source ever had — and bills for all of them even though the loop stops at
            # the first one at or before `start`. Small pages keep the read O(cuts in range).
            "Limit": _DERIVED_CLAIM_PAGE,
        }
        out: list[dict] = []
        while True:
            resp = self._table.query(**kwargs)
            done = False
            for item in resp.get("Items") or []:
                claim = _strip_keys(item)
                claim_start, claim_end = int(claim["start"]), int(claim["end"])
                if claim_end > start:
                    out.append(claim)
                if claim_start <= start:
                    done = True
                    break
            lek = resp.get("LastEvaluatedKey")
            if done or not lek:
                break
            kwargs["ExclusiveStartKey"] = lek
        out.reverse()
        return out

    def derived_rule_span(
        self, tenant_id: str, source_asset_id: str, *, rule_id: str
    ) -> dict | None:
        """``{from, until}`` of one rule's derived assets: the earliest claim's ``start``
        and the latest claim's ``end`` (ns strings), or ``None`` without a claim.

        Two ``Limit=1`` queries over the rule's claims, oldest and newest start first:
        a rule's ranges never overlap, so the newest start holds the latest end.
        """
        pk = keys.asset_pk(tenant_id, source_asset_id)
        prefix = keys.sk_derived_claim_prefix(rule_id)
        edges = []
        for forward in (True, False):
            items = (
                self._table.query(
                    KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with(prefix),
                    ScanIndexForward=forward,
                    Limit=1,
                    ConsistentRead=True,
                ).get("Items")
                or []
            )
            if not items:
                return None
            edges.append(items[0])
        return {"from": str(edges[0]["start"]), "until": str(edges[1]["end"])}

    def list_rendition_rows(self, tenant_id: str, source_asset_id: str) -> list[dict]:
        """An asset's source rendition rows only (``REP#rep-rend-``): what a derived
        asset's read shows of its origin, without the origin's other representations."""
        return [
            _strip_keys(row)
            for row in self._query_all(
                KeyConditionExpression=Key("PK").eq(keys.asset_pk(tenant_id, source_asset_id))
                & Key("SK").begins_with(keys.sk_source_rendition_range_prefix()),
            )
        ]

    def find_derived_claim(
        self, tenant_id: str, source_asset_id: str, *, rule_id: str, start: str
    ) -> dict | None:
        """The claim naming the derived asset of ``(source, rule, start)``, consistently read."""
        item = self._table.get_item(
            Key={
                "PK": keys.asset_pk(tenant_id, source_asset_id),
                "SK": keys.sk_derived_claim(rule_id, start),
            },
            ConsistentRead=True,
        ).get("Item")
        return None if item is None else _strip_keys(item)

    def quarantine_hold(
        self,
        tenant_id: str,
        provider: str,
        uri: str,
        *,
        candidate_id: str,
        connector_id: str | None = None,
        content_hash: str | None = None,
        checksum_algorithm: str | None = None,
    ) -> None:
        """Hold the identity guards for a quarantined duplicate-review candidate.

        Conditionally Puts a **pending-review LOCPTR** (``entity_type=review_pointer``,
        ``pending_review=True``, ``candidate_id``, no ``asset_id``) and — when connector +
        content are present — the per-connector ``HASHCLAIM``, both ``attribute_not_exists``,
        in one ``TransactWriteItems``. This holds the uri + content during the pending window
        so a same-uri/same-content re-ingest resolves ``no_op`` (a same-uri re-ingest hits the
        pending pointer at identity resolution; a same-content re-ingest raises the conflict).

        Raises :class:`LocptrConflict` / :class:`HashclaimConflict` when a candidate or Asset
        already holds the uri/content, so the caller can no_op instead of creating a second
        candidate.
        """
        # The pending guards carry the same bounded TTL as the review candidate,
        # so an unresolved candidate's identity holds are auto-released on expiry rather than
        # permanently suppressing a future re-ingest of the same uri/content.
        purge_at = review_purge_at()
        review_ptr = {
            "PK": keys.locptr_pk(tenant_id, provider, uri),
            "SK": keys.sk_locptr(),
            "entity_type": "review_pointer",
            "pending_review": True,
            "tenant_id": tenant_id,
            "provider": provider,
            "uri": uri,
            "candidate_id": candidate_id,
            "content_hash": content_hash,
            "checksum_algorithm": checksum_algorithm,
            "connector_id": connector_id,
            "purge_at": purge_at,
        }
        transact = [
            {
                "Put": {
                    "TableName": self._table_name,
                    "Item": self._marshal(review_ptr),
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            },
        ]
        hashclaim_idx = None
        if connector_id and content_hash:
            claim = self._hashclaim_item(
                tenant_id,
                connector_id,
                content_hash,
                asset_id="",  # a pending candidate has no Asset yet
                rep_id="",
                comp_id="",
            )
            claim["candidate_id"] = candidate_id
            claim["pending_review"] = True
            claim["purge_at"] = purge_at
            transact.append(
                {
                    "Put": {
                        "TableName": self._table_name,
                        "Item": self._marshal(claim),
                        "ConditionExpression": "attribute_not_exists(PK)",
                    }
                }
            )
            hashclaim_idx = len(transact) - 1
        client = self._ll_client
        try:
            client.transact_write_items(TransactItems=transact)
        except client.exceptions.TransactionCanceledException as exc:
            reasons = exc.response.get("CancellationReasons", []) or []

            def _failed(idx: int) -> bool:
                return idx < len(reasons) and reasons[idx].get("Code") == "ConditionalCheckFailed"

            if _failed(0):
                raise LocptrConflict(provider, uri) from exc
            if hashclaim_idx is not None and _failed(hashclaim_idx):
                # Disambiguate WHO holds the content claim. A claim held by another PENDING
                # candidate means this same-content re-ingest must no_op (no
                # second candidate for the same pending content). But a claim held by a
                # MINTED Asset is just the canonical that triggered this dedup in the first
                # place — the same-connector duplicate MUST still get its review candidate,
                # holding only its own uri pointer. Treating the canonical's claim as a
                # conflict made every same-connector link_and_review duplicate silently
                # no_op (found live on a dev environment), so the default strategy never
                # produced a review candidate.
                if self._claim_is_pending_review(tenant_id, connector_id, content_hash):
                    raise HashclaimConflict(connector_id, content_hash) from exc
                try:
                    self._table.put_item(
                        Item=review_ptr,
                        ConditionExpression="attribute_not_exists(PK)",
                    )
                except ClientError as put_exc:
                    if put_exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                        # A concurrent registration claimed this uri between the two writes.
                        raise LocptrConflict(provider, uri) from put_exc
                    raise
                return
            if any(r.get("Code") == "ConditionalCheckFailed" for r in reasons):
                raise LocptrConflict(provider, uri) from exc
            raise

    def _claim_is_pending_review(
        self, tenant_id: str, connector_id: str | None, content_hash: str | None
    ) -> bool:
        """True when the existing per-connector HASHCLAIM is held by a PENDING candidate."""
        if not connector_id or not content_hash:
            return False
        resp = self._table.get_item(
            Key={
                "PK": keys.hashclaim_pk(tenant_id, connector_id, content_hash),
                "SK": keys.sk_hashclaim(),
            },
            ConsistentRead=True,
        )
        return bool((resp.get("Item") or {}).get("pending_review"))

    def release_quarantine_hold(
        self,
        tenant_id: str,
        provider: str,
        uri: str,
        *,
        connector_id: str | None = None,
        content_hash: str | None = None,
    ) -> None:
        """Release the pending identity guards held for a duplicate-review candidate.

        Deletes the pending ``review_pointer`` LOCPTR (and the per-connector pending HASHCLAIM
        when present), each guarded on ``pending_review = True`` so a promoted/real pointer is
        never removed. Idempotent: a missing or already-real guard is a no-op. Used by a
        discard resolution (so a future re-ingest is not silently suppressed) and before a
        promotion mint (so the mint's own LOCPTR/HASHCLAIM writes do not conflict).
        """
        guard = {
            "ConditionExpression": "attribute_exists(PK) AND #pr = :t",
            "ExpressionAttributeNames": {"#pr": "pending_review"},
            "ExpressionAttributeValues": {":t": True},
        }
        try:
            self._table.delete_item(
                Key={"PK": keys.locptr_pk(tenant_id, provider, uri), "SK": keys.sk_locptr()},
                **guard,
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
        if connector_id and content_hash:
            try:
                self._table.delete_item(
                    Key={
                        "PK": keys.hashclaim_pk(tenant_id, connector_id, content_hash),
                        "SK": keys.sk_hashclaim(),
                    },
                    **guard,
                )
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                    raise

    def _update(
        self,
        pk: str,
        sk: str,
        updates: dict,
        *,
        expected_updated_at: str | None = None,
        require_exists: bool = True,
    ) -> dict:
        """Generic SET/REMOVE update; raises ValueError on optimistic-lock conflict.

        ``require_exists=False`` turns the call into an upsert (used by alias
        rows, which are created on first repoint).
        """
        set_parts: list[str] = []
        remove_parts: list[str] = []
        names: dict[str, str] = {}
        values: dict[str, object] = {}

        for idx, (key, value) in enumerate(updates.items()):
            name = f"#f{idx}"
            names[name] = key
            if value is None:
                remove_parts.append(name)
            else:
                val = f":v{idx}"
                # Same float→Decimal coercion as _clean: SET values with floats
                # (confidence, OTIO rates) otherwise TypeError at the client.
                values[val] = _coerce(value)
                set_parts.append(f"{name} = {val}")

        expr = ""
        if set_parts:
            expr += "SET " + ", ".join(set_parts)
        if remove_parts:
            expr += (" " if expr else "") + "REMOVE " + ", ".join(remove_parts)

        conditions: list[str] = []
        if require_exists:
            conditions.append("attribute_exists(PK)")
        if expected_updated_at is not None:
            names["#updAt"] = "updated_at"
            values[":expUpd"] = expected_updated_at
            conditions.append("#updAt = :expUpd")

        kwargs: dict = {
            "Key": {"PK": pk, "SK": sk},
            "UpdateExpression": expr,
            "ExpressionAttributeNames": names,
            "ReturnValues": "ALL_NEW",
        }
        if conditions:
            kwargs["ConditionExpression"] = " AND ".join(conditions)
        if values:
            kwargs["ExpressionAttributeValues"] = values

        try:
            resp = self._table.update_item(**kwargs)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise WriteConflict("Conflict: asset was modified by another request") from exc
            raise
        return _strip_keys(resp["Attributes"])

    def _query_all(self, **kwargs) -> list[dict]:
        rows: list[dict] = []
        while True:
            resp = self._table.query(**kwargs)
            rows.extend(resp.get("Items", []))
            lek = resp.get("LastEvaluatedKey")
            if not lek:
                break
            kwargs["ExclusiveStartKey"] = lek
        return rows

    # ------------------------------------------------------------------
    # Asset core (META#CORE)
    # ------------------------------------------------------------------

    def put_meta_core(self, tenant_id: str, asset_id: str, core: dict) -> None:
        self._put(
            {
                **core,
                "PK": keys.asset_pk(tenant_id, asset_id),
                "SK": keys.sk_meta_core(),
                "entity_type": "asset_core",
                "tenant_id": tenant_id,
            }
        )

    # ------------------------------------------------------------------
    # Provenance declarations (a writer's stamp, consumed at registration)
    # ------------------------------------------------------------------

    def put_provenance_declaration(
        self,
        tenant_id: str,
        storage_uri: str,
        *,
        stamp: dict,
        declared_by: str,
        ttl_seconds: int,
        intent: dict | None = None,
    ) -> None:
        """Record the stamp (and the write's intent) a writer declared for
        ``storage_uri`` (upsert; TTL'd)."""
        import time as _time

        now = int(_time.time())
        self._put(
            {
                "PK": keys.provenance_declaration_pk(tenant_id),
                "SK": keys.sk_provenance_declaration(storage_uri),
                "tenant_id": tenant_id,
                "storage_uri": storage_uri,
                "stamp": stamp,
                "intent": intent,
                "declared_by": declared_by,
                "declared_at": now,
                "purge_at": now + int(ttl_seconds),
            }
        )

    def get_provenance_declaration(self, tenant_id: str, storage_uri: str) -> dict | None:
        """The declared stamp for ``storage_uri`` (strongly consistent), or None."""
        resp = self._table.get_item(
            Key={
                "PK": keys.provenance_declaration_pk(tenant_id),
                "SK": keys.sk_provenance_declaration(storage_uri),
            },
            ConsistentRead=True,
        )
        item = resp.get("Item")
        if not item or item.get("storage_uri") != storage_uri:
            return None
        return item

    def delete_provenance_declaration(self, tenant_id: str, storage_uri: str) -> None:
        """Drop a declaration once a registration has used it (best effort)."""
        self._table.delete_item(
            Key={
                "PK": keys.provenance_declaration_pk(tenant_id),
                "SK": keys.sk_provenance_declaration(storage_uri),
            }
        )

    def find_meta_core(self, tenant_id: str, asset_id: str) -> dict | None:
        """Strongly-consistent point read of an asset's META#CORE row."""
        resp = self._table.get_item(
            Key={"PK": keys.asset_pk(tenant_id, asset_id), "SK": keys.sk_meta_core()},
            ConsistentRead=True,
        )
        item = resp.get("Item")
        return _strip_keys(item) if item else None

    def update_meta_core(
        self,
        tenant_id: str,
        asset_id: str,
        updates: dict,
        *,
        expected_updated_at: str | None = None,
    ) -> dict:
        return self._update(
            keys.asset_pk(tenant_id, asset_id),
            keys.sk_meta_core(),
            updates,
            expected_updated_at=expected_updated_at,
        )

    def put_media_timeline(
        self,
        tenant_id: str,
        asset_id: str,
        timeline: dict,
        *,
        expected_revision: int | None,
    ) -> int:
        """Replace the core's ``media_timeline`` if nobody wrote it since ``expected_revision``.

        The timeline carries its own revision counter rather than riding the core's
        ``updated_at``: a connector observes a source every minute, and tying that to
        the optimistic lock a person's title edit uses would fail one or the other on
        every overlap. ``updated_at`` is therefore left alone. Conditional on the row
        existing and not being trashed. Returns the new revision; raises
        :class:`MediaTimelineRaced` when another write landed first (the caller
        re-reads and re-merges), so two concurrent writers can never lose an update.
        """
        next_revision = (expected_revision or 0) + 1
        names = {"#mt": "media_timeline", "#rev": "media_timeline_rev", "#st": "status"}
        values: dict[str, object] = {
            ":mt": _coerce(timeline),
            ":next": next_revision,
            ":trashed": "trashed",
            ":purging": "purging",
        }
        not_trashed = "NOT (#st IN (:trashed, :purging))"
        if expected_revision is None:
            condition = f"attribute_exists(PK) AND attribute_not_exists(#rev) AND {not_trashed}"
        else:
            condition = f"attribute_exists(PK) AND #rev = :cur AND {not_trashed}"
            values[":cur"] = expected_revision
        try:
            self._table.update_item(
                Key={"PK": keys.asset_pk(tenant_id, asset_id), "SK": keys.sk_meta_core()},
                UpdateExpression="SET #mt = :mt, #rev = :next",
                ConditionExpression=condition,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise MediaTimelineRaced(asset_id) from exc
            raise
        return next_revision

    def put_source_facts(
        self,
        tenant_id: str,
        asset_id: str,
        facts: dict,
        *,
        expected_revision: int | None,
        original: dict | None = None,
    ) -> int:
        """Replace the core's ``source_facts`` if nobody wrote them since ``expected_revision``.

        Guarded by its own revision (``source_facts_rev``), not the core's ``updated_at``
        or ``rev``, so a connector's report never fails a person's edit or a lifecycle
        command and the reverse. A trashed asset still takes facts (a restore at the
        source arrives after it was trashed); a purging one does not. Returns the new
        revision; raises :class:`SourceFactsRaced` when another write landed first, so
        the caller re-reads and re-merges.

        ``original`` (``domain.original_location.original_row``) is the asset's Original
        location, written in the same transaction under the same guard, so an Original
        can only change with the facts that describe it and a stale report cannot
        overwrite it. It is stored under ``EXTLOC#`` and no location pointer is written.
        """
        if original is not None:
            return self._put_source_facts_with_original(
                tenant_id, asset_id, facts, expected_revision=expected_revision, original=original
            )
        next_revision = (expected_revision or 0) + 1
        names = {"#sf": "source_facts", "#rev": "source_facts_rev", "#st": "status"}
        values: dict[str, object] = {
            ":sf": _coerce(facts),
            ":next": next_revision,
            ":purging": "purging",
        }
        not_purging = "#st <> :purging"
        if expected_revision is None:
            condition = f"attribute_exists(PK) AND attribute_not_exists(#rev) AND {not_purging}"
        else:
            condition = f"attribute_exists(PK) AND #rev = :cur AND {not_purging}"
            values[":cur"] = expected_revision
        try:
            self._table.update_item(
                Key={"PK": keys.asset_pk(tenant_id, asset_id), "SK": keys.sk_meta_core()},
                UpdateExpression="SET #sf = :sf, #rev = :next",
                ConditionExpression=condition,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise SourceFactsRaced(asset_id) from exc
            raise
        return next_revision

    def _put_source_facts_with_original(
        self,
        tenant_id: str,
        asset_id: str,
        facts: dict,
        *,
        expected_revision: int | None,
        original: dict,
    ) -> int:
        if not is_external(original):
            raise ValueError("an Original location must have origin 'external'")
        pk = keys.asset_pk(tenant_id, asset_id)
        next_revision = (expected_revision or 0) + 1
        names = {"#sf": "source_facts", "#rev": "source_facts_rev", "#st": "status"}
        values: dict[str, object] = {
            ":sf": _coerce(facts),
            ":next": next_revision,
            ":purging": "purging",
        }
        not_purging = "#st <> :purging"
        if expected_revision is None:
            condition = f"attribute_exists(PK) AND attribute_not_exists(#rev) AND {not_purging}"
        else:
            condition = f"attribute_exists(PK) AND #rev = :cur AND {not_purging}"
            values[":cur"] = expected_revision
        item = {
            **original,
            "PK": pk,
            "SK": keys.sk_external_location(
                original["representation_id"], original["component_id"], original["location_id"]
            ),
            "entity_type": "location",
            "tenant_id": tenant_id,
            "asset_id": asset_id,
        }
        client = self._table.meta.client
        try:
            client.transact_write_items(
                TransactItems=[
                    {
                        "Update": {
                            "TableName": self._table.name,
                            "Key": {"PK": pk, "SK": keys.sk_meta_core()},
                            "UpdateExpression": "SET #sf = :sf, #rev = :next",
                            "ConditionExpression": condition,
                            "ExpressionAttributeNames": names,
                            "ExpressionAttributeValues": values,
                        }
                    },
                    {"Put": {"TableName": self._table.name, "Item": _clean(item)}},
                ]
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "TransactionCanceledException":
                raise SourceFactsRaced(asset_id) from exc
            raise
        return next_revision

    # ------------------------------------------------------------------
    # Source renditions (PUT /assets/{id}/source-renditions)
    # ------------------------------------------------------------------

    def list_rep_rows(self, tenant_id: str, asset_id: str) -> list[dict]:
        """Every ``REP#`` row of the asset, strongly consistent and paged to the end.

        The renditions route diffs against this read, so a partial read must never pass
        for the whole: ``_query_all`` follows every page or raises.
        """
        return self._query_all(
            KeyConditionExpression=Key("PK").eq(keys.asset_pk(tenant_id, asset_id))
            & Key("SK").begins_with("REP#"),
            ConsistentRead=True,
        )

    @staticmethod
    def _rendition_sk(row_key: tuple) -> str:
        kind = row_key[0]
        if kind == "rep":
            return keys.sk_representation(row_key[1])
        if kind == "comp":
            return keys.sk_component(row_key[1], row_key[2])
        if kind == "loc":
            return keys.sk_location(row_key[1], row_key[2], row_key[3])
        raise ValueError(f"not a REP# row key: {row_key!r}")

    def _rendition_item(self, tenant_id: str, pk: str, row_key: tuple, row: dict) -> dict:
        entity = {"rep": "representation", "comp": "component", "loc": "location"}[row_key[0]]
        clean = {k: v for k, v in row.items() if k not in ("PK", "SK", "GSI1PK", "GSI1SK")}
        return {
            **clean,
            "PK": pk,
            "SK": self._rendition_sk(row_key),
            "entity_type": entity,
            "tenant_id": tenant_id,
        }

    def _source_renditions_guard(
        self, *, caller: str, observed_at_ms: int | None
    ) -> tuple[str, dict, dict]:
        names = {"#st": "status", "#sr": "source_renditions", "#oa": "observed_at_ms"}
        values: dict = {
            ":caller": _serializer.serialize(caller),
            ":trashed": _serializer.serialize("trashed"),
            ":purging": _serializer.serialize("purging"),
        }
        condition = (
            "attribute_exists(PK) AND connector_id = :caller AND NOT (#st IN (:trashed, :purging))"
        )
        if observed_at_ms is not None:
            condition += " AND (attribute_not_exists(#sr.#oa) OR #sr.#oa <= :oa)"
            values[":oa"] = _serializer.serialize(observed_at_ms)
        return condition, names, values

    @staticmethod
    def _summary_set_clause(summary: dict) -> tuple[str, dict]:
        """``SET`` clause writing the renditions summary and the asset's source-file pointer.

        ``source_representation_id`` follows the summary's ``identity_representation_id``: the
        file whose tags are the asset's global values is the identity rendition, and it moves
        when the identity moves. A summary without one leaves the pointer as it is.
        """
        identity = summary.get("identity_representation_id")
        if not identity:
            return "SET #sr = :summary", {}
        return (
            "SET #sr = :summary, source_representation_id = :srid",
            {":srid": _serializer.serialize(str(identity))},
        )

    def write_source_renditions(
        self,
        tenant_id: str,
        asset_id: str,
        *,
        caller: str,
        observed_at_ms: int | None,
        summary: dict,
        puts: dict,
        deletes: Sequence[tuple],
        identity_delete: tuple | None = None,
        identity_update: tuple | None = None,
        identity_pointer: dict | None = None,
    ) -> None:
        """One ``TransactWriteItems`` for a changing snapshot (step 8).

        Item 0 sets the core's ``source_renditions`` summary under the guard: the row
        exists, its ``connector_id`` is ``caller``, it is not trashed, and its stored
        ``observed_at_ms`` is not newer. Then a ``Put`` per row of ``puts`` and a
        ``Delete`` per key of ``deletes`` (row keys of ``domain.source_renditions``).

        ``identity_delete`` (``(row_key, updated_at)``) deletes the stored identity
        location only if its ``updated_at`` is still the value read (or still absent),
        so the move never writes a stale copy over a locator refresh; its new row is in
        ``puts``. ``identity_update`` is the same condition on an in-place rewrite.
        ``identity_pointer`` (``{provider, uri, representation_id, component_id,
        location_id, connector_id}``) rewrites the identity ``LOCPTR`` only while it
        names this asset (or is absent): a pointer another asset holds is never
        overwritten.

        Raises :class:`SourceRenditionsRaced` with the reason of the failed condition.
        """
        pk = keys.asset_pk(tenant_id, asset_id)
        condition, names, values = self._source_renditions_guard(
            caller=caller, observed_at_ms=observed_at_ms
        )
        values[":summary"] = _serializer.serialize(_coerce(summary))
        set_expression, pointer_values = self._summary_set_clause(summary)
        values.update(pointer_values)
        transact: list[dict] = [
            {
                "Update": {
                    "TableName": self._table_name,
                    "Key": {
                        "PK": _serializer.serialize(pk),
                        "SK": _serializer.serialize(keys.sk_meta_core()),
                    },
                    "UpdateExpression": set_expression,
                    "ConditionExpression": condition,
                    "ExpressionAttributeNames": names,
                    "ExpressionAttributeValues": values,
                }
            }
        ]
        positions: dict[int, str] = {0: "core"}

        def _expected(updated_at: str | None) -> dict:
            if updated_at is None:
                return {
                    "ConditionExpression": "attribute_not_exists(updated_at)",
                }
            return {
                "ConditionExpression": "updated_at = :upd",
                "ExpressionAttributeValues": {":upd": _serializer.serialize(updated_at)},
            }

        conditioned = {}
        if identity_update is not None:
            conditioned[identity_update[0]] = identity_update[1]
        for row_key, row in puts.items():
            item = {
                "TableName": self._table_name,
                "Item": self._marshal(self._rendition_item(tenant_id, pk, row_key, row)),
            }
            if row_key in conditioned:
                item.update(_expected(conditioned[row_key]))
                positions[len(transact)] = "identity"
            transact.append({"Put": item})
        if identity_delete is not None:
            row_key, updated_at = identity_delete
            positions[len(transact)] = "identity"
            transact.append(
                {
                    "Delete": {
                        "TableName": self._table_name,
                        "Key": {
                            "PK": _serializer.serialize(pk),
                            "SK": _serializer.serialize(self._rendition_sk(row_key)),
                        },
                        **_expected(updated_at),
                    }
                }
            )
        for row_key in deletes:
            transact.append(
                {
                    "Delete": {
                        "TableName": self._table_name,
                        "Key": {
                            "PK": _serializer.serialize(pk),
                            "SK": _serializer.serialize(self._rendition_sk(row_key)),
                        },
                    }
                }
            )
        if identity_pointer is not None:
            pointer = self._locptr_item(
                tenant_id,
                identity_pointer["provider"],
                identity_pointer["uri"],
                asset_id=asset_id,
                rep_id=identity_pointer["representation_id"],
                comp_id=identity_pointer["component_id"],
                loc_id=identity_pointer["location_id"],
                connector_id=identity_pointer.get("connector_id"),
            )
            positions[len(transact)] = "pointer"
            transact.append(
                {
                    "Put": {
                        "TableName": self._table_name,
                        "Item": self._marshal(pointer),
                        "ConditionExpression": "attribute_not_exists(PK) OR asset_id = :asset",
                        "ExpressionAttributeValues": {":asset": _serializer.serialize(asset_id)},
                    }
                }
            )
        client = self._ll_client
        try:
            client.transact_write_items(TransactItems=transact)
        except client.exceptions.TransactionCanceledException as exc:
            reasons = exc.response.get("CancellationReasons", []) or []
            for idx, reason in enumerate(reasons):
                if reason.get("Code") == "ConditionalCheckFailed":
                    raise SourceRenditionsRaced(positions.get(idx, "core")) from exc
            if any(r.get("Code") == "TransactionConflict" for r in reasons):
                raise SourceRenditionsRaced("conflict") from exc
            raise

    def advance_source_renditions(
        self,
        tenant_id: str,
        asset_id: str,
        *,
        caller: str,
        observed_at_ms: int | None,
        summary: dict,
    ) -> None:
        """Advance the summary of a snapshot that changed no row (step 7).

        Same guard as item 0 of :meth:`write_source_renditions`, so an older snapshot
        arriving later is still refused and a caller that lost ownership (or saw the
        asset trashed) cannot move ``observed_at`` forward. Raises
        :class:`SourceRenditionsRaced` (``core``) when the guard fails.
        """
        condition, names, values = self._source_renditions_guard(
            caller=caller, observed_at_ms=observed_at_ms
        )
        values[":summary"] = _serializer.serialize(_coerce(summary))
        set_expression, pointer_values = self._summary_set_clause(summary)
        values.update(pointer_values)
        client = self._ll_client
        try:
            client.update_item(
                TableName=self._table_name,
                Key={
                    "PK": _serializer.serialize(keys.asset_pk(tenant_id, asset_id)),
                    "SK": _serializer.serialize(keys.sk_meta_core()),
                },
                UpdateExpression=set_expression,
                ConditionExpression=condition,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except client.exceptions.ConditionalCheckFailedException as exc:
            raise SourceRenditionsRaced("core") from exc

    def get_asset_tree(
        self, tenant_id: str, asset_id: str, *, include_external: bool = False
    ) -> list[dict]:
        """``GetItem META#CORE`` + ``Query begins_with REP#`` + ``Query begins_with REL#``
        : the three families ``assemble_tree`` reads (plus the Originals, ``EXTLOC#``,
        only with ``include_external``: the asset read shows them, nothing else may),
                and nothing else on the partition — not the lane directory, the derived-asset
                claims (one per cut, growing with a source's life), editions, metadata versions
                or embedding sets. An asset read costs the same however much analysis the asset
                carries.

                The ``REP#`` range holds only representation META, component and location rows:
                representation versions live on the ``REPHIST`` partition, embedded metadata
                blocks on ``EMB``, and restore / placement requests and derivative slots on
                ``REPSTATE``, so no FilterExpression is needed and no row is read to be discarded.
        """
        pk = keys.asset_pk(tenant_id, asset_id)
        core = self._table.get_item(Key={"PK": pk, "SK": keys.sk_meta_core()}).get("Item")
        if core is None:
            return []
        representations = self._query_all(
            KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with("REP#"),
        )
        relationships = self._query_all(
            KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with("REL#"),
            # A producer-owned set's edges (an EDL's sources: hundreds on a long cut)
            # are listed by the relationships route, never folded into the tree.
            FilterExpression=Attr("producer").not_exists(),
        )
        external = self._external_locations(pk) if include_external else []
        return [core, *without_external(representations), *external, *relationships]

    def read_asset_partition(self, tenant_id: str, asset_id: str) -> list[dict]:
        """Every row under the asset partition, structural keys included.

        The purge works out what the asset owns OUTSIDE its own partition (derived files,
        identity pointers) from these rows before any of them is gone, so this reads all
        of them, version snapshots included. Strongly consistent: a pipeline still running
        when the asset was trashed may have written a location a moment ago, and a
        location the read misses is a file the purge never deletes.
        """
        pk = keys.asset_pk(tenant_id, asset_id)
        return self._query_all(KeyConditionExpression=Key("PK").eq(pk), ConsistentRead=True)

    def _delete_if_held_by(self, pk: str, sk: str, asset_id: str) -> dict | None:
        """Delete one index row only while it still names ``asset_id``; return what it held.

        A failed condition is not an error: the row is absent, or something else now
        holds it, and in both cases it is not this asset's to delete.
        """
        try:
            resp = self._table.delete_item(
                Key={"PK": pk, "SK": sk},
                ConditionExpression="#asset = :asset",
                ExpressionAttributeNames={"#asset": "asset_id"},
                ExpressionAttributeValues={":asset": asset_id},
                ReturnValues="ALL_OLD",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return None
            raise
        return resp.get("Attributes") or {}

    def release_location_pointers(
        self, tenant_id: str, asset_id: str, locations: Iterable[tuple[str, str]]
    ) -> list[dict]:
        """Delete the LOCPTR identity pointers that still name this asset; return them.

        A pointer lives in its own partition (``TENANT#{t}#LOCPTR#{provider}#{uri}``), so
        deleting the asset partition leaves it behind, and a pointer naming a purged asset
        makes every later registration of that location a silent no-op:
        ``find_by_location`` finds the pointer but no location row, the mint's
        ``attribute_not_exists`` guard trips on the pointer, and the conflict retry resolves
        ``no_op`` against nothing. The object could never be registered again.

        ``locations`` are ``(provider, uri)`` pairs the asset recorded. Each delete is
        conditioned on the pointer still naming THIS asset, because a merge or a later
        registration may have repointed the uri elsewhere, and a pending duplicate-review
        pointer names no asset at all; both must survive. Most pairs have no pointer at
        all (managed locations never get one), which costs one failed condition each.
        The deleted pointers are returned so the caller can find the content claims that
        were minted alongside them.
        """
        released: list[dict] = []
        for provider, uri in sorted(set(locations)):
            held = self._delete_if_held_by(
                keys.locptr_pk(tenant_id, provider, uri), keys.sk_locptr(), asset_id
            )
            if held is not None:
                released.append(held)
        return released

    def release_content_claims(
        self, tenant_id: str, asset_id: str, claims: Iterable[tuple[str, str]]
    ) -> int:
        """Delete the per-connector HASHCLAIM rows this asset still holds. Returns rows deleted.

        Like a pointer, a claim lives outside the asset partition. Left behind, it makes
        the next first-of-its-content registration in that connector lose a race against a
        dead asset, mint without a claim, and so leave that content unguarded against
        concurrent duplicates for good. ``claims`` are ``(connector_id, content_hash)``
        pairs; the same holder condition as the pointers keeps a claim that another asset
        or a pending review candidate now holds.
        """
        released = 0
        for connector_id, content_hash in sorted(set(claims)):
            held = self._delete_if_held_by(
                keys.hashclaim_pk(tenant_id, connector_id, content_hash),
                keys.sk_hashclaim(),
                asset_id,
            )
            if held is not None:
                released += 1
        return released

    def permanently_delete(self, tenant_id: str, asset_id: str) -> int:
        """Hard-delete the asset: its lanes first (each lane is its own partition, found
        through the ``LANE#`` directory — task 2.6), then the ``REPHIST``, ``EMB`` and
        ``REPSTATE`` partitions, then every row under the asset partition. Returns rows
        deleted."""
        from infra.lane_repository import LaneRepository

        lanes = LaneRepository(self._table.name)
        lanes._table_obj = self._table
        count = lanes.purge_lanes(tenant_id, asset_id, now=utc_iso())
        with self._table.batch_writer() as batch:
            for pk in (
                keys.rephist_pk(tenant_id, asset_id),
                keys.emb_pk(tenant_id, asset_id),
                keys.repstate_pk(tenant_id, asset_id),
                keys.asset_pk(tenant_id, asset_id),
            ):
                for row in self._query_all(KeyConditionExpression=Key("PK").eq(pk)):
                    if row.get("entity_type") == "asset_identifier":
                        # The pointer lives OUTSIDE the partition; without this a purged
                        # asset would keep answering identifier lookups.
                        batch.delete_item(
                            Key={
                                "PK": keys.identifier_pointer_pk(
                                    tenant_id,
                                    str(row.get("scope")),
                                    str(row.get("normalised_value")),
                                ),
                                "SK": keys.sk_identifier_pointer(asset_id),
                            }
                        )
                    batch.delete_item(Key={"PK": row["PK"], "SK": row["SK"]})
                    count += 1
        return count

    def find_cores_by_connector(self, tenant_id: str, connector_id: str) -> list[dict]:
        """Asset core rows ingested via a connector (admin/orphan path — bounded scan).

        Connector filtering is an OpenSearch facet in production; this scan backs the
        rare connector-deletion orphan sweep.
        """
        rows: list[dict] = []
        kwargs: dict = {
            "FilterExpression": Attr("entity_type").eq("asset_core")
            & Attr("tenant_id").eq(tenant_id)
            & Attr("connector_id").eq(connector_id)
        }
        while True:
            resp = self._table.scan(**kwargs)
            rows.extend(_strip_keys(i) for i in resp.get("Items", []))
            lek = resp.get("LastEvaluatedKey")
            if not lek:
                break
            kwargs["ExclusiveStartKey"] = lek
        return rows

    # ------------------------------------------------------------------
    # Asset-scope metadata versioning (META#NS#{ns}#…)
    # ------------------------------------------------------------------

    def put_meta_version(
        self,
        tenant_id: str,
        asset_id: str,
        namespace: str,
        version: dict,
        *,
        if_exists_ok: bool = False,
    ) -> None:
        """Write-once append of an immutable MetaVersion record.

        Guarded by ``attribute_not_exists(SK)`` — versions are never updated in
        place. A same-``n`` collision raises ``ValueError`` (same conflict
        contract as ``_update``) unless ``if_exists_ok`` — the lazy-migration
        re-entrancy path, where an already-materialized ``VERSION#1`` is safe to
        skip (mirror == production invariant).
        """
        try:
            self._table.put_item(
                Item=_clean(
                    {
                        **version,
                        "PK": keys.asset_pk(tenant_id, asset_id),
                        "SK": keys.sk_meta_version(namespace, int(version["version"])),
                        "entity_type": "meta_version",
                        "tenant_id": tenant_id,
                        "namespace": namespace,
                    }
                ),
                ConditionExpression="attribute_not_exists(SK)",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            if not if_exists_ok:
                raise WriteConflict(
                    f"Conflict: metadata version {namespace}#{version['version']} already exists",
                    colliding_version=int(version["version"]),
                ) from exc

    def get_meta_version(
        self, tenant_id: str, asset_id: str, namespace: str, n: int
    ) -> dict | None:
        resp = self._table.get_item(
            Key={
                "PK": keys.asset_pk(tenant_id, asset_id),
                "SK": keys.sk_meta_version(namespace, n),
            },
            ConsistentRead=True,
        )
        item = resp.get("Item")
        return _strip_keys(item) if item else None

    def list_meta_versions(self, tenant_id: str, asset_id: str, namespace: str) -> list[dict]:
        """All MetaVersion records for one namespace, ascending by version number.

        Zero-padded SKs (``VERSION#000000000010``) already sort numerically in
        the DB; the client-side sort stays as a belt-and-braces invariant.
        """
        pk = keys.asset_pk(tenant_id, asset_id)
        rows = self._query_all(
            KeyConditionExpression=Key("PK").eq(pk)
            & Key("SK").begins_with(f"META#NS#{namespace}#VERSION#"),
        )
        return sorted(rows, key=lambda r: int(r.get("version", 0)))

    def list_meta_aliases(self, tenant_id: str, asset_id: str) -> list[dict]:
        """All namespace alias rows for an asset, one Query.

        ``META#NS#`` covers both alias and version rows — SK prefix alone cannot
        distinguish ``#ALIAS`` from ``#VERSION#`` suffixes, so alias rows are
        filtered server-side by ``entity_type`` (a non-key attribute).
        """
        pk = keys.asset_pk(tenant_id, asset_id)
        rows = self._query_all(
            KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with("META#NS#"),
            FilterExpression=Attr("entity_type").eq("meta_alias"),
        )
        return [_strip_keys(r) for r in rows]

    def get_meta_alias(self, tenant_id: str, asset_id: str, namespace: str) -> dict | None:
        """Strongly-consistent point read of a namespace's alias map row."""
        resp = self._table.get_item(
            Key={
                "PK": keys.asset_pk(tenant_id, asset_id),
                "SK": keys.sk_meta_alias(namespace),
            },
            ConsistentRead=True,
        )
        item = resp.get("Item")
        return _strip_keys(item) if item else None

    def update_meta_alias(
        self, tenant_id: str, asset_id: str, namespace: str, updates: dict
    ) -> dict:
        """Atomic alias repoint (upsert — the row is created on first repoint).

        A targeted ``update_item`` SET, so untouched aliases (e.g. ``candidate``)
        survive a ``production`` repoint.
        """
        return self._update(
            keys.asset_pk(tenant_id, asset_id),
            keys.sk_meta_alias(namespace),
            {
                **updates,
                "entity_type": "meta_alias",
                "tenant_id": tenant_id,
                "namespace": namespace,
            },
            require_exists=False,
        )

    @staticmethod
    def _build_update_expr(updates: dict, prefix: str) -> dict:
        """Build a TransactWriteItems ``Update`` fragment from an updates dict.

        SET for non-None values, REMOVE for None (same shape as ``_update``).
        Names/values are namespaced by ``prefix`` so two Updates in one
        transaction never collide on placeholder ids.
        """
        set_parts: list[str] = []
        remove_parts: list[str] = []
        names: dict[str, str] = {}
        values: dict[str, object] = {}
        for idx, (key, value) in enumerate(updates.items()):
            name = f"#{prefix}{idx}"
            names[name] = key
            if value is None:
                remove_parts.append(name)
            else:
                val = f":{prefix}{idx}"
                values[val] = value
                set_parts.append(f"{name} = {val}")
        expr = ""
        if set_parts:
            expr += "SET " + ", ".join(set_parts)
        if remove_parts:
            expr += (" " if expr else "") + "REMOVE " + ", ".join(remove_parts)
        return {"expr": expr, "names": names, "values": values}

    # ------------------------------------------------------------------
    # Lifecycle commands (conditional on rev)
    # ------------------------------------------------------------------

    def apply_lifecycle(
        self,
        tenant_id: str,
        asset_id: str,
        *,
        expected_rev: int,
        updates: dict,
        hold_row: dict | None = None,
        release_hold: tuple[str, dict] | None = None,
        outbox: list | None = None,
        extra_items: list | None = None,
    ) -> dict:
        """Apply a planned lifecycle change to META#CORE, conditioned on ``rev``.

        One transaction: the core update (``updates``, with ``rev`` incremented and
        ``None`` values removed) conditioned on the asset existing and ``rev`` still
        being ``expected_rev`` (an item without ``rev`` counts as 0), plus a new hold
        history row (``hold_row``) or the release stamp on an existing one
        (``release_hold`` = ``(hold_id, stamp)``), plus one outbox row per event in
        ``outbox`` (from :meth:`record_events`), plus any ``extra_items`` (ready-made
        transaction items that must commit with the core change; the core update is
        always the first item, so only it decides :class:`RevisionConflict`).
        Returns the updated core.

        Raises:
            RevisionConflict: the asset changed since it was read, or is gone.
        """
        pk = keys.asset_pk(tenant_id, asset_id)
        core_built = {**self._build_update_expr(updates, "c"), "pk": pk}
        names = {"#rev": "rev"}
        values = {":exp": int(expected_rev), ":one": 1, ":zero": 0}
        set_rev = "#rev = if_not_exists(#rev, :zero) + :one"
        expr = core_built["expr"]
        if expr.startswith("SET "):
            expr = f"SET {set_rev}, " + expr[4:]
        elif expr:
            expr = f"SET {set_rev} " + expr
        else:
            expr = f"SET {set_rev}"
        core_built["expr"] = expr
        condition = (
            "attribute_exists(PK) AND "
            "((attribute_not_exists(#rev) AND :exp = :zero) OR #rev = :exp)"
        )
        items = [
            self._transact_update_item(
                keys.sk_meta_core(),
                core_built,
                condition=condition,
                cond_names=names,
                cond_values=values,
            )
        ]
        if hold_row is not None:
            item = _clean(
                {
                    **hold_row,
                    "PK": pk,
                    "SK": keys.sk_hold(hold_row["hold_id"]),
                    "entity_type": "asset_hold",
                    "tenant_id": tenant_id,
                    "asset_id": asset_id,
                }
            )
            items.append(
                {
                    "Put": {
                        "TableName": self._table.name,
                        "Item": {k: _serializer.serialize(v) for k, v in item.items()},
                        "ConditionExpression": "attribute_not_exists(SK)",
                    }
                }
            )
        if release_hold is not None:
            hold_id, stamp = release_hold
            built = {**self._build_update_expr(stamp, "h"), "pk": pk}
            items.append(
                self._transact_update_item(
                    keys.sk_hold(hold_id), built, condition="attribute_exists(SK)"
                )
            )
        items.extend(extra_items or [])
        items.extend(self._outbox_puts(outbox))
        try:
            self._ll_client.transact_write_items(TransactItems=items)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "TransactionCanceledException":
                codes = self._cancellation_codes(exc)
                if codes and codes[0] == "ConditionalCheckFailed":
                    raise RevisionConflict(asset_id, int(expected_rev)) from exc
            raise
        core = self.find_meta_core(tenant_id, asset_id)
        if core is None:  # pragma: no cover - deleted between write and read
            raise RevisionConflict(asset_id, int(expected_rev))
        return core

    def record_events(self, events: list) -> list:
        """Envelope events now, for ``apply_lifecycle(outbox=...)`` and ``publish_committed``.

        Each event's ``event_id`` is fixed here, so the copy the writer publishes after
        the commit and any copy the outbox sweeper publishes later are one event.
        """
        return [outbox_lib.entry_for(event) for event in events or []]

    def _outbox_puts(self, entries: list | None) -> list[dict]:
        """The outbox rows for ``entries``, in the domain write's own transaction.

        No outbox table configured (a local run or a test double) records nothing:
        the writer still publishes after the commit, as before the outbox existed. The
        deployed functions always carry ``OUTBOX_TABLE_NAME`` (pinned by an infra test).
        """
        name = outbox_lib.outbox_table_name()
        if not entries or not name:
            return []
        return [entry.transact_put(name) for entry in entries]

    def next_doc_seq(self, tenant_id: str, asset_id: str) -> int:
        """Atomically allocate the asset's next search projection sequence.

        Every full (re)index allocates one BEFORE it reads the source, and writes the
        document with that value as its OpenSearch external version, so a rebuild that
        read older state can never overwrite a newer one.
        """
        resp = self._table.update_item(
            Key={"PK": keys.asset_pk(tenant_id, asset_id), "SK": keys.sk_seq()},
            UpdateExpression="SET #s = if_not_exists(#s, :zero) + :one, entity_type = :et",
            ExpressionAttributeNames={"#s": "doc_seq"},
            ExpressionAttributeValues={":zero": 0, ":one": 1, ":et": "asset_seq"},
            ReturnValues="UPDATED_NEW",
        )
        return int(resp["Attributes"]["doc_seq"])

    def discard_doc_seq(self, tenant_id: str, asset_id: str) -> None:
        """Delete the asset's SEQ row, whatever it holds.

        For an index event that names an asset with no rows (purged or erased). Every
        event allocates before it reads, so overlapping events for an erased asset leave
        a row at 1, 2, 3 and so on; only the asset's absence matters, never the value.
        The asset cannot come back, so there is no counter to protect.
        """
        self._table.delete_item(Key={"PK": keys.asset_pk(tenant_id, asset_id), "SK": keys.sk_seq()})

    def tenant_erasing(self, tenant_id: str) -> bool:
        """Whether the assets erasure worker has begun erasing this tenant (one GetItem).

        The marker is written before the first delete and removed after the last, when the
        tenant's rows are gone too. A caller that finds no marker and then reads the rows
        therefore sees either a running erasure or no rows, never rows with no erasure.
        """
        item = self._table.get_item(Key=keys.tenant_erasing_key(tenant_id), ConsistentRead=True)
        return bool(item.get("Item"))

    def current_doc_seq(self, tenant_id: str, asset_id: str) -> int | None:
        """The asset's last allocated search sequence, or None before the first index."""
        item = self._table.get_item(
            Key={"PK": keys.asset_pk(tenant_id, asset_id), "SK": keys.sk_seq()},
            ConsistentRead=True,
        ).get("Item")
        return int(item["doc_seq"]) if item and item.get("doc_seq") is not None else None

    def list_holds(self, tenant_id: str, asset_id: str) -> list[dict]:
        """Every hold history row of an asset (active and released), strongly read."""
        return [
            _strip_keys(item)
            for item in self._query_all(
                KeyConditionExpression=Key("PK").eq(keys.asset_pk(tenant_id, asset_id))
                & Key("SK").begins_with(keys.sk_hold_prefix()),
                ConsistentRead=True,
            )
        ]

    # ------------------------------------------------------------------
    # Namespace mirror + alias moves (conditional; no whole-map rewrites)
    # ------------------------------------------------------------------
    # The META#CORE ``metadata`` attribute is a map of namespace → production
    # value. It is only ever written one namespace at a time, through a nested
    # path (``metadata.#ns``), so two writers on different namespaces cannot
    # revert each other. Alias moves are conditioned on the version they replace,
    # so ``latest``/``production``/``candidate`` never move backwards and a
    # promote cannot clear a candidate written after it read the alias.

    def _transact_update_item(
        self,
        sk: str,
        built: dict,
        *,
        condition: str | None = None,
        cond_names=None,
        cond_values=None,
    ) -> dict:
        pk = built.get("pk")
        names = {**built["names"], **(cond_names or {})}
        values = {**built["values"], **(cond_values or {})}
        item: dict = {
            "TableName": self._table.name,
            "Key": {"PK": _serializer.serialize(pk), "SK": _serializer.serialize(sk)},
            "UpdateExpression": built["expr"],
            "ExpressionAttributeNames": names,
        }
        if values:
            item["ExpressionAttributeValues"] = {
                k: _serializer.serialize(_coerce(v)) for k, v in values.items()
            }
        if condition:
            item["ConditionExpression"] = condition
        return {"Update": item}

    @staticmethod
    def _mirror_update_expr(mirror: dict, core_updates: dict, prefix: str = "c") -> dict:
        """SET ``metadata.#ns = :v`` per namespace plus top-level core updates.

        ``core_updates`` follows ``_build_update_expr`` (None removes the
        attribute) and must not name ``metadata`` itself: the map is never
        replaced wholesale.
        """
        if "metadata" in core_updates:
            raise ValueError("core_updates must not replace the metadata map")
        set_parts: list[str] = []
        remove_parts: list[str] = []
        names: dict[str, str] = {}
        values: dict[str, object] = {}
        for idx, (key, value) in enumerate(core_updates.items()):
            name = f"#{prefix}{idx}"
            names[name] = key
            if value is None:
                remove_parts.append(name)
            else:
                values[f":{prefix}{idx}"] = value
                set_parts.append(f"{name} = :{prefix}{idx}")
        if mirror:
            names["#md"] = "metadata"
            for idx, (namespace, value) in enumerate(mirror.items()):
                names[f"#{prefix}ns{idx}"] = namespace
                values[f":{prefix}nv{idx}"] = value
                set_parts.append(f"#md.#{prefix}ns{idx} = :{prefix}nv{idx}")
        clauses = []
        if set_parts:
            clauses.append("SET " + ", ".join(set_parts))
        if remove_parts:
            clauses.append("REMOVE " + ", ".join(remove_parts))
        return {"expr": " ".join(clauses), "names": names, "values": values}

    def _ensure_metadata_map(self, tenant_id: str, asset_id: str) -> None:
        """Create an empty ``metadata`` map on META#CORE if it has none.

        A nested ``metadata.#ns`` path needs the map to exist. The map is never
        removed once created, so this runs at most once per asset; a concurrent
        creator makes the condition fail, which is the outcome either way.
        """
        try:
            self._table.update_item(
                Key={"PK": keys.asset_pk(tenant_id, asset_id), "SK": keys.sk_meta_core()},
                UpdateExpression="SET #md = :empty",
                ConditionExpression="attribute_exists(PK) AND attribute_not_exists(#md)",
                ExpressionAttributeNames={"#md": "metadata"},
                ExpressionAttributeValues={":empty": {}},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise

    def apply_collection_item(
        self, tenant_id: str, asset_id: str, key: str, entry: dict[str, Any]
    ) -> bool:
        """Record one collection item on the asset's ``META#CORE`` (last-writer-wins).

        ``entry`` is ``{"c": collection_id, "v": itemVersion, "p": present}`` under
        ``key`` (``shared_utilities.collection_membership``). It is written only when the
        asset has no entry for ``key`` yet or the stored version is lower, so a redelivered or
        out-of-order event changes nothing. Returns whether the row changed. ``False`` also
        covers an asset that no longer exists, which has nothing to project.

        One conditional ``UpdateItem`` on one map path: concurrent events for different items
        of the same asset never overwrite one another.
        """
        kwargs = {
            "Key": {"PK": keys.asset_pk(tenant_id, asset_id), "SK": keys.sk_meta_core()},
            "UpdateExpression": "SET #ci.#k = :e",
            "ConditionExpression": (
                "attribute_exists(PK) AND (attribute_not_exists(#ci.#k) OR #ci.#k.#v < :v)"
            ),
            "ExpressionAttributeNames": {
                "#ci": ITEMS_ATTRIBUTE,
                "#k": key,
                "#v": "v",
            },
            "ExpressionAttributeValues": {":e": entry, ":v": entry["v"]},
        }
        for attempt in range(2):
            try:
                self._table.update_item(**kwargs)
                return True
            except ClientError as exc:
                code = exc.response["Error"]["Code"]
                if code == "ConditionalCheckFailedException":
                    return False
                if attempt == 0 and self._missing_metadata_map(exc, None):
                    self._ensure_collection_items_map(tenant_id, asset_id)
                    continue
                raise
        raise AssertionError("unreachable")  # pragma: no cover

    def _ensure_collection_items_map(self, tenant_id: str, asset_id: str) -> None:
        """Create the empty ``collection_items`` map on META#CORE when it has none.

        A nested path needs the map to exist. It is never removed once created, so this runs
        at most once per asset, and a concurrent creator making the condition fail is the
        outcome either way.
        """
        try:
            self._table.update_item(
                Key={"PK": keys.asset_pk(tenant_id, asset_id), "SK": keys.sk_meta_core()},
                UpdateExpression="SET #ci = :empty",
                ConditionExpression="attribute_exists(PK) AND attribute_not_exists(#ci)",
                ExpressionAttributeNames={"#ci": ITEMS_ATTRIBUTE},
                ExpressionAttributeValues={":empty": {}},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise

    @staticmethod
    def _cancellation_codes(exc: ClientError) -> list[str]:
        reasons = exc.response.get("CancellationReasons") or []
        return [str((r or {}).get("Code") or "None") for r in reasons]

    @classmethod
    def _missing_metadata_map(cls, exc: ClientError, core_index: int | None) -> bool:
        """Whether a write failed only because META#CORE has no ``metadata`` map yet.

        DynamoDB reports an invalid nested path inside a transaction as a
        cancellation reason (``ValidationError``) on that item; a plain update,
        and some emulators, report a top-level ``ValidationException`` instead.
        """
        error = exc.response.get("Error", {})
        if error.get("Code") == "ValidationException":
            return "document path" in str(error.get("Message", ""))
        if error.get("Code") == "TransactionCanceledException" and core_index is not None:
            codes = cls._cancellation_codes(exc)
            return len(codes) > core_index and codes[core_index] == "ValidationError"
        return False

    def set_meta_mirror(
        self,
        tenant_id: str,
        asset_id: str,
        mirror: dict,
        core_updates: dict | None = None,
    ) -> dict:
        """Write namespace values into the META#CORE mirror, one path each.

        Used for non-versioned namespaces, which have no alias. Returns the
        updated core. Raises :class:`WriteConflict` when the asset is gone.
        """
        built = self._mirror_update_expr(mirror, core_updates or {}, prefix="c")
        kwargs = {
            "Key": {"PK": keys.asset_pk(tenant_id, asset_id), "SK": keys.sk_meta_core()},
            "UpdateExpression": built["expr"],
            "ConditionExpression": "attribute_exists(PK)",
            "ExpressionAttributeNames": built["names"],
            "ReturnValues": "ALL_NEW",
        }
        if built["values"]:
            kwargs["ExpressionAttributeValues"] = {
                k: _coerce(v) for k, v in built["values"].items()
            }
        for attempt in range(2):
            try:
                return _strip_keys(self._table.update_item(**kwargs)["Attributes"])
            except ClientError as exc:
                code = exc.response["Error"]["Code"]
                if code == "ConditionalCheckFailedException":
                    raise WriteConflict("Conflict: asset was modified by another request") from exc
                if mirror and attempt == 0 and self._missing_metadata_map(exc, None):
                    self._ensure_metadata_map(tenant_id, asset_id)
                    continue
                raise
        raise AssertionError("unreachable")  # pragma: no cover

    def advance_meta_alias(
        self,
        tenant_id: str,
        asset_id: str,
        namespace: str,
        *,
        version: int,
        slot: str,
        updated_at: str,
        mirror_value=None,
        core_updates: dict | None = None,
        expected_production: int | None = None,
    ) -> str:
        """Point ``slot`` (and ``latest``) at a newly written version, never backwards.

        One transaction moves the alias and, when ``slot`` is ``production`` and
        ``mirror_value`` is given, the namespace's mirror value. Returns:

        * ``"advanced"`` — slot and ``latest`` now name ``version``;
        * ``"slot_only"`` — a newer version already moved ``latest``; the slot
          still advanced because it held an older version;
        * ``"superseded"`` — the slot already names a newer version; nothing
          moved and the mirror is untouched. The version stays in history.

        With ``expected_production`` (production slot only) the move also requires
        production to still name that version (0 = no production yet), and
        :class:`MetaAliasMoved` is raised instead of falling back or superseding.

        Raises :class:`WriteConflict` if the asset itself is gone.
        """
        if slot not in ("production", "candidate"):
            raise ValueError(f"unknown alias slot {slot!r}")
        pk = keys.asset_pk(tenant_id, asset_id)
        n = int(version)

        def _alias_item(with_latest: bool) -> dict:
            updates = {
                slot: n,
                "updated_at": updated_at,
                "entity_type": "meta_alias",
                "tenant_id": tenant_id,
                "namespace": namespace,
            }
            if with_latest:
                updates["latest"] = n
            built = {**self._build_update_expr(updates, "a"), "pk": pk}
            guard = "#g" if not with_latest else "#gl"
            cond_names = {guard: "latest" if with_latest else slot}
            cond_values: dict = {":gn": n}
            condition = f"attribute_not_exists({guard}) OR {guard} < :gn"
            if expected_production is not None:
                cond_names["#ep"] = "production"
                if int(expected_production) == 0:
                    expected = "attribute_not_exists(#ep)"
                else:
                    expected = "#ep = :ep"
                    cond_values[":ep"] = int(expected_production)
                condition = f"({condition}) AND {expected}"
            return self._transact_update_item(
                keys.sk_meta_alias(namespace),
                built,
                condition=condition,
                cond_names=cond_names,
                cond_values=cond_values,
            )

        items_core = None
        if slot == "production" and mirror_value is not None:
            built_core = {
                **self._mirror_update_expr({namespace: mirror_value}, core_updates or {}, "c"),
                "pk": pk,
            }
            items_core = self._transact_update_item(
                keys.sk_meta_core(), built_core, condition="attribute_exists(PK)"
            )

        ensured = False
        for with_latest in (True, False):
            while True:
                items = [_alias_item(with_latest)] + ([items_core] if items_core else [])
                try:
                    self._ll_client.transact_write_items(TransactItems=items)
                    return "advanced" if with_latest else "slot_only"
                except ClientError as exc:
                    if items_core and not ensured and self._missing_metadata_map(exc, 1):
                        self._ensure_metadata_map(tenant_id, asset_id)
                        ensured = True
                        continue
                    if exc.response["Error"]["Code"] != "TransactionCanceledException":
                        raise
                    codes = self._cancellation_codes(exc)
                    core_code = codes[1] if len(codes) > 1 else "None"
                    if core_code == "ConditionalCheckFailed":
                        raise WriteConflict(
                            "Conflict: asset was modified by another request"
                        ) from exc
                    if codes and codes[0] == "ConditionalCheckFailed":
                        if expected_production is not None and not with_latest:
                            raise MetaAliasMoved(
                                "Conflict: production moved since it was read"
                            ) from exc
                        break  # this alias guard lost; try the next, weaker one
                    raise
        return "superseded"

    def repoint_alias_and_mirror(
        self,
        tenant_id: str,
        asset_id: str,
        namespace: str,
        *,
        alias_updates: dict,
        core_updates: dict,
        mirror_value=None,
        expected_production: int | None = None,
        expected_candidate: int | None = None,
    ) -> None:
        """Atomically repoint the ``production`` alias AND the META#CORE mirror.

        Dual-home invariant: promote/rollback must move the alias and
        the mirror in ONE ``TransactWriteItems`` so no reader ever observes the
        alias moved without the mirror following (or vice versa).

        The alias move is conditioned on what the caller read: ``production``
        still equals ``expected_production`` (absent when None), and, when the
        promote clears the candidate, ``candidate`` still equals
        ``expected_candidate``. A concurrent promote, rollback or new candidate
        makes it a :class:`WriteConflict` (409, retryable) instead of a silent
        overwrite. ``mirror_value`` is written to ``metadata.<namespace>`` only;
        ``core_updates`` must not replace the whole map.
        """
        pk = keys.asset_pk(tenant_id, asset_id)
        alias_full = {
            **alias_updates,
            "entity_type": "meta_alias",
            "tenant_id": tenant_id,
            "namespace": namespace,
        }
        alias_built = {**self._build_update_expr(alias_full, "a"), "pk": pk}
        cond_names = {"#ep": "production"}
        cond_values: dict = {}
        if expected_production is None:
            condition = "attribute_not_exists(#ep)"
        else:
            condition = "#ep = :ep"
            cond_values[":ep"] = int(expected_production)
        if expected_candidate is not None:
            cond_names["#ec"] = "candidate"
            cond_values[":ec"] = int(expected_candidate)
            condition = f"({condition}) AND #ec = :ec"
        mirror = {namespace: mirror_value} if mirror_value is not None else {}
        core_built = {**self._mirror_update_expr(mirror, core_updates, "c"), "pk": pk}
        items = [
            self._transact_update_item(
                keys.sk_meta_alias(namespace),
                alias_built,
                condition=condition,
                cond_names=cond_names,
                cond_values=cond_values,
            ),
            self._transact_update_item(
                keys.sk_meta_core(), core_built, condition="attribute_exists(PK)"
            ),
        ]
        for attempt in range(2):
            try:
                self._ll_client.transact_write_items(TransactItems=items)
                return
            except ClientError as exc:
                if mirror and attempt == 0 and self._missing_metadata_map(exc, 1):
                    self._ensure_metadata_map(tenant_id, asset_id)
                    continue
                if exc.response["Error"]["Code"] != "TransactionCanceledException":
                    raise
                codes = self._cancellation_codes(exc)
                if "ConditionalCheckFailed" in codes:
                    raise WriteConflict(
                        f"Conflict: the {namespace} aliases changed while this request ran; retry"
                    ) from exc
                raise

    # ------------------------------------------------------------------
    # Embedded standards blocks: the EMB partition, {rep}#{version}#{standard}[#P{part}]
    # ------------------------------------------------------------------

    def replace_embedded_block(
        self,
        tenant_id: str,
        asset_id: str,
        rep_id: str,
        version_id: str,
        meta: dict,
        parts: list[dict],
        *,
        named: dict | None = None,
        block_versions: dict | None = None,
    ) -> None:
        """Persist one standard's block, replacing any earlier run of it.

        Part rows first, the META row last (the commit marker), then the part rows an earlier
        run left beyond the new count are deleted. A failed part write raises before the META
        put, so the previous META stays; a reader never sees a META whose parts are missing.

        ``named`` (``{namespace: {field: value}}``) and ``block_versions``
        (``{namespace: "M.m.p"}``) ride on the META row beside the counts: they are the named
        fields drawn from this standard's tags, and the block version each was checked against.
        """
        pk = keys.emb_pk(tenant_id, asset_id)
        standard = meta["standard"]
        for part in parts:
            self._table.put_item(
                Item=_clean(
                    {
                        **part,
                        "PK": pk,
                        "SK": keys.sk_emb_part(rep_id, version_id, standard, int(part["part"])),
                        "entity_type": "embedded_block_part",
                        "tenant_id": tenant_id,
                        "representation_id": rep_id,
                    }
                )
            )
        meta_item = {
            **meta,
            "PK": pk,
            "SK": keys.sk_emb_block(rep_id, version_id, standard),
            "entity_type": "embedded_block",
            "tenant_id": tenant_id,
            "representation_id": rep_id,
        }
        if named:
            meta_item["named"] = named
        if block_versions:
            meta_item["block_versions"] = block_versions
        self._table.put_item(Item=_clean(meta_item))
        self._delete_stale_embedded_parts(pk, rep_id, version_id, standard, keep=len(parts))

    def _delete_stale_embedded_parts(
        self, pk: str, rep_id: str, version_id: str, standard: str, *, keep: int
    ) -> None:
        """Delete the ``#P{n}`` rows of a block with ``n >= keep``."""
        rows = self._query_all(
            KeyConditionExpression=Key("PK").eq(pk)
            & Key("SK").begins_with(keys.sk_emb_part_prefix(rep_id, version_id, standard)),
        )
        stale = [r for r in rows if int(r.get("part", 0)) >= keep]
        if not stale:
            return
        with self._table.batch_writer() as batch:
            for row in stale:
                batch.delete_item(Key={"PK": row["PK"], "SK": row["SK"]})

    def copy_embedded_blocks(
        self,
        tenant_id: str,
        source_asset_id: str,
        source_rep_id: str,
        source_version_id: str,
        target_asset_id: str,
        target_rep_id: str,
        target_version_id: str,
    ) -> int:
        """Copy every standard block of one file version to another file version.

        Used by link-as-version: the source asset's rows die with it, so the target's new
        version takes a copy first. Parts are copied as stored (no re-chunking) and the META
        row last. Returns the number of blocks copied.
        """
        source_pk = keys.emb_pk(tenant_id, source_asset_id)
        copied = 0
        for meta in self.list_embedded_block_metas(
            tenant_id, source_asset_id, source_rep_id, source_version_id
        ):
            standard = str(meta["standard"])
            part_rows = self._query_all(
                KeyConditionExpression=Key("PK").eq(source_pk)
                & Key("SK").begins_with(
                    keys.sk_emb_part_prefix(source_rep_id, source_version_id, standard)
                ),
            )
            parts = []
            for row in part_rows:
                part = _strip_keys(row)
                part.pop("representation_id", None)
                part.pop("entity_type", None)
                part.pop("tenant_id", None)
                parts.append(part)
            meta_row = {
                k: v
                for k, v in meta.items()
                if k
                not in ("representation_id", "entity_type", "tenant_id", "named", "block_versions")
            }
            self.replace_embedded_block(
                tenant_id,
                target_asset_id,
                target_rep_id,
                target_version_id,
                meta_row,
                sorted(parts, key=lambda r: int(r.get("part", 0))),
                named=dict(meta["named"]) if meta.get("named") else None,
                block_versions=dict(meta["block_versions"]) if meta.get("block_versions") else None,
            )
            copied += 1
        return copied

    def get_embedded_pinset_overrides(self, tenant_id: str) -> dict | None:
        """The tenant's ★ pin-set overrides ``{standard: [paths]}``, or None.

        Stored verbatim (override contents are USER paths — never case-
        converted) under the reserved config partition.
        """
        resp = self._table.get_item(
            Key={
                "PK": keys.asset_pk(tenant_id, keys.EMBEDDED_CONFIG_ASSET_ID),
                "SK": keys.sk_embedded_pinsets(),
            },
            ConsistentRead=True,
        )
        item = resp.get("Item")
        return dict(item.get("overrides") or {}) if item else None

    def put_embedded_pinset_overrides(self, tenant_id: str, overrides: dict) -> None:
        """Write the tenant's pin-set overrides (admin tooling / tests; no API route)."""
        self._put(
            {
                "PK": keys.asset_pk(tenant_id, keys.EMBEDDED_CONFIG_ASSET_ID),
                "SK": keys.sk_embedded_pinsets(),
                "entity_type": "embedded_pinset_config",
                "tenant_id": tenant_id,
                "overrides": overrides,
            }
        )

    # ------------------------------------------------------------------
    # EmbeddingSet provenance
    # ------------------------------------------------------------------

    def put_embedding_set(self, tenant_id: str, embedding_set: dict) -> None:
        """Create — or deterministically supersede — an EmbeddingSet record.

        Identity is deterministic (same source + model + sampling ⇒ same
        ``embedding_set_id``), so a re-run's put resets the SAME row to
        ``pending`` rather than minting a parallel set. The single-readiness
        rule applies per run: :meth:`finalize_embedding_set` transitions the
        row exactly once until the next supersede.
        """
        asset_id = str(embedding_set["asset_id"])
        self._put(
            {
                **embedding_set,
                "PK": keys.asset_pk(tenant_id, asset_id),
                "SK": keys.sk_embedding_set(str(embedding_set["embedding_set_id"])),
                "entity_type": "embedding_set",
                "tenant_id": tenant_id,
            }
        )

    def get_embedding_set(
        self, tenant_id: str, asset_id: str, embedding_set_id: str
    ) -> dict | None:
        resp = self._table.get_item(
            Key={
                "PK": keys.asset_pk(tenant_id, asset_id),
                "SK": keys.sk_embedding_set(embedding_set_id),
            },
            ConsistentRead=True,
        )
        item = resp.get("Item")
        return _strip_keys(item) if item else None

    def list_embedding_sets(self, tenant_id: str, asset_id: str) -> list[dict]:
        """Every EmbeddingSet on the asset, newest first by created_at."""
        rows = self._query_all(
            KeyConditionExpression=Key("PK").eq(keys.asset_pk(tenant_id, asset_id))
            & Key("SK").begins_with("EMBSET#"),
        )
        return sorted(
            (_strip_keys(r) for r in rows),
            key=lambda r: str(r.get("created_at") or ""),
            reverse=True,
        )

    def finalize_embedding_set(
        self,
        tenant_id: str,
        asset_id: str,
        embedding_set_id: str,
        *,
        status: str,
        vector_count: int,
        finalized_at: str,
        failure_reason: str = "",
        provenance: dict | None = None,
    ) -> bool:
        """The single readiness transition, enforced at the store.

        Conditional on ``status = pending`` so readiness is written exactly
        once — a duplicate finalize (retry, redriven finalizer) returns
        ``False`` instead of rewriting the verdict.
        """
        try:
            self._table.update_item(
                Key={
                    "PK": keys.asset_pk(tenant_id, asset_id),
                    "SK": keys.sk_embedding_set(embedding_set_id),
                },
                UpdateExpression=(
                    "SET #s = :s, vector_count = :vc, updated_at = :at, "
                    "ready_at = :ra, failure_reason = :fr"
                    + (", provenance = :prov" if provenance else "")
                ),
                ConditionExpression="#s = :pending",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":s": status,
                    ":vc": int(vector_count),
                    ":at": finalized_at,
                    ":ra": finalized_at if status == "ready" else "",
                    ":fr": failure_reason,
                    ":pending": "pending",
                    **({":prov": _coerce(provenance)} if provenance else {}),
                },
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def list_embedded_block_metas(
        self, tenant_id: str, asset_id: str, rep_id: str, version_id: str
    ) -> list[dict]:
        """Block META rows only for (rep, version_id) — counts without parts RCU.

        Reads the ``EMB`` partition; the ``entity_type`` filter drops the
        ``#P{part}`` rows that share the ``{rep}#{version_id}#`` prefix.
        """
        rows = self._query_all(
            KeyConditionExpression=Key("PK").eq(keys.emb_pk(tenant_id, asset_id))
            & Key("SK").begins_with(keys.sk_emb_version_prefix(rep_id, version_id)),
            FilterExpression=Attr("entity_type").eq("embedded_block"),
        )
        return sorted((_strip_keys(r) for r in rows), key=lambda r: str(r.get("standard") or ""))

    def get_embedded_block(
        self, tenant_id: str, asset_id: str, rep_id: str, version_id: str, standard: str
    ) -> dict | None:
        """One standard's block with its field index reassembled from parts.

        Parts reassemble by the numeric ``part`` attribute — never SK order
        (``P10`` sorts before ``P2`` lexically). Missing meta = block absent.
        """
        pk = keys.emb_pk(tenant_id, asset_id)
        resp = self._table.get_item(
            Key={"PK": pk, "SK": keys.sk_emb_block(rep_id, version_id, standard)},
            ConsistentRead=True,
        )
        meta = resp.get("Item")
        if not meta:
            return None
        part_rows = self._query_all(
            KeyConditionExpression=Key("PK").eq(pk)
            & Key("SK").begins_with(keys.sk_emb_part_prefix(rep_id, version_id, standard)),
        )
        ordered = sorted(part_rows, key=lambda r: int(r.get("part", 0)))
        fields: list[dict] = []
        for row in ordered:
            fields.extend(row.get("fields") or [])
        block = _strip_keys(meta)
        block["fields"] = fields
        return block

    @staticmethod
    def _encode_page_cursor(last_key: dict) -> str:
        """An opaque page cursor over a DynamoDB ``LastEvaluatedKey``."""
        import base64
        import json as json_mod

        return base64.urlsafe_b64encode(json_mod.dumps(last_key).encode()).decode()

    @staticmethod
    def _decode_page_cursor(cursor: str) -> dict:
        import base64
        import json as json_mod

        return json_mod.loads(base64.urlsafe_b64decode(cursor.encode()).decode())

    # ------------------------------------------------------------------
    # Namespace eligibility (the search indexer's gate; tenant and system partitions)
    # ------------------------------------------------------------------

    def put_namespace_eligibility(self, tenant_id: str, entry: dict) -> bool:
        """Upsert one namespace's eligibility row. Returns False when stale.

        Last-writer-wins on ``revision``, enforced by a condition expression rather
        than a read-then-write: EventBridge is at-least-once AND unordered, so two
        publishes of one schema can arrive backwards and a read-compare would race.
        Rejecting the older write in DynamoDB is the only ordering that holds.
        """
        namespace = str(entry.get("namespace") or "")
        if not namespace:
            raise ValueError("namespace eligibility entry needs a namespace")
        item = {
            **entry,
            "PK": keys.namespace_eligibility_pk(tenant_id),
            "SK": keys.sk_namespace_eligibility(namespace),
            "tenant_id": tenant_id,
            "entity_type": "NAMESPACE_ELIGIBILITY",
        }
        try:
            self._table.put_item(
                Item=item,
                ConditionExpression=(
                    "attribute_not_exists(PK) OR attribute_not_exists(#rev) OR #rev <= :rev"
                ),
                ExpressionAttributeNames={"#rev": "revision"},
                ExpressionAttributeValues={":rev": int(entry.get("revision") or 0)},
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def set_namespace_loose_blob_index(
        self, tenant_id: str, namespace: str, *, enabled: bool, revision: int
    ) -> bool:
        """Move one namespace row's loose-blob switch, ordered on ``revision``.

        ``revision`` is the block's ``publish_seq`` after the settings change. The update needs
        the row to exist (a publish writes it) and a revision at or above the stored one, so a
        redelivered older settings event loses and a publish that has not arrived yet raises,
        which redelivers the event until it has. Returns ``False`` when the event was stale.
        """
        try:
            self._table.update_item(
                Key={
                    "PK": keys.namespace_eligibility_pk(tenant_id),
                    "SK": keys.sk_namespace_eligibility(namespace),
                },
                UpdateExpression="SET loose_blob_index = :on, #rev = :rev",
                ConditionExpression="attribute_exists(PK) AND #rev <= :rev",
                ExpressionAttributeNames={"#rev": "revision"},
                ExpressionAttributeValues={":on": bool(enabled), ":rev": int(revision)},
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            row = self._table.get_item(
                Key={
                    "PK": keys.namespace_eligibility_pk(tenant_id),
                    "SK": keys.sk_namespace_eligibility(namespace),
                },
                ConsistentRead=True,
            ).get("Item")
            if row is None:
                raise
            return False
        return True

    def list_namespace_eligibility(self, tenant_id: str) -> list[dict]:
        """Every namespace eligibility row visible to the tenant — SYSTEM lanes included.

        Read in full rather than per-namespace because the indexer asks about several
        lanes per asset (``reindex_asset`` loops the whole alias map), and the
        projection is a handful of small rows.

        **TWO partitions, merged, and that is what makes the platform's own segment lanes
        indexable at all.** The shipped lanes are declared ONCE and project into
        ``TENANT#SYSTEM#NSELIGIBILITY``, for two independent reasons that arrive by
        different paths: a seeded (``origin == "system"``) V1 schema emits its lifecycle
        events under the ``SYSTEM`` sentinel rather than the acting admin's (see
        ``schema/api/permissions.read_tenant_for_record``), and the V2 catalog seeder
        announces every published major under the same sentinel because the mapping
        fan-out consumes that event and fans out per tenant — a tenant-scoped
        announcement would apply the platform's mapping to exactly one projection.

        Reading only the caller's partition therefore found NOTHING, and an absent lane is
        the one state this projection refuses to guess about: the indexer raises
        ``NamespaceEligibilityUnknown``. So the platform's lanes were announced, projected
        and invisible, and no segment was ever indexed for any tenant. Verified live from
        both directions — eight V2-announced rows under SYSTEM and zero under ``default``,
        and every V1 lane refused by the indexer as unknown.

        The tenant's own row WINS on conflict, matching the schema catalog's rule: a tenant
        that registers its own lane at a name the platform also ships is describing its own
        data and answers for it, and the platform answers for everything else.

        Merged on ``namespace`` rather than on the raw ``SK`` because the namespace is what
        shadowing MEANS here. The two are 1:1 today, so this is not a behaviour change — it
        is refusing to make a semantic rule depend on a key-format coincidence.
        """
        system_rows = self._query_all(
            KeyConditionExpression=Key("PK").eq(keys.namespace_eligibility_pk(SYSTEM_TENANT)),
        )
        own_rows = (
            self._query_all(
                KeyConditionExpression=Key("PK").eq(keys.namespace_eligibility_pk(tenant_id)),
            )
            if tenant_id != SYSTEM_TENANT
            else []
        )
        merged: dict[str, dict] = {}
        for row in (*system_rows, *own_rows):  # own last so it wins
            stripped = _strip_keys(row)
            key = str(stripped.get("namespace") or "")
            if key:
                merged[key] = stripped
        return list(merged.values())

    def delete_namespace_eligibility(self, tenant_id: str, namespace: str) -> None:
        """Forget a namespace — used when the registry withdraws a lane."""
        self._table.delete_item(
            Key={
                "PK": keys.namespace_eligibility_pk(tenant_id),
                "SK": keys.sk_namespace_eligibility(namespace),
            }
        )

    # ------------------------------------------------------------------
    # Representations
    # ------------------------------------------------------------------

    def put_representation(self, tenant_id: str, asset_id: str, rep: dict) -> None:
        self._put(
            {
                **rep,
                "PK": keys.asset_pk(tenant_id, asset_id),
                "SK": keys.sk_representation(rep["representation_id"]),
                "entity_type": "representation",
                "tenant_id": tenant_id,
            }
        )

    def get_representation(self, tenant_id: str, asset_id: str, rep_id: str) -> dict | None:
        resp = self._table.get_item(
            Key={"PK": keys.asset_pk(tenant_id, asset_id), "SK": keys.sk_representation(rep_id)},
            ConsistentRead=True,
        )
        item = resp.get("Item")
        return _strip_keys(item) if item else None

    def update_representation(
        self, tenant_id: str, asset_id: str, rep_id: str, updates: dict
    ) -> dict:
        return self._update(
            keys.asset_pk(tenant_id, asset_id), keys.sk_representation(rep_id), updates
        )

    def list_representations(self, tenant_id: str, asset_id: str) -> list[dict]:
        """All representation META rows for an asset (resolver candidate set)."""
        pk = keys.asset_pk(tenant_id, asset_id)
        return self._query_all(
            KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with("REP#"),
            FilterExpression=Attr("entity_type").eq("representation"),
        )

    def delete_representation_rows(
        self, tenant_id: str, asset_id: str, rep_id: str, *, keep_meta: bool = False
    ) -> int:
        """Delete every row of ONE representation: META, versions, components, locations,
        embedded blocks and its request / slot rows.

        For discarding a representation that a failed registration half-wrote, and (with
        ``keep_meta``) for a removal, whose own transaction deletes META last
        (:meth:`representation_meta_delete`). The trailing ``#`` keeps ``rep-1`` from
        matching ``rep-10``. Returns the rows deleted.
        """
        rows: list[dict] = []
        for pk, prefix in (
            (keys.asset_pk(tenant_id, asset_id), f"REP#{rep_id}#"),
            (
                keys.asset_pk(tenant_id, asset_id),
                f"{keys.SK_EXTERNAL_LOCATION_PREFIX}REP#{rep_id}#",
            ),
            (keys.rephist_pk(tenant_id, asset_id), keys.sk_rephist_prefix(rep_id)),
            (keys.emb_pk(tenant_id, asset_id), f"{rep_id}#"),
            (keys.repstate_pk(tenant_id, asset_id), f"{rep_id}#"),
        ):
            rows += self._query_all(
                KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with(prefix),
                ConsistentRead=True,
            )
        if keep_meta:
            meta = (keys.asset_pk(tenant_id, asset_id), keys.sk_representation(rep_id))
            rows = [r for r in rows if (r["PK"], r["SK"]) != meta]
        with self._table.batch_writer() as batch:
            for row in rows:
                batch.delete_item(Key={"PK": row["PK"], "SK": row["SK"]})
        return len(rows)

    def representation_meta_delete(self, tenant_id: str, asset_id: str, rep_id: str) -> dict:
        """The transaction item that deletes one representation's META row, failing the
        whole transaction when the row is already gone (a second removal of the same id)."""
        return {
            "Delete": {
                "TableName": self._table.name,
                "Key": {
                    "PK": _serializer.serialize(keys.asset_pk(tenant_id, asset_id)),
                    "SK": _serializer.serialize(keys.sk_representation(rep_id)),
                },
                "ConditionExpression": "attribute_exists(PK)",
            }
        }

    def representation_removal_put(
        self,
        tenant_id: str,
        asset_id: str,
        rep_id: str,
        rev: int,
        managed_files: list[str],
        removed_at: str,
    ) -> dict:
        """The transaction item that writes a removal record (``REPREMOVED#<rep>#<rev>``).

        Written in the transaction that deletes the representation's META row and moves the
        asset to ``rev``, so the record exists exactly when that remove committed. It never
        overwrites another record (``attribute_not_exists``). The trash purge worker deletes
        only the files it lists.
        """
        item = {
            "PK": keys.asset_pk(tenant_id, asset_id),
            "SK": keys.sk_representation_removal(rep_id, rev),
            "rev": int(rev),
            "entity_type": "representation_removal",
            "tenant_id": tenant_id,
            "asset_id": asset_id,
            "representation_id": rep_id,
            "managed_files": list(managed_files),
            "removed_at": removed_at,
        }
        return {
            "Put": {
                "TableName": self._table.name,
                "Item": {k: _serializer.serialize(v) for k, v in item.items()},
                "ConditionExpression": "attribute_not_exists(PK)",
            }
        }

    def get_representation_removal(
        self, tenant_id: str, asset_id: str, rep_id: str, rev: int
    ) -> dict | None:
        """The record of the remove of ``rep_id`` that committed ``rev`` (consistent), or None."""
        resp = self._table.get_item(
            Key={
                "PK": keys.asset_pk(tenant_id, asset_id),
                "SK": keys.sk_representation_removal(rep_id, rev),
            },
            ConsistentRead=True,
        )
        item = resp.get("Item")
        return _strip_keys(item) if item else None

    def delete_representation_removal(
        self, tenant_id: str, asset_id: str, rep_id: str, rev: int
    ) -> None:
        """Delete one removal record once its files are gone."""
        self._table.delete_item(
            Key={
                "PK": keys.asset_pk(tenant_id, asset_id),
                "SK": keys.sk_representation_removal(rep_id, rev),
            }
        )

    def get_representation_subtree(self, tenant_id: str, asset_id: str, rep_id: str) -> list[dict]:
        """Component + Location rows for ONE representation (no META / VER#)."""
        pk = keys.asset_pk(tenant_id, asset_id)
        return self._query_all(
            KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with(f"REP#{rep_id}#COMP#"),
        )

    def supersede_representation(
        self,
        tenant_id: str,
        asset_id: str,
        rep_id: str,
        *,
        prior_version_id: str,
        prior_row: dict,
        new_row: dict,
        new_meta: dict,
        expected_versions_rev: int,
    ) -> None:
        """Make ``new_row`` the current version, in one transaction.

        Writes the prior version's final row (its ``restorable`` state may have moved,
        and the content is otherwise what META held), the new version's row, and META
        mirroring the new row, conditioned on META still naming ``prior_version_id``:
        a competing supersede loses before anyone overwrites the shared component and
        location rows. An identical retry (both rows already as attempted) is accepted.

        META's ``versions_rev`` moves from ``expected_versions_rev`` to the next value,
        conditioned on it: :class:`VersionsRevMoved` when only the revision moved (a
        history row landed since the caller read META), :class:`WriteConflict` otherwise.
        """
        pk = keys.asset_pk(tenant_id, asset_id)
        prior_item = {
            **prior_row,
            "PK": keys.rephist_pk(tenant_id, asset_id),
            "SK": keys.sk_rephist(rep_id, prior_row["order_key"], prior_row["version_id"]),
            "entity_type": "version",
            "tenant_id": tenant_id,
            "representation_id": rep_id,
        }
        new_item = {
            **new_row,
            "PK": keys.rephist_pk(tenant_id, asset_id),
            "SK": keys.sk_rephist(rep_id, new_row["order_key"], new_row["version_id"]),
            "entity_type": "version",
            "tenant_id": tenant_id,
            "representation_id": rep_id,
        }
        meta_item = {
            **new_meta,
            "versions_rev": int(expected_versions_rev) + 1,
            "PK": pk,
            "SK": keys.sk_representation(rep_id),
            "entity_type": "representation",
            "tenant_id": tenant_id,
        }
        client = self._ll_client
        try:
            client.transact_write_items(
                TransactItems=[
                    {"Put": {"TableName": self._table_name, "Item": self._marshal(prior_item)}},
                    {
                        "Put": {
                            "TableName": self._table_name,
                            "Item": self._marshal(new_item),
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                    {
                        "Put": {
                            "TableName": self._table_name,
                            "Item": self._marshal(meta_item),
                            "ConditionExpression": (
                                f"#cur = :prior AND {_rev_clause(expected_versions_rev)}"
                            ),
                            "ExpressionAttributeNames": {
                                "#cur": "current_version_id",
                                "#rev": "versions_rev",
                            },
                            "ExpressionAttributeValues": {
                                ":prior": _serializer.serialize(prior_version_id),
                                ":rev": _serializer.serialize(int(expected_versions_rev)),
                            },
                        }
                    },
                ]
            )
        except client.exceptions.TransactionCanceledException as exc:
            current = self.get_representation(tenant_id, asset_id, rep_id)
            written = self.get_representation_version(
                tenant_id, asset_id, rep_id, new_row["version_id"]
            )
            if current == _strip_keys(_clean(meta_item)) and written == _strip_keys(
                _clean(new_item)
            ):
                return
            if (current or {}).get("current_version_id") == prior_version_id:
                raise VersionsRevMoved(
                    f"representation {rep_id}'s versions changed before version "
                    f"{new_row['version_id']} could be claimed; re-read and retry"
                ) from exc
            raise WriteConflict(
                f"representation {rep_id} changed concurrently before version "
                f"{new_row['version_id']} could be claimed; retry registration"
            ) from exc

    def put_representation_version(
        self, tenant_id: str, asset_id: str, rep_id: str, row: dict
    ) -> bool:
        """Write one version row (write-once). Returns False when it already existed.

        Used for versions that never become current: imported history, a late older
        object version, the first version row of a minted representation. The row and
        META's ``versions_rev`` bump are one transaction; raises ``ValueError`` when the
        representation has no META.
        """
        item = {
            **row,
            "PK": keys.rephist_pk(tenant_id, asset_id),
            "SK": keys.sk_rephist(rep_id, row["order_key"], row["version_id"]),
            "entity_type": "version",
            "tenant_id": tenant_id,
            "representation_id": rep_id,
        }
        # `_marshal` runs `_clean`, not a bare None filter: a version row snapshots the
        # representation's `technical`, and numbers such as a proxy's duration arrive as
        # floats, which DynamoDB rejects ("Float types are not supported").
        client = self._ll_client
        try:
            client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._table_name,
                            "Item": self._marshal(item),
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                    self._bump_versions_rev(tenant_id, asset_id, rep_id),
                ]
            )
        except client.exceptions.TransactionCanceledException as exc:
            reasons = exc.response.get("CancellationReasons", []) or []
            if reasons and reasons[0].get("Code") == "ConditionalCheckFailed":
                return False
            if len(reasons) > 1 and reasons[1].get("Code") == "ConditionalCheckFailed":
                raise ValueError(f"representation {rep_id} not found for asset {asset_id}") from exc
            raise
        return True

    def adopt_first_version(self, tenant_id: str, asset_id: str, rep_id: str, row: dict) -> bool:
        """Give a representation written before version ids its first version row.

        Such a representation's META names no ``current_version_id`` and its history
        is empty, so nothing can pin, supersede or restore it. The row is written and
        META is pointed at it in one transaction, conditioned on META still naming no
        current version: a registration or a second backfill that got there first
        wins. Returns False when that condition failed (nothing written).
        """
        item = {
            **row,
            "PK": keys.rephist_pk(tenant_id, asset_id),
            "SK": keys.sk_rephist(rep_id, row["order_key"], row["version_id"]),
            "entity_type": "version",
            "tenant_id": tenant_id,
            "representation_id": rep_id,
        }
        client = self._ll_client
        try:
            client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._table_name,
                            "Item": self._marshal(item),
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                    {
                        "Update": {
                            "TableName": self._table_name,
                            "Key": {
                                "PK": _serializer.serialize(keys.asset_pk(tenant_id, asset_id)),
                                "SK": _serializer.serialize(keys.sk_representation(rep_id)),
                            },
                            "UpdateExpression": "SET #cur = :id ADD #rev :one",
                            "ConditionExpression": (
                                "attribute_exists(PK) AND attribute_not_exists(#cur)"
                            ),
                            "ExpressionAttributeNames": {
                                "#cur": "current_version_id",
                                "#rev": "versions_rev",
                            },
                            "ExpressionAttributeValues": {
                                ":id": _serializer.serialize(row["version_id"]),
                                ":one": _serializer.serialize(1),
                            },
                        }
                    },
                ]
            )
        except client.exceptions.TransactionCanceledException as exc:
            reasons = exc.response.get("CancellationReasons", []) or []
            if any(r.get("Code") == "ConditionalCheckFailed" for r in reasons):
                return False
            raise
        return True

    def _bump_versions_rev(self, tenant_id: str, asset_id: str, rep_id: str) -> dict:
        """The transaction item that moves META's ``versions_rev`` on with a version-row
        insert or delete, so a stored version summary stops matching."""
        return {
            "Update": {
                "TableName": self._table_name,
                "Key": {
                    "PK": _serializer.serialize(keys.asset_pk(tenant_id, asset_id)),
                    "SK": _serializer.serialize(keys.sk_representation(rep_id)),
                },
                "UpdateExpression": "ADD #rev :one",
                "ConditionExpression": "attribute_exists(PK)",
                "ExpressionAttributeNames": {"#rev": "versions_rev"},
                "ExpressionAttributeValues": {":one": _serializer.serialize(1)},
            }
        }

    def set_version_summary(
        self,
        tenant_id: str,
        asset_id: str,
        rep_id: str,
        summary: dict,
        *,
        expected_rev: int,
        expected_current_version_id: str,
    ) -> bool:
        """Store ``summary`` on META if it still has ``versions_rev == expected_rev`` and
        names ``expected_current_version_id``. Returns False when either moved."""
        try:
            self._table.update_item(
                Key={
                    "PK": keys.asset_pk(tenant_id, asset_id),
                    "SK": keys.sk_representation(rep_id),
                },
                UpdateExpression="SET #summary = :summary",
                ConditionExpression=(
                    f"attribute_exists(PK) AND #cur = :cur AND {_rev_clause(expected_rev)}"
                ),
                ExpressionAttributeNames={
                    "#summary": "version_summary",
                    "#cur": "current_version_id",
                    "#rev": "versions_rev",
                },
                ExpressionAttributeValues={
                    ":summary": summary,
                    ":cur": expected_current_version_id,
                    ":rev": int(expected_rev),
                },
            )
        except self._table.meta.client.exceptions.ConditionalCheckFailedException:
            return False
        return True

    def update_representation_version(
        self, tenant_id: str, asset_id: str, rep_id: str, version_id: str, updates: dict
    ) -> dict | None:
        """SET fields on one version row (``restorable``, ``removed_at``, a hash, labels).

        A version's bytes are write-once; what is known about them is not. Looked up by
        id because the sort key carries the order key.
        """
        row = self.get_representation_version(tenant_id, asset_id, rep_id, version_id)
        if row is None:
            return None
        return self._update(
            keys.rephist_pk(tenant_id, asset_id),
            keys.sk_rephist(rep_id, row["order_key"], version_id),
            updates,
        )

    def delete_representation_version(
        self, tenant_id: str, asset_id: str, rep_id: str, row: dict
    ) -> None:
        """Remove one version row (retention pruning). Never the current version.

        The delete and META's ``versions_rev`` bump are one transaction.
        """
        client = self._ll_client
        client.transact_write_items(
            TransactItems=[
                {
                    "Delete": {
                        "TableName": self._table_name,
                        "Key": {
                            "PK": _serializer.serialize(keys.rephist_pk(tenant_id, asset_id)),
                            "SK": _serializer.serialize(
                                keys.sk_rephist(rep_id, row["order_key"], row["version_id"])
                            ),
                        },
                    }
                },
                self._bump_versions_rev(tenant_id, asset_id, rep_id),
            ]
        )

    def list_representation_versions(
        self, tenant_id: str, asset_id: str, rep_id: str
    ) -> list[dict]:
        """Every version of one representation, the current one included, in storage order.

        Read from the ``REPHIST`` partition: the history grows with every new version and
        must not sit in the ``REP#`` range an asset read walks.
        """
        return self._query_all(
            KeyConditionExpression=Key("PK").eq(keys.rephist_pk(tenant_id, asset_id))
            & Key("SK").begins_with(keys.sk_rephist_prefix(rep_id)),
            ConsistentRead=True,
        )

    def get_representation_version(
        self, tenant_id: str, asset_id: str, rep_id: str, version_id: str
    ) -> dict | None:
        """One version by its id (the sort key carries the order key, so this is a
        bounded query, not a point read)."""
        rows = self._query_all(
            KeyConditionExpression=Key("PK").eq(keys.rephist_pk(tenant_id, asset_id))
            & Key("SK").begins_with(keys.sk_rephist_prefix(rep_id)),
            FilterExpression=Attr("version_id").eq(version_id),
            ConsistentRead=True,
        )
        return rows[0] if rows else None

    # ---- restore requests --------------------------------------

    def get_restore_request(self, tenant_id: str, asset_id: str, rep_id: str) -> dict | None:
        """The representation's latest restore request, or ``None``."""
        resp = self._table.get_item(
            Key={
                "PK": keys.repstate_pk(tenant_id, asset_id),
                "SK": keys.sk_restore_request(rep_id),
            },
            ConsistentRead=True,
        )
        item = resp.get("Item")
        return _strip_keys(item) if item else None

    def claim_restore_request(
        self,
        tenant_id: str,
        asset_id: str,
        rep_id: str,
        request: dict,
        *,
        replace_requested_at: str | None,
        stale_before: str,
    ) -> bool:
        """Write ``request`` unless another restore of this representation is in flight.

        The write succeeds when there is no row, the row is not ``requested`` any more,
        the row was requested before ``stale_before``, or the row's ``requested_at`` is
        ``replace_requested_at`` (the caller read it and found its copy already
        registered). Returns False when a live request holds the slot.
        """
        item = {
            **request,
            "PK": keys.repstate_pk(tenant_id, asset_id),
            "SK": keys.sk_restore_request(rep_id),
            "entity_type": "restore_request",
            "tenant_id": tenant_id,
            "asset_id": asset_id,
            "representation_id": rep_id,
        }
        condition = "attribute_not_exists(PK) OR #s <> :requested OR requested_at < :stale"
        values: dict = {":requested": "requested", ":stale": stale_before}
        if replace_requested_at:
            condition += " OR requested_at = :seen"
            values[":seen"] = replace_requested_at
        try:
            self._table.put_item(
                Item=_clean(item),
                ConditionExpression=condition,
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues=values,
            )
        except self._table.meta.client.exceptions.ConditionalCheckFailedException:
            return False
        return True

    def settle_restore_request(
        self,
        tenant_id: str,
        asset_id: str,
        rep_id: str,
        *,
        version_id: str,
        object_version_id: str | None,
        updates: dict,
        connector_id: str | None = None,
    ) -> bool:
        """SET ``updates`` on the request while it is still ``requested`` for this version.

        ``object_version_id`` and ``connector_id`` (when given) must match too, so a
        failure reported for an older copy, or by another connector, never marks this
        request. Returns False when nothing matched.
        """
        names = {"#s": "status"}
        values: dict = {":requested": "requested", ":v": version_id}
        sets = []
        for i, (k, v) in enumerate(updates.items()):
            names[f"#u{i}"] = k
            values[f":u{i}"] = v
            sets.append(f"#u{i} = :u{i}")
        condition = "#s = :requested AND version_id = :v"
        if object_version_id:
            condition += " AND object_version_id = :ov"
            values[":ov"] = object_version_id
        if connector_id:
            condition += " AND connector_id = :c"
            values[":c"] = connector_id
        try:
            self._table.update_item(
                Key={
                    "PK": keys.repstate_pk(tenant_id, asset_id),
                    "SK": keys.sk_restore_request(rep_id),
                },
                UpdateExpression="SET " + ", ".join(sets),
                ConditionExpression=condition,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except self._table.meta.client.exceptions.ConditionalCheckFailedException:
            return False
        return True

    # ---- placement / retrieval requests ----------

    def get_placement_request(self, tenant_id: str, asset_id: str, rep_id: str) -> dict | None:
        """The representation's latest placement or retrieval request, or ``None``."""
        resp = self._table.get_item(
            Key={
                "PK": keys.repstate_pk(tenant_id, asset_id),
                "SK": keys.sk_placement_request(rep_id),
            },
            ConsistentRead=True,
        )
        item = resp.get("Item")
        return _strip_keys(item) if item else None

    def claim_placement_request(
        self,
        tenant_id: str,
        asset_id: str,
        rep_id: str,
        request: dict,
        *,
        replace_requested_at: str | None,
        stale_before: str,
    ) -> bool:
        """Write ``request`` unless another change of this representation is in flight.

        Same contract as :meth:`claim_restore_request`: the write succeeds when there
        is no row, the row is not ``requested`` any more, it was requested before
        ``stale_before``, or its ``requested_at`` is ``replace_requested_at``.
        """
        item = {
            **request,
            "PK": keys.repstate_pk(tenant_id, asset_id),
            "SK": keys.sk_placement_request(rep_id),
            "GSI1PK": keys.GSI1_OPEN_PLACEMENT_REQUESTS,
            "GSI1SK": f"{request.get('requested_at') or ''}#{asset_id}#{rep_id}",
            "entity_type": "placement_request",
            "tenant_id": tenant_id,
            "asset_id": asset_id,
            "representation_id": rep_id,
        }
        condition = "attribute_not_exists(PK) OR #s <> :requested OR requested_at < :stale"
        values: dict = {":requested": "requested", ":stale": stale_before}
        if replace_requested_at:
            condition += " OR requested_at = :seen"
            values[":seen"] = replace_requested_at
        try:
            self._table.put_item(
                Item=_clean(item),
                ConditionExpression=condition,
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues=values,
            )
        except self._table.meta.client.exceptions.ConditionalCheckFailedException:
            return False
        return True

    def settle_placement_request(
        self,
        tenant_id: str,
        asset_id: str,
        rep_id: str,
        *,
        request_id: str,
        updates: dict,
    ) -> bool:
        """SET ``updates`` on the request while it is still ``requested`` as ``request_id``.

        Returns False when nothing matched (a late report for an older request).
        """
        names = {"#s": "status"}
        values: dict = {":requested": "requested", ":r": request_id}
        sets = []
        for i, (k, v) in enumerate(updates.items()):
            names[f"#u{i}"] = k
            values[f":u{i}"] = v
            sets.append(f"#u{i} = :u{i}")
        try:
            self._table.update_item(
                Key={
                    "PK": keys.repstate_pk(tenant_id, asset_id),
                    "SK": keys.sk_placement_request(rep_id),
                },
                UpdateExpression="SET " + ", ".join(sets),
                ConditionExpression="#s = :requested AND request_id = :r",
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except self._table.meta.client.exceptions.ConditionalCheckFailedException:
            return False
        return True

    def close_placement_request(
        self, tenant_id: str, asset_id: str, rep_id: str, *, request_id: str
    ) -> bool:
        """Take a settled request off the open-requests index (the sweep's bookkeeping).

        The row itself stays, so a client can still read the outcome; only the GSI1
        projection goes. Conditional on the request id so a newer claim is never closed.
        """
        try:
            self._table.update_item(
                Key={
                    "PK": keys.repstate_pk(tenant_id, asset_id),
                    "SK": keys.sk_placement_request(rep_id),
                },
                UpdateExpression="REMOVE GSI1PK, GSI1SK",
                ConditionExpression="request_id = :r",
                ExpressionAttributeValues={":r": request_id},
            )
        except self._table.meta.client.exceptions.ConditionalCheckFailedException:
            return False
        return True

    def list_open_placement_requests(self, *, limit: int = 500) -> list[dict]:
        """Every placement / retrieval request still on the open index, oldest first.

        Pages to ``limit`` rows: the sweep re-runs on a schedule, so what one run does
        not reach the next one does.
        """
        rows: list[dict] = []
        kwargs: dict = {
            "IndexName": "GSI1",
            "KeyConditionExpression": Key("GSI1PK").eq(keys.GSI1_OPEN_PLACEMENT_REQUESTS),
        }
        while len(rows) < limit:
            resp = self._table.query(**kwargs)
            rows.extend(_strip_keys(i) for i in resp.get("Items", []))
            if not resp.get("LastEvaluatedKey"):
                break
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
        return rows[:limit]

    # ---- the user's retrievals (the /me card) -------------------------------

    def put_user_retrieval(
        self,
        tenant_id: str,
        user_id: str,
        *,
        asset_id: str,
        rep_id: str,
        request_id: str,
        requested_at: str,
        purge_at: int,
    ) -> None:
        """Point the user's retrievals list at a request (idempotent: same SK, same row)."""
        self._table.put_item(
            Item={
                "PK": keys.user_retrievals_pk(tenant_id, user_id),
                "SK": keys.sk_user_retrieval(requested_at, asset_id, rep_id),
                "entity_type": "user_retrieval",
                "tenant_id": tenant_id,
                "user_id": user_id,
                "asset_id": asset_id,
                "representation_id": rep_id,
                "request_id": request_id,
                "requested_at": requested_at,
                "purge_at": int(purge_at),
            }
        )

    def list_user_retrievals(
        self, tenant_id: str, user_id: str, *, limit: int = 25, cursor: str | None = None
    ) -> tuple[list[dict], str | None]:
        """One page of the user's retrieval pointers, newest first; ``cursor`` is the last SK."""
        pk = keys.user_retrievals_pk(tenant_id, user_id)
        kwargs: dict = {
            "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").begins_with("REQ#"),
            "ScanIndexForward": False,
            "Limit": limit,
        }
        if cursor:
            kwargs["ExclusiveStartKey"] = {"PK": pk, "SK": cursor}
        resp = self._table.query(**kwargs)
        rows = [_strip_keys(i) for i in resp.get("Items", [])]
        last = resp.get("LastEvaluatedKey")
        return rows, (str(last["SK"]) if last else None)

    # ---- bulk placement requests ----------------

    def claim_tier_bulk(self, tenant_id: str, request_id: str, bulk_id: str) -> str:
        """Bind the client's ``request_id`` to ``bulk_id``; returns the bulk id that holds it
        (``bulk_id`` when this call won, the existing one on a retry)."""
        try:
            self._table.put_item(
                Item={
                    "PK": keys.tier_bulk_request_pk(tenant_id, request_id),
                    "SK": "CLAIM",
                    "entity_type": "tier_bulk_claim",
                    "tenant_id": tenant_id,
                    "request_id": request_id,
                    "bulk_id": bulk_id,
                },
                ConditionExpression="attribute_not_exists(PK)",
            )
        except self._table.meta.client.exceptions.ConditionalCheckFailedException:
            existing = self._table.get_item(
                Key={"PK": keys.tier_bulk_request_pk(tenant_id, request_id), "SK": "CLAIM"},
                ConsistentRead=True,
            ).get("Item")
            return str((existing or {}).get("bulk_id") or bulk_id)
        return bulk_id

    def put_tier_bulk(self, tenant_id: str, bulk_id: str, meta: dict, items: list[dict]) -> None:
        """Write the bulk's META row (on the open index) and one row per item."""
        pk = keys.tier_bulk_pk(tenant_id, bulk_id)
        with self._table.batch_writer() as batch:
            batch.put_item(
                Item=_clean(
                    {
                        **meta,
                        "PK": pk,
                        "SK": keys.sk_tier_bulk_meta(),
                        "GSI1PK": keys.GSI1_OPEN_TIER_BULKS,
                        "GSI1SK": f"{meta.get('requested_at') or ''}#{bulk_id}",
                        "entity_type": "tier_bulk",
                        "tenant_id": tenant_id,
                        "bulk_id": bulk_id,
                    }
                )
            )
            for index, item in enumerate(items):
                batch.put_item(
                    Item=_clean(
                        {
                            **item,
                            "PK": pk,
                            "SK": keys.sk_tier_bulk_item(index),
                            "entity_type": "tier_bulk_item",
                            "tenant_id": tenant_id,
                            "bulk_id": bulk_id,
                            "index": index,
                        }
                    )
                )

    def get_tier_bulk(self, tenant_id: str, bulk_id: str) -> dict | None:
        item = self._table.get_item(
            Key={"PK": keys.tier_bulk_pk(tenant_id, bulk_id), "SK": keys.sk_tier_bulk_meta()},
            ConsistentRead=True,
        ).get("Item")
        return _strip_keys(item) if item else None

    def list_tier_bulk_items(
        self, tenant_id: str, bulk_id: str, *, limit: int = 100, cursor: str | None = None
    ) -> tuple[list[dict], str | None]:
        """One page of the bulk's items in index order; ``cursor`` is the last SK read."""
        kwargs: dict = {
            "KeyConditionExpression": Key("PK").eq(keys.tier_bulk_pk(tenant_id, bulk_id))
            & Key("SK").begins_with("ITEM#"),
            "Limit": limit,
        }
        if cursor:
            kwargs["ExclusiveStartKey"] = {
                "PK": keys.tier_bulk_pk(tenant_id, bulk_id),
                "SK": cursor,
            }
        resp = self._table.query(**kwargs)
        rows = [_strip_keys(i) for i in resp.get("Items", [])]
        last = resp.get("LastEvaluatedKey")
        return rows, (str(last["SK"]) if last else None)

    def iter_tier_bulk_items(self, tenant_id: str, bulk_id: str):
        """Every item of the bulk, page by page."""
        cursor = None
        while True:
            rows, cursor = self.list_tier_bulk_items(tenant_id, bulk_id, limit=500, cursor=cursor)
            yield from rows
            if not cursor:
                return

    def update_tier_bulk_item(
        self, tenant_id: str, bulk_id: str, index: int, updates: dict
    ) -> dict:
        return self._update(
            keys.tier_bulk_pk(tenant_id, bulk_id), keys.sk_tier_bulk_item(index), updates
        )

    def update_tier_bulk(self, tenant_id: str, bulk_id: str, updates: dict) -> dict:
        return self._update(
            keys.tier_bulk_pk(tenant_id, bulk_id), keys.sk_tier_bulk_meta(), updates
        )

    def close_tier_bulk(self, tenant_id: str, bulk_id: str) -> None:
        """Take a finished bulk off the open index (the row stays readable)."""
        self._table.update_item(
            Key={"PK": keys.tier_bulk_pk(tenant_id, bulk_id), "SK": keys.sk_tier_bulk_meta()},
            UpdateExpression="REMOVE GSI1PK, GSI1SK",
        )

    def list_open_tier_bulks(self, *, limit: int = 200) -> list[dict]:
        rows: list[dict] = []
        kwargs: dict = {
            "IndexName": "GSI1",
            "KeyConditionExpression": Key("GSI1PK").eq(keys.GSI1_OPEN_TIER_BULKS),
        }
        while len(rows) < limit:
            resp = self._table.query(**kwargs)
            rows.extend(_strip_keys(i) for i in resp.get("Items", []))
            if not resp.get("LastEvaluatedKey"):
                break
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
        return rows[:limit]

    # ---- derivative slots --------------------------------------

    def put_derivative_slot(self, tenant_id: str, asset_id: str, rep_id: str, slot: dict) -> None:
        """Write (or replace) the render of ``rep_id`` for one source version."""
        item = {
            **slot,
            "PK": keys.repstate_pk(tenant_id, asset_id),
            "SK": keys.sk_derivative_slot(rep_id, slot["source_version_id"]),
            "entity_type": "derivative_slot",
            "tenant_id": tenant_id,
            "representation_id": rep_id,
        }
        # `_clean`, not a bare None filter: a slot snapshots the render's `technical`
        # (durations, rates), which arrive as floats the DynamoDB client rejects.
        self._table.put_item(Item=_clean(item))

    def list_derivative_slots(self, tenant_id: str, asset_id: str, rep_id: str) -> list[dict]:
        return self._query_all(
            KeyConditionExpression=Key("PK").eq(keys.repstate_pk(tenant_id, asset_id))
            & Key("SK").begins_with(keys.sk_derivative_slot_prefix(rep_id)),
            ConsistentRead=True,
        )

    def delete_derivative_slot(
        self, tenant_id: str, asset_id: str, rep_id: str, source_version_id: str
    ) -> None:
        self._table.delete_item(
            Key={
                "PK": keys.repstate_pk(tenant_id, asset_id),
                "SK": keys.sk_derivative_slot(rep_id, source_version_id),
            }
        )

    def uris_named_on_asset(self, tenant_id: str, asset_id: str) -> set[str]:
        """Every URI a live location, a version row or a derivative slot still names."""
        pk = keys.asset_pk(tenant_id, asset_id)
        rows = self._query_all(
            KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with("REP#"),
        )
        named: set[str] = set()
        for row in rows:
            if row.get("entity_type") == "location" and row.get("uri"):
                named.add(row["uri"])
            elif row.get("entity_type") in ("version", "derivative_slot"):
                named |= {
                    loc["uri"] for loc in row.get("component_locations") or [] if loc.get("uri")
                }
        return named

    # ------------------------------------------------------------------
    # Components
    # ------------------------------------------------------------------

    def put_component(self, tenant_id: str, asset_id: str, rep_id: str, comp: dict) -> None:
        item = {
            **comp,
            "PK": keys.asset_pk(tenant_id, asset_id),
            "SK": keys.sk_component(rep_id, comp["component_id"]),
            "entity_type": "component",
            "tenant_id": tenant_id,
            "representation_id": rep_id,
        }
        ch = comp.get("content_hash")
        if ch:
            # Dedup is keyed on (algorithm, value): GSI1PK = HASH#{algorithm}:{value}.
            # The algorithm is per-connector (S3 = CRC64NVME); the asset service does
            # NOT assume one. Component.content_hash is the value.
            algorithm = comp.get("checksum_algorithm") or "CRC64NVME"
            item["GSI1PK"] = keys.gsi1_hash(tenant_id, algorithm, ch)
            item["GSI1SK"] = f"COMP#{comp['component_id']}"
        self._put(item)

    def get_components(self, tenant_id: str, asset_id: str, rep_id: str) -> list[dict]:
        rows = self.get_representation_subtree(tenant_id, asset_id, rep_id)
        return [r for r in rows if r.get("entity_type") == "component"]

    def get_component(
        self, tenant_id: str, asset_id: str, rep_id: str, comp_id: str
    ) -> dict | None:
        resp = self._table.get_item(
            Key={
                "PK": keys.asset_pk(tenant_id, asset_id),
                "SK": keys.sk_component(rep_id, comp_id),
            },
            ConsistentRead=True,
        )
        item = resp.get("Item")
        return _strip_keys(item) if item else None

    def update_component(
        self, tenant_id: str, asset_id: str, rep_id: str, comp_id: str, updates: dict
    ) -> dict:
        """SET ``updates`` on a Component; a new ``content_hash`` moves its GSI1 projection.

        Used when a restore points the live component back at an earlier version's
        bytes, so by-checksum dedup finds the component under the hash it now holds.
        """
        fields = dict(updates)
        if fields.get("content_hash"):
            fields.update(
                self._component_hash_fields(
                    tenant_id,
                    comp_id,
                    fields["content_hash"],
                    fields.get("checksum_algorithm") or "CRC64NVME",
                )
            )
        return self._update(
            keys.asset_pk(tenant_id, asset_id), keys.sk_component(rep_id, comp_id), fields
        )

    def delete_component(self, tenant_id: str, asset_id: str, rep_id: str, comp_id: str) -> int:
        """Delete a component and all its locations (cascade), its Original included.
        Returns rows deleted."""
        pk = keys.asset_pk(tenant_id, asset_id)
        component_sk = keys.sk_component(rep_id, comp_id)
        rows = self._query_all(
            KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with(component_sk),
        ) + self._query_all(
            KeyConditionExpression=Key("PK").eq(pk)
            & Key("SK").begins_with(f"{keys.SK_EXTERNAL_LOCATION_PREFIX}{component_sk}#"),
        )
        count = 0
        with self._table.batch_writer() as batch:
            for row in rows:
                batch.delete_item(Key={"PK": row["PK"], "SK": row["SK"]})
                count += 1
        return count

    # ------------------------------------------------------------------
    # Locations
    # ------------------------------------------------------------------

    def put_location(
        self, tenant_id: str, asset_id: str, rep_id: str, comp_id: str, loc: dict
    ) -> None:
        # GSI1 LOC# is RETIRED for identity: identity is the base-table LOCPTR
        # (see find_locptr/mint_asset_atomic). Location rows no longer project LOC#.
        if is_external(loc):
            # An Original lives outside REP# (keys.sk_external_location), written only
            # with the source facts that report it (put_source_facts).
            raise ValueError("an external location is written by put_source_facts only")
        self._put(
            {
                **loc,
                "PK": keys.asset_pk(tenant_id, asset_id),
                "SK": keys.sk_location(rep_id, comp_id, loc["location_id"]),
                "entity_type": "location",
                "tenant_id": tenant_id,
                "representation_id": rep_id,
            }
        )

    def prune_component_locations(
        self,
        tenant_id: str,
        asset_id: str,
        rep_id: str,
        comp_id: str,
        keep_location_ids: Sequence[str],
    ) -> int:
        """Delete this component's location rows other than ``keep_location_ids``.

        A Location's id is derived from ``(component_id, provider, uri)``, so identity is
        *where the bytes are* and a retry re-deriving the same URI is a no-op. That is right
        for a retry and wrong for a RE-RENDER: producers content-address their keys, so new
        bytes land at a new URI, derive a new id, and the previous row stays beside it. The
        live subtree would then carry one location per render with nothing marking which is
        current — and "which location holds this component's bytes" has exactly one answer.

        The prior URIs are not lost. ``supersede_representation`` snapshots
        ``component_locations`` BEFORE the upsert, so the version record still names the bytes
        that version described; this only keeps the LIVE tree naming the current ones.

        Returns rows deleted, which is 0 on the retry path.
        """
        pk = keys.asset_pk(tenant_id, asset_id)
        rows = self._query_all(
            KeyConditionExpression=Key("PK").eq(pk)
            & Key("SK").begins_with(f"{keys.sk_component(rep_id, comp_id)}#LOC#"),
        )
        keep = set(keep_location_ids)
        count = 0
        with self._table.batch_writer() as batch:
            for row in rows:
                if row.get("location_id") in keep:
                    continue
                batch.delete_item(Key={"PK": row["PK"], "SK": row["SK"]})
                count += 1
        return count

    def list_locations(
        self, tenant_id: str, asset_id: str, *, include_external: bool = False
    ) -> list[dict]:
        """All Location rows under the asset (for the effective_storage_class rollup).

        Originals (``origin: external``, records of where copied bytes came from) are left
        out unless ``include_external``: every other caller reads, moves, tiers or counts
        bytes. Only the asset read and the source-facts service ask for them.
        """
        pk = keys.asset_pk(tenant_id, asset_id)
        rows = self._query_all(
            KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with("REP#")
        )
        found = without_external(r for r in rows if r.get("entity_type") == "location")
        if include_external:
            found.extend(self._external_locations(pk))
        return found

    def _external_locations(self, pk: str) -> list[dict]:
        rows = self._query_all(
            KeyConditionExpression=Key("PK").eq(pk)
            & Key("SK").begins_with(keys.SK_EXTERNAL_LOCATION_PREFIX)
        )
        return [r for r in rows if r.get("entity_type") == "location" and is_external(r)]

    def find_location_in_asset(self, tenant_id: str, asset_id: str, loc_id: str) -> dict | None:
        """Find a Location row by its (asset-unique) location_id."""
        for loc in self.list_locations(tenant_id, asset_id):
            if loc.get("location_id") == loc_id:
                return loc
        return None

    def update_location(
        self, tenant_id: str, asset_id: str, rep_id: str, comp_id: str, loc_id: str, updates: dict
    ) -> dict:
        return self._update(
            keys.asset_pk(tenant_id, asset_id),
            keys.sk_location(rep_id, comp_id, loc_id),
            updates,
        )

    def attach_content_hash(
        self,
        tenant_id: str,
        *,
        asset_id: str,
        rep_id: str,
        comp_id: str,
        loc_id: str,
        provider: str,
        uri: str,
        content_hash: str,
        checksum_algorithm: str | None,
    ) -> bool:
        """Record the hash of a Location that was registered without one.

        Writes it everywhere a mint would have: the Component, with the GSI1 ``HASH#``
        projection by-checksum dedup reads, the Location, and the LOCPTR identity
        pointer whose ``content_hash`` the next re-ingest is compared against. One
        transaction, each item conditional on having no hash yet.

        Returns ``True`` when this call wrote the hash and ``False`` when another
        registration attached one first (the hash is there either way). No HASHCLAIM is
        written: the claim guards a MINT against a concurrent duplicate, and nothing is
        being minted.
        """
        algorithm = checksum_algorithm or "CRC64NVME"
        pk = keys.asset_pk(tenant_id, asset_id)
        transact = [
            self._set_on_existing(
                {"PK": pk, "SK": keys.sk_component(rep_id, comp_id)},
                self._component_hash_fields(tenant_id, comp_id, content_hash, algorithm),
                unless_hashed=True,
            ),
            self._set_on_existing(
                {"PK": pk, "SK": keys.sk_location(rep_id, comp_id, loc_id)},
                {"content_hash": content_hash},
                unless_hashed=True,
            ),
            self._set_on_existing(
                {"PK": keys.locptr_pk(tenant_id, provider, uri), "SK": keys.sk_locptr()},
                {"content_hash": content_hash, "checksum_algorithm": algorithm},
                unless_hashed=True,
            ),
        ]
        client = self._ll_client
        try:
            client.transact_write_items(TransactItems=transact)
        except client.exceptions.TransactionCanceledException as exc:
            reasons = exc.response.get("CancellationReasons", []) or []
            if any(r.get("Code") == "ConditionalCheckFailed" for r in reasons):
                return False
            raise
        return True

    def record_new_bytes(
        self,
        tenant_id: str,
        *,
        asset_id: str,
        rep_id: str,
        comp_id: str,
        loc_id: str,
        content_hash: str,
        checksum_algorithm: str | None,
        size: int | None,
        version_fields: dict | None = None,
    ) -> None:
        """Point the Component and the Location at the bytes a ``new_version`` registered.

        ``version_fields`` (``object_version_id``, ``known_object_version_ids``,
        ``last_sequencer``, ``last_seen_at``) are set on the Location with the hash, so
        the next registration compares against the S3 version that is now current.

        A supersede bumps the representation META and the route re-puts the LOCPTR, but the
        Component and the Location kept describing the bytes the version replaced. Those are
        what the next registration of the uri is compared against — :meth:`find_by_location`
        returns the Location row, and rule 4a reads the Component's size — so every later
        re-ingest of the new bytes minted yet another version, and by-checksum dedup still
        found the Component under its old hash.

        Both items must exist (an Update on a missing key would create a stray row), so a
        tree deleted underneath the registration fails the transaction rather than being
        half re-created.
        """
        algorithm = checksum_algorithm or "CRC64NVME"
        pk = keys.asset_pk(tenant_id, asset_id)
        component = self._component_hash_fields(tenant_id, comp_id, content_hash, algorithm)
        if size is not None:
            component["size_bytes"] = size
        self._ll_client.transact_write_items(
            TransactItems=[
                self._set_on_existing(
                    {"PK": pk, "SK": keys.sk_component(rep_id, comp_id)}, component
                ),
                self._set_on_existing(
                    {"PK": pk, "SK": keys.sk_location(rep_id, comp_id, loc_id)},
                    {"content_hash": content_hash, **(version_fields or {})},
                ),
            ]
        )

    def clear_bytes_hash(
        self,
        tenant_id: str,
        *,
        asset_id: str,
        rep_id: str,
        comp_id: str,
        loc_id: str,
        size: int | None,
        version_fields: dict | None = None,
    ) -> None:
        """Forget the hash of bytes a hashless ``new_version`` replaced.

        The Component and the Location would otherwise keep the PREVIOUS version's hash:
        the deferred checksum of the new bytes is then never attached (attach requires
        no hash), and by-checksum dedup keeps finding the component under bytes it no
        longer holds. The GSI1 projection goes with the hash.
        """
        pk = keys.asset_pk(tenant_id, asset_id)
        comp_key = self._marshal({"PK": pk, "SK": keys.sk_component(rep_id, comp_id)})
        loc_key = self._marshal({"PK": pk, "SK": keys.sk_location(rep_id, comp_id, loc_id)})

        def _update(key: dict, sets: dict) -> dict:
            names = {"#h": "content_hash", "#g1": "GSI1PK", "#g2": "GSI1SK"}
            values: dict = {}
            set_parts = []
            for i, (name, value) in enumerate(sets.items()):
                names[f"#s{i}"] = name
                values[f":s{i}"] = _serializer.serialize(value)
                set_parts.append(f"#s{i} = :s{i}")
            expression = "REMOVE #h, #g1, #g2"
            if set_parts:
                expression = "SET " + ", ".join(set_parts) + " " + expression
            update = {
                "TableName": self._table_name,
                "Key": key,
                "UpdateExpression": expression,
                "ConditionExpression": "attribute_exists(PK)",
                "ExpressionAttributeNames": names,
            }
            if values:
                update["ExpressionAttributeValues"] = values
            return {"Update": update}

        comp_sets = {"size_bytes": size} if size is not None else {}
        self._ll_client.transact_write_items(
            TransactItems=[
                _update(comp_key, comp_sets),
                _update(loc_key, dict(version_fields or {})),
            ]
        )

    def record_touch(
        self,
        tenant_id: str,
        *,
        asset_id: str,
        rep_id: str,
        comp_id: str,
        loc_id: str,
        version_fields: dict,
        seen_at: str,
    ) -> None:
        """Record the same bytes seen again (decision ``touched``).

        The Location takes the new S3 version (so S3 expiring the old one cannot
        orphan the current representation), the representation records when and as
        which S3 version it was last seen, and the asset's ``updated_at`` moves. No
        version is created and no event is published.
        """
        pk = keys.asset_pk(tenant_id, asset_id)
        rep_fields: dict = {"last_seen_at": seen_at}
        if version_fields.get("object_version_id"):
            rep_fields["last_seen_object_version_id"] = version_fields["object_version_id"]
        self._ll_client.transact_write_items(
            TransactItems=[
                self._set_on_existing(
                    {"PK": pk, "SK": keys.sk_location(rep_id, comp_id, loc_id)},
                    {**version_fields, "last_seen_at": seen_at},
                ),
                self._set_on_existing({"PK": pk, "SK": keys.sk_representation(rep_id)}, rep_fields),
                self._set_on_existing(
                    {"PK": pk, "SK": keys.sk_meta_core()}, {"updated_at": seen_at}
                ),
            ]
        )

    def finalize_upload_location(
        self,
        tenant_id: str,
        *,
        asset_id: str,
        rep_id: str,
        comp_id: str,
        loc_id: str,
        size: int | None,
        content_hash: str | None,
        checksum_algorithm: str | None,
        storage_class: str,
        upload_id: str | None = None,
        version_fields: dict | None = None,
    ) -> None:
        """Land the completed object on a Location minted from an in-progress upload.

        The part-time mint knew neither the object's size nor its hash. Both are written
        where a completed-object mint would have put them — the Component (with the GSI1
        ``HASH#`` projection by-checksum dedup reads), the Representation size, and the
        Location — and the Location moves from ``receiving`` to ``available``.

        One transaction, every item conditional on existing. The Location is also
        conditional on still being ``receiving``: a redelivered completion that lost a
        race to the first one fails here instead of rewriting a finalized Location, and
        the caller resolves it as the idempotent ``no_op`` it is.
        """
        pk = keys.asset_pk(tenant_id, asset_id)
        now = utc_iso()
        component: dict = {}
        location: dict = {
            "storage_status": "available",
            "storage_class": storage_class or "STANDARD",
            "updated_at": now,
        }
        if size is not None:
            component["size_bytes"] = size
        if content_hash:
            algorithm = checksum_algorithm or "CRC64NVME"
            component.update(
                self._component_hash_fields(tenant_id, comp_id, content_hash, algorithm)
            )
            location["content_hash"] = content_hash
        if upload_id:
            location["upload_id"] = upload_id
        if version_fields:
            location.update(version_fields)
        transact = [
            self._set_on_existing(
                {"PK": pk, "SK": keys.sk_location(rep_id, comp_id, loc_id)},
                location,
                when_status="receiving",
            )
        ]
        if component:
            transact.append(
                self._set_on_existing(
                    {"PK": pk, "SK": keys.sk_component(rep_id, comp_id)}, component
                )
            )
        if size is not None:
            transact.append(
                self._set_on_existing(
                    {"PK": pk, "SK": keys.sk_representation(rep_id)}, {"size_bytes": size}
                )
            )
        client = self._ll_client
        try:
            client.transact_write_items(TransactItems=transact)
        except client.exceptions.TransactionCanceledException as exc:
            reasons = exc.response.get("CancellationReasons", []) or []
            if reasons and reasons[0].get("Code") == "ConditionalCheckFailed":
                raise UploadAlreadyFinalized(loc_id) from exc
            raise

    @staticmethod
    def _component_hash_fields(
        tenant_id: str, comp_id: str, content_hash: str, algorithm: str
    ) -> dict:
        """A Component's hash, with the GSI1 ``HASH#`` projection by-checksum dedup reads."""
        return {
            "content_hash": content_hash,
            "checksum_algorithm": algorithm,
            "GSI1PK": keys.gsi1_hash(tenant_id, algorithm, content_hash),
            "GSI1SK": f"COMP#{comp_id}",
        }

    def _set_on_existing(
        self,
        key: dict,
        assignments: dict,
        *,
        unless_hashed: bool = False,
        when_status: str | None = None,
    ) -> dict:
        """One ``TransactWriteItems`` Update that SETs ``assignments`` on an existing item.

        ``unless_hashed`` also requires the item to carry no ``content_hash`` yet, which
        ``assignments`` must then set. ``when_status`` also requires the item's current
        ``storage_status`` to equal it.
        """
        names = {f"#{name}": name for name in assignments}
        values = {f":{name}": value for name, value in assignments.items()}
        condition = "attribute_exists(PK)"
        if unless_hashed:
            condition += " AND attribute_not_exists(#content_hash)"
        if when_status is not None:
            names["#cond_status"] = "storage_status"
            values[":cond_status"] = when_status
            condition += " AND #cond_status = :cond_status"
        return {
            "Update": {
                "TableName": self._table_name,
                "Key": self._marshal(key),
                "UpdateExpression": "SET " + ", ".join(f"#{n} = :{n}" for n in assignments),
                "ConditionExpression": condition,
                "ExpressionAttributeNames": names,
                "ExpressionAttributeValues": self._marshal(values),
            }
        }

    # ------------------------------------------------------------------
    # Editions
    # ------------------------------------------------------------------

    def put_edition(self, tenant_id: str, asset_id: str, edition: dict) -> None:
        self._put(
            {
                **edition,
                "PK": keys.asset_pk(tenant_id, asset_id),
                "SK": keys.sk_edition(edition["edition_number"]),
                "entity_type": "edition",
                "tenant_id": tenant_id,
            }
        )

    def list_editions(self, tenant_id: str, asset_id: str) -> list[dict]:
        pk = keys.asset_pk(tenant_id, asset_id)
        rows = self._query_all(
            KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with("EDITION#")
        )
        return sorted(rows, key=lambda r: int(r.get("edition_number", 0)))

    def get_edition(self, tenant_id: str, asset_id: str, n: int) -> dict | None:
        resp = self._table.get_item(
            Key={"PK": keys.asset_pk(tenant_id, asset_id), "SK": keys.sk_edition(n)},
            ConsistentRead=True,
        )
        item = resp.get("Item")
        return _strip_keys(item) if item else None

    def next_edition_number(self, tenant_id: str, asset_id: str) -> int:
        editions = self.list_editions(tenant_id, asset_id)
        return (max((int(e.get("edition_number", 0)) for e in editions), default=0)) + 1

    # ------------------------------------------------------------------
    # Relationships (cross-asset)
    # ------------------------------------------------------------------

    def put_relationship(self, tenant_id: str, rel: dict) -> None:
        """Write an edge row, keyed on its minted ``relationship_id``.

        For a ``single_instance`` edge type a **claim row** is written first with a
        conditional put, which is what preserves today's exactly-one-per-target
        behaviour now that identity is the id rather than the target. A
        read-then-write check would let two concurrent creates both succeed, and for
        ``DUPLICATE_OF`` that means an asset recorded as a duplicate of two
        different canonicals.

        A ``multi_instance`` type writes no claim — that absence is what permits N
        independently revocable edges to one target.
        """
        from domain.relationship_service import (
            RelationshipAlreadyExists,
            RelationshipUniqueness,
            uniqueness_for,
        )

        edge_type = rel["edge_type"]
        relationship_id = rel["relationship_id"]
        if uniqueness_for(edge_type) is RelationshipUniqueness.SINGLE_INSTANCE:
            try:
                self._table.put_item(
                    Item={
                        "PK": keys.asset_pk(tenant_id, rel["source_asset_id"]),
                        "SK": keys.sk_relationship_claim(edge_type, rel["target_asset_id"]),
                        "entity_type": "relationship_claim",
                        "tenant_id": tenant_id,
                        "edge_type": edge_type,
                        "target_asset_id": rel["target_asset_id"],
                        "relationship_id": relationship_id,
                    },
                    # An idempotent replay by the SAME edge is not a conflict.
                    ConditionExpression=(
                        "attribute_not_exists(SK) OR relationship_id = :relationship_id"
                    ),
                    ExpressionAttributeValues={":relationship_id": relationship_id},
                )
            except self._table.meta.client.exceptions.ConditionalCheckFailedException as exc:
                raise RelationshipAlreadyExists(
                    f"{edge_type} is declared single_instance and an edge of that type "
                    f"already runs from {rel['source_asset_id']} to "
                    f"{rel['target_asset_id']}."
                ) from exc

        self._put(
            {
                **rel,
                "PK": keys.asset_pk(tenant_id, rel["source_asset_id"]),
                "SK": keys.sk_relationship(edge_type, relationship_id),
                "entity_type": "relationship",
                "tenant_id": tenant_id,
                "GSI1PK": keys.gsi1_refasset(tenant_id, rel["target_asset_id"]),
                # The relationship id is in the index sort key too, so two
                # multi_instance edges from one source to one target are two
                # distinct index entries rather than one overwriting the other.
                "GSI1SK": f"{edge_type}#{rel['source_asset_id']}#{relationship_id}",
            }
        )

    def list_relationships(self, tenant_id: str, asset_id: str) -> list[dict]:
        """Outgoing cross-asset relationship rows for an asset (source-of-record).

        Claim rows are excluded: they sit under ``RELCLAIM#`` rather than ``REL#``,
        so the prefix does the filtering. Keeping them out of the ``REL#`` range is
        deliberate — a caller counting edges must not count constraints.
        """
        pk = keys.asset_pk(tenant_id, asset_id)
        return self._query_all(
            KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with("REL#")
        )

    def delete_relationship(self, tenant_id: str, asset_id: str, relationship_id: str) -> None:
        """Delete one edge by its identity, and release its claim if it held one.

        Takes the ``relationship_id`` rather than ``(edge_type, target)`` because
        that pair is no longer identity — with a ``multi_instance`` type it names
        several edges, and deleting "the one at that target" would be a silent
        arbitrary choice. This also matches the entity plane's
        ``delete_relationship(tenant, entity_id, relationship_id)``.

        The row is found by listing rather than by ``GetItem``, because the edge
        type is part of the sort key and the caller holds only the id. That is
        cheap and bounded: an asset's edges live in its own partition and are few.

        The claim is released **after** the row is gone rather than before: a crash
        between the two leaves a claim with no edge, which blocks a re-create and is
        visible; the reverse order leaves an edge with no claim, which silently
        permits a second one.
        """
        row = next(
            (
                candidate
                for candidate in self.list_relationships(tenant_id, asset_id)
                if candidate.get("relationship_id") == relationship_id
            ),
            None,
        )
        if row is None:
            return
        edge_type = row.get("edge_type", "")
        self._table.delete_item(
            Key={
                "PK": keys.asset_pk(tenant_id, asset_id),
                "SK": keys.sk_relationship(edge_type, relationship_id),
            }
        )
        from domain.relationship_service import RelationshipUniqueness, uniqueness_for

        if uniqueness_for(edge_type) is RelationshipUniqueness.SINGLE_INSTANCE:
            self._table.delete_item(
                Key={
                    "PK": keys.asset_pk(tenant_id, asset_id),
                    "SK": keys.sk_relationship_claim(edge_type, row.get("target_asset_id", "")),
                }
            )

    def find_relationships_to(self, tenant_id: str, target_asset_id: str) -> list[dict]:
        """GSI1 reverse lookup: relationships pointing at a target (delete-integrity guard)."""
        return self._query_all(
            IndexName="GSI1",
            KeyConditionExpression=Key("GSI1PK").eq(keys.gsi1_refasset(tenant_id, target_asset_id)),
        )

    def find_relationships_to_page(
        self,
        tenant_id: str,
        target_asset_id: str,
        *,
        edge_type: str | None = None,
        limit: int = 100,
        cursor: str | None = None,
    ) -> tuple[list[dict], str | None]:
        """One page of the relationships pointing at a target, newest-key first within
        the page order of GSI1 (``{edge_type}#{source_asset_id}#{relationship_id}``).

        ``edge_type`` narrows the Query by key prefix (no filter), ``limit`` bounds the
        page, and the returned cursor continues it. A live source accrues one incoming
        DERIVED_FROM per derived asset for as long as it is watched, so the unbounded
        :meth:`find_relationships_to` is for integrity guards only (R1).
        """
        condition = Key("GSI1PK").eq(keys.gsi1_refasset(tenant_id, target_asset_id))
        if edge_type:
            condition = condition & Key("GSI1SK").begins_with(f"{edge_type}#")
        kwargs: dict = {"IndexName": "GSI1", "KeyConditionExpression": condition, "Limit": limit}
        if cursor:
            kwargs["ExclusiveStartKey"] = self._decode_page_cursor(cursor)
        resp = self._table.query(**kwargs)
        rows = [_strip_keys(r) for r in resp.get("Items") or []]
        lek = resp.get("LastEvaluatedKey")
        return rows, (self._encode_page_cursor(lek) if lek else None)

    # ------------------------------------------------------------------
    # Producer-owned relationship sets
    # ------------------------------------------------------------------

    def list_relationship_set(
        self, tenant_id: str, asset_id: str, edge_type: str, producer: str
    ) -> list[dict]:
        """The edges of one type from one producer on an asset — one Query on the type's
        ``REL#{type}#`` range, the producer matched in memory (an asset's edges of one type
        are bounded by the set cap, so the read is too)."""
        rows = self._query_all(
            KeyConditionExpression=Key("PK").eq(keys.asset_pk(tenant_id, asset_id))
            & Key("SK").begins_with(f"REL#{edge_type}#")
        )
        return [row for row in rows if row.get("producer") == producer]

    def write_relationship_set(
        self,
        tenant_id: str,
        *,
        puts: Sequence[dict],
        deletes: Sequence[dict],
    ) -> None:
        """Write a set's new and changed edges and delete the ones it no longer lists.

        Multi-instance types only (the route refuses the others), so no claim rows are
        involved and every edge is independent: a batch is enough, and a request that
        fails half way is finished by its retry, which diffs against what landed.
        """
        with self._table.batch_writer() as batch:
            for rel in puts:
                batch.put_item(
                    Item=_clean(
                        {
                            **rel,
                            "PK": keys.asset_pk(tenant_id, rel["source_asset_id"]),
                            "SK": keys.sk_relationship(rel["edge_type"], rel["relationship_id"]),
                            "entity_type": "relationship",
                            "tenant_id": tenant_id,
                            "GSI1PK": keys.gsi1_refasset(tenant_id, rel["target_asset_id"]),
                            "GSI1SK": (
                                f"{rel['edge_type']}#{rel['source_asset_id']}#"
                                f"{rel['relationship_id']}"
                            ),
                        }
                    )
                )
            for rel in deletes:
                batch.delete_item(
                    Key={
                        "PK": keys.asset_pk(tenant_id, rel["source_asset_id"]),
                        "SK": keys.sk_relationship(rel["edge_type"], rel["relationship_id"]),
                    }
                )

    def find_meta_cores(self, tenant_id: str, asset_ids: Sequence[str]) -> dict[str, dict]:
        """The ``META#CORE`` rows among ``asset_ids`` that exist, keyed by asset id.

        Batched (100 keys a request), strongly consistent. ``UnprocessedKeys`` is retried a
        bounded number of times and then RAISES: a caller treating "not returned" as "does
        not exist" would turn throttling into wrong answers.
        """
        from shared_utilities.exceptions import RateLimitedError

        wanted = [
            {"PK": keys.asset_pk(tenant_id, asset_id), "SK": keys.sk_meta_core()}
            for asset_id in dict.fromkeys(a for a in asset_ids if a)
        ]
        dynamodb = _get_dynamodb()
        found: dict[str, dict] = {}
        for start in range(0, len(wanted), 100):
            pending: dict = {
                self._table_name: {"Keys": wanted[start : start + 100], "ConsistentRead": True}
            }
            for _ in range(5):
                response = dynamodb.batch_get_item(RequestItems=pending)
                for item in (response.get("Responses") or {}).get(self._table_name, []):
                    core = _strip_keys(item)
                    found[str(core.get("asset_id") or "")] = core
                pending = response.get("UnprocessedKeys") or {}
                if not pending.get(self._table_name):
                    break
            else:
                raise RateLimitedError(
                    "the assets table is throttling reads; retry the request", retry_after=5
                )
        return found

    # ------------------------------------------------------------------
    # Asset identifiers
    # ------------------------------------------------------------------

    def identifier_items(self, tenant_id: str, asset_id: str, scope: str, value: str) -> list[dict]:
        """The pointer row and its mirror for one identifier, keys stamped."""
        from domain.asset_identifiers import normalise

        normalised = normalise(value)
        common = {
            "tenant_id": tenant_id,
            "asset_id": asset_id,
            "scope": scope,
            "value": value,
            "normalised_value": normalised,
        }
        return [
            {
                **common,
                "PK": keys.identifier_pointer_pk(tenant_id, scope, normalised),
                "SK": keys.sk_identifier_pointer(asset_id),
                "entity_type": "identifier_pointer",
            },
            {
                **common,
                "PK": keys.asset_pk(tenant_id, asset_id),
                "SK": keys.sk_asset_identifier(scope, normalised),
                "entity_type": "asset_identifier",
            },
        ]

    def list_asset_identifiers(self, tenant_id: str, asset_id: str) -> list[dict]:
        """An asset's identifier mirrors (``IDENT#``), every scope."""
        return self._query_all(
            KeyConditionExpression=Key("PK").eq(keys.asset_pk(tenant_id, asset_id))
            & Key("SK").begins_with(keys.sk_asset_identifier_prefix())
        )

    def replace_asset_identifiers(
        self, tenant_id: str, asset_id: str, identifiers: dict[str, list[str]]
    ) -> None:
        """Make each named scope's values exactly the given ones; other scopes are untouched.

        Each identifier's pointer and mirror are written — or deleted — in ONE transaction,
        so a lookup never finds a pointer whose mirror a later replace cannot see (it would
        survive every diff), and a mirror never claims a pointer that is not there. A
        request that fails part way is finished by its retry: the diff reads the mirrors.
        """
        from domain.asset_identifiers import normalise

        current: dict[str, dict[str, dict]] = {}
        for row in self.list_asset_identifiers(tenant_id, asset_id):
            current.setdefault(str(row.get("scope")), {})[str(row.get("normalised_value"))] = row
        pairs: list[list[dict]] = []
        for scope, values in identifiers.items():
            wanted = {normalise(value): value for value in values}
            have = current.get(scope, {})
            for normalised, value in wanted.items():
                row = have.get(normalised)
                if row is None or row.get("value") != value:
                    pairs.append(
                        [
                            {"Put": {"TableName": self._table_name, "Item": self._marshal(item)}}
                            for item in self.identifier_items(tenant_id, asset_id, scope, value)
                        ]
                    )
            for normalised in have.keys() - wanted.keys():
                pairs.append(
                    [
                        {"Delete": {"TableName": self._table_name, "Key": self._marshal(key)}}
                        for key in (
                            {
                                "PK": keys.identifier_pointer_pk(tenant_id, scope, normalised),
                                "SK": keys.sk_identifier_pointer(asset_id),
                            },
                            {
                                "PK": keys.asset_pk(tenant_id, asset_id),
                                "SK": keys.sk_asset_identifier(scope, normalised),
                            },
                        )
                    ]
                )
        # 50 pairs = 100 items, the TransactWriteItems ceiling; a pair never straddles two.
        for start in range(0, len(pairs), 50):
            self._ll_client.transact_write_items(
                TransactItems=[item for pair in pairs[start : start + 50] for item in pair]
            )

    def lookup_identifiers(
        self, tenant_id: str, scope: str, normalised_values: Sequence[str]
    ) -> dict[str, list[dict]]:
        """The pointer rows for each normalised value of one scope (one Query a value)."""
        return {
            value: self._query_all(
                KeyConditionExpression=Key("PK").eq(
                    keys.identifier_pointer_pk(tenant_id, scope, value)
                )
            )
            for value in dict.fromkeys(normalised_values)
        }

    # ------------------------------------------------------------------
    # GSI1 reverse lookups (ingest hot path + dedup)
    # ------------------------------------------------------------------

    def find_by_location(self, tenant_id: str, provider: str, uri: str) -> dict | None:
        """Strongly-consistent by-location identity resolution via the base-table LOCPTR.

        Returns a Location-shaped dict (``PK`` / ``SK`` / ``representation_id`` /
        ``component_id`` / ``location_id`` / ``content_hash`` / ``provider`` / ``uri`` /
        ``connector_id``) so callers (the ``register_asset`` decision path and the
        ``lookup_by_location`` endpoint) stay source-compatible while GSI1 LOC# is retired.
        """
        ptr = self.find_locptr(tenant_id, provider, uri)
        if not ptr:
            return None
        if ptr.get("pending_review"):
            # A quarantined duplicate-review candidate holds this uri — there is no
            # Location row yet. Surface the pointer so the caller resolves an idempotent no_op.
            return ptr
        # The pointer resolves identity; the live Location row carries current attributes
        # (storage_class, content_hash) that the NO_OP storage-class reconcile relies on.
        # Both are written atomically at mint, so a pointer hit implies the row exists.
        resp = self._table.get_item(
            Key={
                "PK": keys.asset_pk(tenant_id, ptr["asset_id"]),
                "SK": keys.sk_location(
                    ptr.get("representation_id"),
                    ptr.get("component_id"),
                    ptr.get("location_id"),
                ),
            },
            ConsistentRead=True,
        )
        # Deliberately key-shaped (documented above): PK/SK are part of the
        # Location-shaped contract — callers derive asset ids from PK. The raw
        # item is never serialized into API responses.
        location_item = resp.get("Item")
        return location_item

    def find_components_by_hash(self, tenant_id: str, algorithm: str, value: str) -> list[dict]:
        """GSI1 lookup of Component rows by content hash (by-checksum, dedup)."""
        return self._query_all(
            IndexName="GSI1",
            KeyConditionExpression=Key("GSI1PK").eq(keys.gsi1_hash(tenant_id, algorithm, value)),
        )
