"""Which Collections events a table-stream record produces — pure Python, no AWS imports.

The relay reads the table stream with both images and calls :func:`classify` for each record.
The events come from comparing the old and the new image of the row, never from what the
writer meant, so every writer is covered and a service write never publishes.

=========================  ==============================================================
Row                        Events
=========================  ==============================================================
core, inserted             ``CollectionCreated``, ``CollectionAccessChanged``, and one
                           ``CollectionGranted`` per user or team grant it was created with
core, modified             ``CollectionUpdated`` (name, description, metadata, type or cover
                           changed), ``CollectionMoved`` (parent changed),
                           ``CollectionDeleted`` / ``CollectionRecovered`` (status),
                           ``CollectionOwnerChanged``, ``CollectionGranted`` /
                           ``CollectionGrantRevoked`` (grant map keys), and
                           ``CollectionAccessChanged`` when status, owner, parent, path,
                           ``inherit`` or any grant's level or expiry changed
core, removed (purge)      ``CollectionPurged`` and ``CollectionAccessChanged`` with
                           ``status = purged``
item, any write            ``CollectionItemAdded`` or ``CollectionItemRemoved``, only when
                           the item's *presence* changed (an inclusion and not excluded)
rule, written              ``CollectionRuleStateChanged`` when the state or ``rule_version``
                           changed, or the row is new
rule, removed              a final ``CollectionRuleStateChanged`` with state ``deleted``
=========================  ==============================================================

Each record also carries *realtime signals* (:mod:`domain.realtime`), which the relay coalesces
per batch into messages. They are not events and have no schema:

=========================  ==============================================================
Row                        Signals
=========================  ==============================================================
core                       ``tenant`` when any event above was produced, or the automatic
                           cover changed (a list may show it)
item                       ``membership`` when presence changed, ``order`` when a present
                           item's ``order_key`` changed
rule                       ``rule_state`` when ``CollectionRuleStateChanged`` was produced
=========================  ==============================================================

A tenant-wide grant never produces ``CollectionGranted``: nobody is notified. Its removal
produces ``CollectionGrantRevoked`` for the audit trail, and either way the change reaches Auth
through ``CollectionAccessChanged``.

A removed row's version is its last version plus one, the same convention as the indexer's
delete: the event outranks every write the row ever made.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from domain import events as ev
from domain import realtime as rt
from domain.index_documents import (
    NotACollectionRow,
    UnprocessableRow,
    plain_row,
    tenant_of_partition,
)
from domain.keys import (
    CORE_SK,
    ITEM_SK_PREFIX,
    RULE_SK_PREFIX,
    collection_id_from_pk,
    is_other_partition,
)
from domain.models import MANUAL_INCLUSION, Collection, Item, ItemKind, Rule
from pydantic import ValidationError

__all__ = ["Classified", "NotACollectionRow", "UnprocessableRow", "classify"]

_INSERT = "INSERT"
_REMOVE = "REMOVE"
#: The state of the final ``CollectionRuleStateChanged``: the rule row is gone.
RULE_DELETED = "deleted"

#: Core-row fields whose change is a ``CollectionUpdated``.
_UPDATE_FIELDS = ("name", "description", "metadata", "type_id", "cover")

_GRANT_MAPS = (("user", "users"), ("team", "teams"), ("tenant", "tenant"))


@dataclass(frozen=True)
class Classified:
    """The events of one stream record, in the order they must reach the bus."""

    sequence: str
    tenant_id: str
    collection_id: str
    events: list[ev.DomainEvent]
    #: What the record signals to realtime subscribers (see :mod:`domain.realtime`).
    signals: frozenset[str] = frozenset()
    #: The record's creation time (ISO-8601 UTC), the timestamp of its realtime messages.
    timestamp: str = ""


def classify(record: dict[str, Any]) -> Classified:
    """The events a stream record produces. Raises :class:`UnprocessableRow` when it is not
    a Collections row this relay understands (retrying cannot fix it), and its subclass
    :class:`NotACollectionRow` for a valid row of the table that announces nothing (a type)."""
    dynamodb = record.get("dynamodb") or {}
    sequence = dynamodb.get("SequenceNumber")
    if not sequence:
        raise UnprocessableRow("stream record has no sequence number")
    old = plain_row(dynamodb["OldImage"]) if dynamodb.get("OldImage") else None
    new = plain_row(dynamodb["NewImage"]) if dynamodb.get("NewImage") else None
    if record.get("eventName") == _INSERT:
        old = None
    if record.get("eventName") == _REMOVE:
        new = None
    row = new or old
    if row is None:
        raise UnprocessableRow("stream record has no image")
    pk, sk = row.get("PK"), row.get("SK")
    if not isinstance(pk, str) or not isinstance(sk, str):
        raise UnprocessableRow("row has no PK or SK")
    tenant_id = tenant_of_partition(pk)
    if is_other_partition(pk):
        raise NotACollectionRow("the row is not a collection's")
    try:
        collection_id = collection_id_from_pk(pk)
    except ValueError as error:
        raise UnprocessableRow(str(error)) from error
    if not tenant_id:
        raise UnprocessableRow("PK has no tenant")
    stamp = ev.Stamp(
        tenant_id=tenant_id,
        collection_id=collection_id,
        timestamp=_timestamp(dynamodb, row),
        row_key=f"{pk}|{sk}",
    )
    try:
        if sk == CORE_SK:
            events = _core(stamp, old, new)
        elif sk.startswith(ITEM_SK_PREFIX):
            events = _item(stamp, old, new)
        elif sk.startswith(RULE_SK_PREFIX):
            events = _rule(stamp, sequence, old, new)
        else:
            raise UnprocessableRow("SK is not a core, item or rule row")
    except ValidationError as error:
        raise UnprocessableRow(f"row does not parse: {error}") from error
    name = str(row.get("name") or "") if sk == CORE_SK else ""
    events = [ev.with_activity(event, name) for event in events]
    return Classified(
        sequence,
        tenant_id,
        collection_id,
        events,
        _signals(sk, old, new, events),
        stamp.timestamp,
    )


def _signals(
    sk: str, old: dict[str, Any] | None, new: dict[str, Any] | None, events: list[ev.DomainEvent]
) -> frozenset[str]:
    """What the record tells realtime subscribers. Data-free: only that something changed."""
    if sk == CORE_SK:
        auto_changed = (
            old is not None
            and new is not None
            and old.get("auto_cover", []) != new.get("auto_cover", [])
        )
        return frozenset({rt.SIGNAL_TENANT}) if events or auto_changed else frozenset()
    if sk.startswith(ITEM_SK_PREFIX):
        if any(
            e.detail_type in (ev.COLLECTION_ITEM_ADDED, ev.COLLECTION_ITEM_REMOVED) for e in events
        ):
            return frozenset({rt.SIGNAL_MEMBERSHIP})
        if (
            old is not None
            and new is not None
            and Item.model_validate(old).present
            and Item.model_validate(new).present
            and old.get("order_key") != new.get("order_key")
        ):
            return frozenset({rt.SIGNAL_ORDER})
        return frozenset()
    if any(e.detail_type == ev.COLLECTION_RULE_STATE_CHANGED for e in events):
        return frozenset({rt.SIGNAL_RULE_STATE})
    return frozenset()


def _timestamp(dynamodb: dict[str, Any], row: dict[str, Any]) -> str:
    created = dynamodb.get("ApproximateCreationDateTime")
    if created is not None:
        moment = datetime.fromtimestamp(float(created), UTC)
        return moment.isoformat().replace("+00:00", "Z")
    updated = row.get("updated_at")
    if isinstance(updated, str) and updated:
        return updated
    raise UnprocessableRow("record has no creation time")


# --- Core rows ------------------------------------------------------------------------


def _core(
    stamp: ev.Stamp, old_row: dict[str, Any] | None, new_row: dict[str, Any] | None
) -> list[ev.DomainEvent]:
    if new_row is None:
        assert old_row is not None
        return _purged(stamp, old_row)

    new = Collection.model_validate(new_row)
    old = Collection.model_validate(old_row) if old_row is not None else None
    version = new.version
    actor = new.updated_by
    out: list[ev.DomainEvent] = []

    if old is None:
        out.append(
            ev.collection_created(
                stamp,
                version=version,
                owner=new.owner.model_dump(mode="json"),
                parent_id=new.parent_id,
                type_id=new.type_id,
                performed_by=new.created_by,
            )
        )
    else:
        changed = [f for f in _UPDATE_FIELDS if getattr(old, f) != getattr(new, f)]
        if changed:
            out.append(
                ev.collection_updated(
                    stamp,
                    version=version,
                    owner=new.owner.model_dump(mode="json"),
                    type_id=new.type_id,
                    changed_fields=changed,
                    performed_by=actor,
                )
            )
        if old.parent_id != new.parent_id:
            out.append(
                ev.collection_moved(
                    stamp,
                    version=version,
                    old_parent_id=old.parent_id,
                    new_parent_id=new.parent_id,
                    path_version=new.path_version,
                    performed_by=actor,
                )
            )
        if old.status != new.status:
            if new.status.value == "deleted":
                out.append(
                    ev.collection_deleted(
                        stamp,
                        version=version,
                        deleted_at=new.deleted_at or new.updated_at,
                        performed_by=new.deleted_by or actor,
                    )
                )
            elif old.status.value == "deleted":
                out.append(
                    ev.collection_recovered(
                        stamp, version=version, recovered_at=new.updated_at, performed_by=actor
                    )
                )
        if old.owner != new.owner:
            out.append(
                ev.collection_owner_changed(
                    stamp,
                    version=version,
                    old_owner=old.owner.model_dump(mode="json"),
                    new_owner=new.owner.model_dump(mode="json"),
                    reason=str(new_row.get("owner_change_reason") or "transfer"),
                    performed_by=actor,
                )
            )

    out.extend(_grant_events(stamp, old, new, _revoked_reason(new_row)))
    if old is None or _access_facts(old) != _access_facts(new):
        out.append(_access_event(stamp, new))
    return out


def _grants_dump(collection: Collection) -> dict[str, Any]:
    return collection.grants.model_dump(mode="json", exclude_none=True)


def _access_facts(collection: Collection) -> tuple[Any, ...]:
    return (
        collection.status,
        collection.owner,
        collection.parent_id,
        tuple(collection.path),
        collection.path_version,
        collection.inherit,
        ev.wire_grants(_grants_dump(collection)),
        collection.path_rewrite_blocked is True,
    )


def _access_event(stamp: ev.Stamp, collection: Collection) -> ev.DomainEvent:
    return ev.collection_access_changed(
        stamp,
        version=collection.version,
        status=collection.status.value,
        owner=collection.owner.model_dump(mode="json"),
        parent_id=collection.parent_id,
        path=collection.path,
        path_version=collection.path_version,
        inherit=collection.inherit,
        grants=_grants_dump(collection),
        path_rewrite_blocked=collection.path_rewrite_blocked is True,
    )


def _purged(stamp: ev.Stamp, old_row: dict[str, Any]) -> list[ev.DomainEvent]:
    old = Collection.model_validate(old_row)
    version = old.version + 1
    # A deleted row is the deletion root. A descendant removed with it names its root in
    # ``purge_root_id`` when the purge worker stamps one; without it the collection is its own.
    root_id = (
        stamp.collection_id
        if old.status.value == "deleted"
        else str(old_row.get("purge_root_id") or stamp.collection_id)
    )
    purged = old.model_copy(update={"version": version})
    return [
        ev.collection_purged(stamp, version=version, root_id=root_id),
        ev.collection_access_changed(
            stamp,
            version=version,
            status=ev.STATUS_PURGED,
            owner=purged.owner.model_dump(mode="json"),
            parent_id=purged.parent_id,
            path=purged.path,
            path_version=purged.path_version,
            inherit=purged.inherit,
            grants=_grants_dump(purged),
        ),
    ]


#: Why a grant left, as the writer that removed it records it. Any other value is ``manual``.
_REVOKE_REASONS = frozenset({"member_removed", "user_deleted", "team_deleted"})


def _revoked_reason(new_row: dict[str, Any]) -> str:
    """The reason the update that removed a grant stored on the core row."""
    stored = new_row.get("last_grant_revoked_reason")
    return stored if stored in _REVOKE_REASONS else "manual"


def _grant_events(
    stamp: ev.Stamp, old: Collection | None, new: Collection, revoked_reason: str
) -> list[ev.DomainEvent]:
    out: list[ev.DomainEvent] = []
    for kind, attribute in _GRANT_MAPS:
        before = getattr(old.grants, attribute) if old else {}
        after = getattr(new.grants, attribute)
        for grantee_id, grant in after.items():
            held = before.get(grantee_id)
            if kind == "tenant":
                continue  # a tenant-wide grant notifies no one
            if held is None or (held.level, held.expires_at) != (grant.level, grant.expires_at):
                out.append(
                    ev.collection_granted(
                        stamp,
                        version=new.version,
                        collection_name=new.name,
                        grantee_kind=kind,
                        grantee_id=grantee_id,
                        level=grant.level.value,
                        expires_at=grant.expires_at,
                        granted_by=grant.granted_by,
                    )
                )
        for grantee_id in before:
            if grantee_id not in after:
                out.append(
                    ev.collection_grant_revoked(
                        stamp,
                        version=new.version,
                        collection_name=new.name,
                        grantee_kind=kind,
                        grantee_id=grantee_id,
                        revoked_by=new.updated_by,
                        reason=revoked_reason,
                    )
                )
    return out


# --- Item rows ------------------------------------------------------------------------


def _item_ref(item: Item) -> dict[str, Any]:
    if item.ref:
        return dict(item.ref)
    prefix, _, ident = item.ref_key.partition("#")
    if prefix == "ASSET" and ident:
        return {"kind": "asset", "assetId": ident}
    if prefix == "ENTITY" and ident:
        return {"kind": "entity", "entityId": ident}
    raise UnprocessableRow(f"item {item.ref_key!r} has no ref")


def _via(inclusion_ids: set[str]) -> str:
    """``manual`` when a hand-made inclusion is among them, else ``rule:{ruleId}``."""
    if MANUAL_INCLUSION in inclusion_ids or not inclusion_ids:
        return "manual"
    return sorted(inclusion_ids)[0]


def _item(
    stamp: ev.Stamp, old_row: dict[str, Any] | None, new_row: dict[str, Any] | None
) -> list[ev.DomainEvent]:
    old = Item.model_validate(old_row) if old_row is not None else None
    new = Item.model_validate(new_row) if new_row is not None else None
    was = old is not None and old.present
    now = new is not None and new.present
    if was == now:
        return []
    subject = new or old
    assert subject is not None
    ref = _item_ref(subject)
    asset_id = None if subject.kind is ItemKind.ENTITY else ref.get("assetId")
    before = set(old.inclusions) if old else set()
    after = set(new.inclusions) if new else set()
    if now:
        assert new is not None
        gained = after - before
        return [
            ev.collection_item_added(
                stamp,
                item_version=new.item_version,
                ref=ref,
                ref_key=new.ref_key,
                kind=new.kind.value,
                asset_id=asset_id,
                added_via=_via(gained or after),
                added_by=new.updated_by,
            )
        ]
    assert old is not None
    lost = before - after
    return [
        ev.collection_item_removed(
            stamp,
            item_version=new.item_version if new else old.item_version + 1,
            ref=ref,
            ref_key=old.ref_key,
            kind=old.kind.value,
            asset_id=asset_id,
            removed_via=_via(lost or before),
            removed_by=(new or old).updated_by,
        )
    ]


# --- Rule rows ------------------------------------------------------------------------


def _backfill(rule: Rule) -> dict[str, Any] | None:
    out: dict[str, Any] = {}
    if rule.backfill_id:
        out["backfillId"] = rule.backfill_id
    last = rule.last_backfill or {}
    hits = last.get("hit_count", last.get("hitCount"))
    if isinstance(hits, int) and not isinstance(hits, bool) and hits >= 0:
        out["hitCount"] = hits
    completed = last.get("completed_at", last.get("completedAt"))
    if isinstance(completed, str) and completed:
        out["completedAt"] = completed
    return out or None


def _rule(
    stamp: ev.Stamp, sequence: str, old_row: dict[str, Any] | None, new_row: dict[str, Any] | None
) -> list[ev.DomainEvent]:
    if new_row is None:
        if old_row is None:
            return []
        gone = Rule.model_validate(old_row)
        return [
            ev.collection_rule_state_changed(
                stamp,
                sequence=sequence,
                rule_id=gone.rule_id,
                rule_version=gone.rule_version,
                state=RULE_DELETED,
                backfill=None,
            )
        ]
    new = Rule.model_validate(new_row)
    old = Rule.model_validate(old_row) if old_row is not None else None
    if old is not None and (old.state, old.rule_version) == (new.state, new.rule_version):
        return []
    return [
        ev.collection_rule_state_changed(
            stamp,
            sequence=sequence,
            rule_id=new.rule_id,
            rule_version=new.rule_version,
            state=new.state.value,
            backfill=_backfill(new),
        )
    ]
