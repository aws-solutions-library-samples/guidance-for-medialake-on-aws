"""The Collections relay: stream records in, schema-valid events out.

Rows are the ones the repositories write (``model_dump`` plus keys), turned into stream records
with both images, so the classifier sees what the real stream carries. Every built event is
validated against its JSON schema in ``contracts/events/`` through the shared registry, so a
schema edit or a builder drift fails here.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from boto3.dynamodb.types import TypeSerializer
from domain import events as ev
from domain import keys
from domain import realtime as rt
from domain.models import (
    Collection,
    Grant,
    GranteeKind,
    GrantLevel,
    Grants,
    Inclusion,
    Item,
    ItemKind,
    Owner,
    OwnerKind,
    Rule,
    RuleState,
)
from domain.stream_events import NotACollectionRow, UnprocessableRow, classify
from infra.stream_relay import process_batch
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

ROOT = Path(__file__).resolve().parents[3]
EVENTS_DIR = ROOT / "contracts" / "events"
TENANT = "tenant-1"
CREATED_AT = 1_780_000_000.0  # ApproximateCreationDateTime
T0 = "2026-01-01T00:00:00Z"

_SERIALIZER = TypeSerializer()


# --- Schemas ----------------------------------------------------------------------------


def _registry() -> Registry:
    resources = []
    for path in sorted(EVENTS_DIR.glob("*.schema.json")):
        contents = json.loads(path.read_text())
        resources.append((contents["$id"], Resource(contents=contents, specification=DRAFT202012)))
    return Registry().with_resources(resources)


_REGISTRY = _registry()
_FILES = {
    ev.COLLECTION_CREATED: "collection-created",
    ev.COLLECTION_UPDATED: "collection-updated",
    ev.COLLECTION_MOVED: "collection-moved",
    ev.COLLECTION_DELETED: "collection-deleted",
    ev.COLLECTION_RECOVERED: "collection-recovered",
    ev.COLLECTION_PURGED: "collection-purged",
    ev.COLLECTION_ACCESS_CHANGED: "collection-access-changed",
    ev.COLLECTION_GRANTED: "collection-granted",
    ev.COLLECTION_GRANT_REVOKED: "collection-grant-revoked",
    ev.COLLECTION_OWNER_CHANGED: "collection-owner-changed",
    ev.COLLECTION_ITEM_ADDED: "collection-item-added",
    ev.COLLECTION_ITEM_REMOVED: "collection-item-removed",
    ev.COLLECTION_RULE_STATE_CHANGED: "collection-rule-state-changed",
}
_VALIDATORS = {
    detail_type: Draft202012Validator(
        json.loads((EVENTS_DIR / f"{name}.schema.json").read_text()),
        registry=_REGISTRY,
        format_checker=Draft202012Validator.FORMAT_CHECKER,
    )
    for detail_type, name in _FILES.items()
}


def assert_valid(event: ev.DomainEvent) -> None:
    """The event, in the envelope EventBridge delivers, satisfies its schema."""
    envelope = {
        "detail-type": event.detail_type,
        "source": event.source,
        "detail": event.detail,
    }
    errors = [e.message for e in _VALIDATORS[event.detail_type].iter_errors(envelope)]
    assert not errors, f"{event.detail_type}: {errors}\n{json.dumps(event.detail, indent=1)}"


# --- Rows and records -------------------------------------------------------------------


def core(collection_id: str = "c1", **fields: Any) -> dict[str, Any]:
    model = Collection(
        tenant_id=TENANT,
        collection_id=collection_id,
        name=fields.pop("name", "Campaign"),
        owner=fields.pop("owner", Owner(kind=OwnerKind.USER, id="u1")),
        created_by="u1",
        updated_by=fields.pop("updated_by", "u1"),
        created_at=T0,
        updated_at=fields.pop("updated_at", T0),
        **fields,
    )
    return {
        "PK": keys.collection_pk(TENANT, collection_id),
        "SK": keys.CORE_SK,
        **model.model_dump(mode="json", exclude_none=True),
    }


def item(
    ref_key: str = "ASSET#a1",
    *,
    inclusions: tuple[str, ...] = ("manual",),
    excluded: bool = False,
    version: int = 1,
    kind: ItemKind = ItemKind.ASSET,
    ref: dict[str, Any] | None = None,
    collection_id: str = "c1",
    order_key: str = "m",
) -> dict[str, Any]:
    model = Item(
        tenant_id=TENANT,
        collection_id=collection_id,
        kind=kind,
        ref_key=ref_key,
        ref=ref if ref is not None else {"kind": "asset", "assetId": ref_key.split("#")[1]},
        inclusions={i: Inclusion(added_at=T0) for i in inclusions},
        excluded=excluded,
        order_key=order_key,
        item_version=version,
        created_by="u1",
        updated_by="u2",
        created_at=T0,
        updated_at=T0,
    )
    return {
        "PK": keys.collection_pk(TENANT, collection_id),
        "SK": keys.item_sk(ref_key),
        **model.model_dump(mode="json", exclude_none=True),
    }


def rule(state: RuleState = RuleState.PENDING, version: int = 1, **fields: Any) -> dict[str, Any]:
    model = Rule(
        tenant_id=TENANT,
        collection_id="c1",
        rule_id="r1",
        document={"query": "x"},
        rule_version=version,
        state=state,
        created_by="u1",
        updated_by="u1",
        created_at=T0,
        updated_at=T0,
        **fields,
    )
    return {
        "PK": keys.collection_pk(TENANT, "c1"),
        "SK": keys.rule_sk("r1"),
        **model.model_dump(mode="json", exclude_none=True),
    }


def image(row: dict[str, Any]) -> dict[str, Any]:
    return {k: _SERIALIZER.serialize(v) for k, v in json.loads(json.dumps(row)).items()}


_sequence = iter(range(1, 10**9))


def record(old: dict[str, Any] | None, new: dict[str, Any] | None) -> dict[str, Any]:
    name = "INSERT" if old is None else "REMOVE" if new is None else "MODIFY"
    row = new or old
    assert row is not None
    body: dict[str, Any] = {
        "Keys": {"PK": {"S": row["PK"]}, "SK": {"S": row["SK"]}},
        "SequenceNumber": f"{next(_sequence):020d}",
        "ApproximateCreationDateTime": CREATED_AT,
    }
    if old is not None:
        body["OldImage"] = image(old)
    if new is not None:
        body["NewImage"] = image(new)
    return {"eventName": name, "dynamodb": body}


def types_of(rec: dict[str, Any]) -> list[str]:
    result = classify(rec)
    for event in result.events:
        assert_valid(event)
    return [e.detail_type for e in result.events]


def events_of(rec: dict[str, Any]) -> dict[str, ev.DomainEvent]:
    return {e.detail_type: e for e in classify(rec).events}


def grant(grantee_id: str, level: GrantLevel = GrantLevel.VIEWER, kind=GranteeKind.USER, **f):
    return Grant(grantee_kind=kind, grantee_id=grantee_id, level=level, granted_by="u1", **f)


# --- Core rows --------------------------------------------------------------------------


class TestCollectionLifecycle:
    def test_insert_creates_and_publishes_access_facts(self):
        out = events_of(record(None, core()))
        assert list(out) == [ev.COLLECTION_CREATED, ev.COLLECTION_ACCESS_CHANGED]
        for e in out.values():
            assert_valid(e)
        created = out[ev.COLLECTION_CREATED].detail
        assert created["version"] == 1
        assert created["owner"] == {"kind": "user", "id": "u1"}
        assert created["parent_id"] is None
        assert out[ev.COLLECTION_ACCESS_CHANGED].detail["status"] == "active"

    def test_insert_with_grants_notifies_each_user_and_team_but_not_the_tenant(self):
        grants = Grants(
            users={"u2": grant("u2", GrantLevel.EDITOR)},
            teams={"t1": grant("t1", kind=GranteeKind.TEAM)},
            tenant={"tenant-1": grant("tenant-1", kind=GranteeKind.TENANT)},
        )
        rec = record(None, core(grants=grants))
        granted = [e for e in classify(rec).events if e.detail_type == ev.COLLECTION_GRANTED]
        assert {(e.detail["grantee"]["kind"], e.detail["grantee"]["id"]) for e in granted} == {
            ("user", "u2"),
            ("team", "t1"),
        }
        assert all(e.detail["collection_name"] == "Campaign" for e in granted)
        types_of(rec)

    def test_update_of_own_fields_names_the_changed_fields(self):
        old = core()
        new = core(name="Renamed", metadata={"k": 1}, version=2, updated_by="u9")
        out = events_of(record(old, new))
        assert list(out) == [ev.COLLECTION_UPDATED]
        assert_valid(out[ev.COLLECTION_UPDATED])
        assert out[ev.COLLECTION_UPDATED].detail["changed_fields"] == ["metadata", "name"]
        assert out[ev.COLLECTION_UPDATED].detail["performed_by"] == "u9"

    def test_a_write_that_changes_only_bookkeeping_publishes_nothing(self):
        assert types_of(record(core(), core(version=2, updated_at="2026-02-01T00:00:00Z"))) == []

    def test_move_carries_both_parents_and_the_path_version(self):
        old = core(parent_id="p1", path=["p1"])
        new = core(parent_id=None, path=[], path_version=1, version=2)
        out = events_of(record(old, new))
        assert list(out) == [ev.COLLECTION_MOVED, ev.COLLECTION_ACCESS_CHANGED]
        for e in out.values():
            assert_valid(e)
        moved = out[ev.COLLECTION_MOVED].detail
        assert (moved["old_parent_id"], moved["new_parent_id"]) == ("p1", None)
        assert moved["pathVersion"] == 1
        access = out[ev.COLLECTION_ACCESS_CHANGED].detail
        assert access["parent_id"] is None and access["path"] == []

    def test_path_only_rewrite_is_an_access_change_with_the_bumped_path_version(self):
        old = core(parent_id="p1", path=["g", "p1"], path_version=1)
        new = core(parent_id="p1", path=["h", "p1"], path_version=2, version=2)
        out = events_of(record(old, new))
        assert list(out) == [ev.COLLECTION_ACCESS_CHANGED]
        assert_valid(out[ev.COLLECTION_ACCESS_CHANGED])
        assert out[ev.COLLECTION_ACCESS_CHANGED].detail["pathVersion"] == 2
        assert out[ev.COLLECTION_ACCESS_CHANGED].detail["path"] == ["h", "p1"]

    def test_delete_and_recover(self):
        active = core()
        deleted = core(status="deleted", deleted_at="2026-03-01T00:00:00Z", version=2)
        out = events_of(record(active, deleted))
        assert list(out) == [ev.COLLECTION_DELETED, ev.COLLECTION_ACCESS_CHANGED]
        for e in out.values():
            assert_valid(e)
        assert out[ev.COLLECTION_DELETED].detail["root_id"] == "c1"
        assert out[ev.COLLECTION_DELETED].detail["purge_at"] == "2026-03-31T00:00:00Z"
        assert out[ev.COLLECTION_ACCESS_CHANGED].detail["status"] == "deleted"

        recovered = core(version=3, updated_at="2026-03-02T00:00:00Z")
        out = events_of(record(deleted, recovered))
        assert list(out) == [ev.COLLECTION_RECOVERED, ev.COLLECTION_ACCESS_CHANGED]
        for e in out.values():
            assert_valid(e)
        assert out[ev.COLLECTION_RECOVERED].detail["recovered_at"] == "2026-03-02T00:00:00Z"
        assert out[ev.COLLECTION_RECOVERED].detail["version"] == 3

    def test_purge_of_a_root_removes_the_row(self):
        deleted = core(status="deleted", deleted_at="2026-03-01T00:00:00Z", version=4)
        out = events_of(record(deleted, None))
        assert list(out) == [ev.COLLECTION_PURGED, ev.COLLECTION_ACCESS_CHANGED]
        for e in out.values():
            assert_valid(e)
        assert out[ev.COLLECTION_PURGED].detail["root_id"] == "c1"
        access = out[ev.COLLECTION_ACCESS_CHANGED].detail
        assert access["status"] == "purged"
        assert access["version"] == 5  # outranks every write the row made

    def test_purge_of_a_descendant_names_its_root_when_the_worker_stamped_one(self):
        row = core("c2", parent_id="c1", path=["c1"])
        row["purge_root_id"] = "c1"
        assert events_of(record(row, None))[ev.COLLECTION_PURGED].detail["root_id"] == "c1"


class TestAccessChanged:
    @pytest.mark.parametrize(
        ("field", "old", "new"),
        [
            ("inherit", {"inherit": True}, {"inherit": False}),
            ("owner", {}, {"owner": Owner(kind=OwnerKind.TEAM, id="t9")}),
            (
                "grants",
                {},
                {"grants": Grants(users={"u2": grant("u2", GrantLevel.ADMIN)})},
            ),
            (
                "grant level",
                {"grants": Grants(users={"u2": grant("u2")})},
                {"grants": Grants(users={"u2": grant("u2", GrantLevel.EDITOR)})},
            ),
            (
                "grant expiry",
                {"grants": Grants(users={"u2": grant("u2")})},
                {"grants": Grants(users={"u2": grant("u2", expires_at="2027-01-01T00:00:00Z")})},
            ),
        ],
    )
    def test_each_access_field_triggers_it(self, field, old, new):
        out = events_of(record(core(**old), core(version=2, **new)))
        assert ev.COLLECTION_ACCESS_CHANGED in out, field
        for e in out.values():
            assert_valid(e)

    def test_it_carries_the_full_version_stamped_facts(self):
        grants = Grants(
            users={"u2": grant("u2", GrantLevel.EDITOR, expires_at="2027-01-01T00:00:00Z")},
            tenant={"tenant-1": grant("tenant-1", kind=GranteeKind.TENANT)},
        )
        new = core(
            version=7, grants=grants, inherit=False, parent_id="p", path=["p"], path_version=3
        )
        detail = events_of(record(core(version=6), new))[ev.COLLECTION_ACCESS_CHANGED].detail
        assert detail["version"] == 7
        assert detail["inherit"] is False
        assert detail["owner"] == {"kind": "user", "id": "u1"}
        assert detail["grants"] == {
            "users": {"u2": {"level": "editor", "expiresAt": "2027-01-01T00:00:00Z"}},
            "teams": {},
            "tenant": {"tenant-1": {"level": "viewer"}},
        }

    def test_a_change_to_a_non_access_field_does_not_trigger_it(self):
        out = events_of(record(core(), core(name="x", version=2)))
        assert ev.COLLECTION_ACCESS_CHANGED not in out


class TestGrants:
    def test_a_new_user_grant_notifies_the_one_grantee(self):
        new = core(version=2, grants=Grants(users={"u2": grant("u2", GrantLevel.CONTRIBUTOR)}))
        out = events_of(record(core(), new))
        granted = out[ev.COLLECTION_GRANTED].detail
        assert granted["grantee"] == {"kind": "user", "id": "u2"}
        assert granted["level"] == "contributor"
        assert granted["collection_name"] == "Campaign"
        assert granted["granted_by"] == "u1"
        types_of(record(core(), new))

    def test_a_tenant_wide_grant_emits_no_notification_event(self):
        grants = Grants(tenant={"tenant-1": grant("tenant-1", kind=GranteeKind.TENANT)})
        out = events_of(record(core(), core(version=2, grants=grants)))
        assert ev.COLLECTION_GRANTED not in out
        assert ev.COLLECTION_ACCESS_CHANGED in out

    def test_a_level_change_is_a_new_grant_event(self):
        old = core(grants=Grants(users={"u2": grant("u2")}))
        new = core(version=2, grants=Grants(users={"u2": grant("u2", GrantLevel.EDITOR)}))
        assert events_of(record(old, new))[ev.COLLECTION_GRANTED].detail["level"] == "editor"

    def test_an_unchanged_grant_emits_nothing(self):
        both = Grants(users={"u2": grant("u2")})
        out = events_of(record(core(grants=both), core(version=2, name="x", grants=both)))
        assert ev.COLLECTION_GRANTED not in out and ev.COLLECTION_GRANT_REVOKED not in out

    def test_a_removed_grant_is_revoked_per_grantee(self):
        old = core(
            grants=Grants(
                users={"u2": grant("u2"), "u3": grant("u3")},
                teams={"t1": grant("t1", kind=GranteeKind.TEAM)},
            )
        )
        new = core(version=2, updated_by="admin", grants=Grants(users={"u3": grant("u3")}))
        rec = record(old, new)
        revoked = [e for e in classify(rec).events if e.detail_type == ev.COLLECTION_GRANT_REVOKED]
        assert {(e.detail["grantee"]["kind"], e.detail["grantee"]["id"]) for e in revoked} == {
            ("user", "u2"),
            ("team", "t1"),
        }
        assert {e.detail["revoked_by"] for e in revoked} == {"admin"}
        assert {e.detail["reason"] for e in revoked} == {"manual"}
        assert len({e.event_id for e in revoked}) == 2
        types_of(rec)

    def test_a_tenant_wide_revoke_is_recorded_for_audit(self):
        old = core(grants=Grants(tenant={"tenant-1": grant("tenant-1", kind=GranteeKind.TENANT)}))
        out = events_of(record(old, core(version=2)))
        assert out[ev.COLLECTION_GRANT_REVOKED].detail["grantee"]["kind"] == "tenant"
        assert_valid(out[ev.COLLECTION_GRANT_REVOKED])

    @pytest.mark.parametrize("reason", ["member_removed", "user_deleted", "team_deleted"])
    def test_the_writer_may_name_the_reason(self, reason):
        old = core(grants=Grants(users={"u2": grant("u2")}))
        new = core(version=2)
        new["last_grant_revoked_reason"] = reason
        out = events_of(record(old, new))
        assert out[ev.COLLECTION_GRANT_REVOKED].detail["reason"] == reason
        assert_valid(out[ev.COLLECTION_GRANT_REVOKED])

    def test_an_unknown_reason_is_manual(self):
        old = core(grants=Grants(users={"u2": grant("u2")}))
        new = core(version=2)
        new["last_grant_revoked_reason"] = "expired"
        assert events_of(record(old, new))[ev.COLLECTION_GRANT_REVOKED].detail["reason"] == "manual"

    def test_a_removed_expired_grant_is_a_manual_revoke(self):
        old = core(grants=Grants(users={"u2": grant("u2", expires_at="2020-01-01T00:00:00Z")}))
        out = events_of(record(old, core(version=2)))
        assert out[ev.COLLECTION_GRANT_REVOKED].detail["reason"] == "manual"


class TestOwnerChanged:
    def test_carries_old_and_new_owner(self):
        new = core(version=2, owner=Owner(kind=OwnerKind.TENANT, id=TENANT))
        out = events_of(record(core(), new))
        detail = out[ev.COLLECTION_OWNER_CHANGED].detail
        assert detail["old_owner"] == {"kind": "user", "id": "u1"}
        assert detail["new_owner"] == {"kind": "tenant", "id": TENANT}
        assert detail["reason"] == "transfer"
        types_of(record(core(), new))

    def test_the_writer_may_name_the_reason(self):
        new = core(version=2, owner=Owner(kind=OwnerKind.TENANT, id=TENANT))
        new["owner_change_reason"] = "member_removed"
        out = events_of(record(core(), new))
        assert out[ev.COLLECTION_OWNER_CHANGED].detail["reason"] == "member_removed"
        assert_valid(out[ev.COLLECTION_OWNER_CHANGED])


# --- Item rows --------------------------------------------------------------------------


class TestItemPresence:
    def test_a_new_present_row_is_added(self):
        out = events_of(record(None, item(version=1)))
        assert list(out) == [ev.COLLECTION_ITEM_ADDED]
        assert_valid(out[ev.COLLECTION_ITEM_ADDED])
        detail = out[ev.COLLECTION_ITEM_ADDED].detail
        assert detail["collection_id"] == "c1"
        assert detail["ref_key"] == "ASSET#a1"
        assert detail["kind"] == "asset"
        assert detail["asset_id"] == "a1"
        assert detail["ref"] == {"kind": "asset", "assetId": "a1"}
        assert detail["itemVersion"] == 1
        assert detail["addedVia"] == "manual"

    def test_a_rule_inclusion_says_which_rule(self):
        out = events_of(record(None, item(inclusions=("rule:r9",))))
        assert out[ev.COLLECTION_ITEM_ADDED].detail["addedVia"] == "rule:r9"

    def test_a_second_inclusion_is_not_a_transition(self):
        assert (
            types_of(
                record(
                    item(inclusions=("rule:r1",)), item(inclusions=("rule:r1", "manual"), version=2)
                )
            )
            == []
        )

    def test_removing_the_last_inclusion_deletes_the_row(self):
        out = events_of(record(item(version=3), None))
        assert list(out) == [ev.COLLECTION_ITEM_REMOVED]
        assert_valid(out[ev.COLLECTION_ITEM_REMOVED])
        detail = out[ev.COLLECTION_ITEM_REMOVED].detail
        assert detail["itemVersion"] == 4
        assert detail["removedVia"] == "manual"

    def test_an_exclusion_is_a_removal_and_a_restore_an_addition(self):
        present = item(inclusions=("manual", "rule:r1"), version=1)
        excluded = item(inclusions=("rule:r1",), excluded=True, version=2)
        out = events_of(record(present, excluded))
        assert list(out) == [ev.COLLECTION_ITEM_REMOVED]
        assert_valid(out[ev.COLLECTION_ITEM_REMOVED])
        assert out[ev.COLLECTION_ITEM_REMOVED].detail["removedVia"] == "manual"

        restored = item(inclusions=("rule:r1",), excluded=False, version=3)
        out = events_of(record(excluded, restored))
        assert list(out) == [ev.COLLECTION_ITEM_ADDED]
        assert_valid(out[ev.COLLECTION_ITEM_ADDED])
        assert out[ev.COLLECTION_ITEM_ADDED].detail["itemVersion"] == 3

    def test_a_rule_miss_that_drops_the_only_inclusion(self):
        out = events_of(record(item(inclusions=("rule:r1",)), None))
        assert out[ev.COLLECTION_ITEM_REMOVED].detail["removedVia"] == "rule:r1"

    def test_a_row_that_stays_excluded_is_silent(self):
        old = item(inclusions=("rule:r1",), excluded=True, version=2)
        assert (
            types_of(record(old, item(inclusions=("rule:r1", "rule:r2"), excluded=True, version=3)))
            == []
        )
        assert types_of(record(old, None)) == []

    def test_a_segment_carries_its_asset_and_its_ref(self):
        ref = {
            "kind": "asset_segment",
            "assetId": "a1",
            "extent": {
                "kind": "time_range",
                "start": {"value": 0, "rate": 1},
                "duration": {"value": 5, "rate": 1},
            },
        }
        row = item("ASEG#a1#T#0-5", kind=ItemKind.ASSET_SEGMENT, ref=ref)
        out = events_of(record(None, row))
        detail = out[ev.COLLECTION_ITEM_ADDED].detail
        assert detail["asset_id"] == "a1"
        assert detail["kind"] == "asset_segment"
        assert detail["ref"] == ref

    def test_an_entity_has_no_asset_id(self):
        row = item("ENTITY#e1", kind=ItemKind.ENTITY, ref={"kind": "entity", "entityId": "e1"})
        detail = events_of(record(None, row))[ev.COLLECTION_ITEM_ADDED].detail
        assert "asset_id" not in detail
        types_of(record(None, row))

    def test_a_missing_ref_is_rebuilt_for_assets_and_refused_for_segments(self):
        row = item(ref={})
        row.pop("ref")
        assert events_of(record(None, row))[ev.COLLECTION_ITEM_ADDED].detail["ref"] == {
            "kind": "asset",
            "assetId": "a1",
        }
        segment = item("ASEG#a1#T#0-5", kind=ItemKind.ASSET_SEGMENT)
        segment.pop("ref")
        with pytest.raises(UnprocessableRow):
            classify(record(None, segment))


# --- Rule rows --------------------------------------------------------------------------


class TestRuleState:
    def test_a_new_rule_is_pending(self):
        out = events_of(record(None, rule()))
        detail = out[ev.COLLECTION_RULE_STATE_CHANGED].detail
        assert (detail["rule_id"], detail["state"], detail["ruleVersion"]) == ("r1", "pending", 1)
        types_of(record(None, rule()))

    def test_a_state_change_carries_the_backfill(self):
        old = rule(RuleState.BACKFILLING, backfill_id="b1")
        new = rule(
            RuleState.READY,
            backfill_id="b1",
            last_backfill={"hit_count": 12, "completed_at": "2026-01-02T00:00:00Z"},
        )
        rec = record(old, new)
        detail = events_of(rec)[ev.COLLECTION_RULE_STATE_CHANGED].detail
        assert detail["state"] == "ready"
        assert detail["backfill"] == {
            "backfillId": "b1",
            "hitCount": 12,
            "completedAt": "2026-01-02T00:00:00Z",
        }
        types_of(rec)

    def test_a_new_version_in_the_same_state_is_a_change(self):
        assert types_of(record(rule(version=1), rule(version=2))) == [
            ev.COLLECTION_RULE_STATE_CHANGED
        ]

    def test_other_rule_writes_are_silent(self):
        assert types_of(record(rule(), {**rule(), "name": "renamed"})) == []

    def test_removing_a_rule_row_emits_a_final_deleted_event(self):
        rec = record(rule(RuleState.DELETING, version=3), None)
        assert types_of(rec) == [ev.COLLECTION_RULE_STATE_CHANGED]
        detail = events_of(rec)[ev.COLLECTION_RULE_STATE_CHANGED].detail
        assert (detail["rule_id"], detail["state"], detail["ruleVersion"]) == ("r1", "deleted", 3)
        assert "backfill" not in detail or detail["backfill"] is None
        assert classify(rec).signals == {rt.SIGNAL_RULE_STATE}

    def test_the_deleted_event_does_not_collide_with_the_deleting_one(self):
        deleting = classify(record(rule(RuleState.READY), rule(RuleState.DELETING))).events[0]
        deleted = classify(record(rule(RuleState.DELETING), None)).events[0]
        assert deleting.detail["event_id"] != deleted.detail["event_id"]

    def test_a_repeated_state_gets_a_new_id_per_write(self):
        first = classify(record(rule(RuleState.READY), rule(RuleState.BACKFILLING))).events[0]
        second = classify(record(rule(RuleState.BACKFILLING), rule(RuleState.READY))).events[0]
        third = classify(record(rule(RuleState.READY), rule(RuleState.BACKFILLING))).events[0]
        assert len({first.event_id, second.event_id, third.event_id}) == 3


# --- Identity ---------------------------------------------------------------------------


class TestStableIds:
    def test_the_same_record_gives_the_same_events(self):
        rec = record(core(), core(version=2, name="x", grants=Grants(users={"u2": grant("u2")})))
        assert classify(rec) == classify(rec)

    def test_ids_differ_by_version_type_and_row(self):
        ids = {
            e.event_id
            for rec in (
                record(None, core()),
                record(core(), core(version=2, name="x")),
                record(None, core("c2")),
                record(None, item()),
            )
            for e in classify(rec).events
        }
        assert len(ids) == 2 + 1 + 2 + 1

    def test_one_change_with_several_items_or_grantees_gets_distinct_ids(self):
        new = core(version=2, grants=Grants(users={"u2": grant("u2"), "u3": grant("u3")}))
        granted = [
            e
            for e in classify(record(core(), new)).events
            if e.detail_type == ev.COLLECTION_GRANTED
        ]
        assert len({e.event_id for e in granted}) == 2

    def test_the_timestamp_is_the_records_not_the_clock(self):
        event = classify(record(None, core())).events[0]
        assert event.detail["timestamp"] == "2026-05-28T20:26:40Z"
        assert event.detail["tenant_id"] == TENANT


class TestUnprocessable:
    def test_unknown_sort_key(self):
        row = {**core(), "SK": "FAVORITE#COLLECTION#c1"}
        with pytest.raises(UnprocessableRow):
            classify(record(None, row))

    def test_foreign_partition(self):
        row = {**core(), "PK": "TENANT#t#USER#u"}
        with pytest.raises(UnprocessableRow):
            classify(record(None, row))

    @pytest.mark.parametrize(
        "pk",
        [
            "TENANT#t#COLLECTION_TYPE#default",
            "TENANT#t#USER#u",
            "TENANT#t#GRANTEE#g",
            "TENANT#t#ERASURE",
        ],
    )
    def test_another_partition_of_the_table_is_told_apart_from_a_broken_row(self, pk):
        row = {**core(), "PK": pk}
        with pytest.raises(NotACollectionRow):
            classify(record(None, row))

    @pytest.mark.parametrize("pk", ["COLLECTION#c1", "TENANT#t#SOMETHING#x", "garbage"])
    def test_a_key_of_an_unknown_shape_is_still_broken(self, pk):
        row = {**core(), "PK": pk}
        with pytest.raises(UnprocessableRow) as caught:
            classify(record(None, row))
        assert not isinstance(caught.value, NotACollectionRow)

    def test_a_row_that_does_not_parse(self):
        row = core()
        del row["owner"]
        with pytest.raises(UnprocessableRow):
            classify(record(None, row))

    def test_no_sequence_number(self):
        rec = record(None, core())
        del rec["dynamodb"]["SequenceNumber"]
        with pytest.raises(UnprocessableRow):
            classify(rec)


# --- Batches ----------------------------------------------------------------------------


class Bus:
    """A publisher that accepts everything except the ids it is told to reject."""

    def __init__(self, reject: set[str] | None = None) -> None:
        self.reject = reject or set()
        self.calls: list[list[ev.DomainEvent]] = []

    def __call__(self, events: list[ev.DomainEvent]) -> list[bool]:
        self.calls.append(list(events))
        return [e.event_id not in self.reject for e in events]

    @property
    def sent(self) -> list[ev.DomainEvent]:
        return [e for call in self.calls for e in call]


class TestBatch:
    def test_every_event_is_published_in_one_call_and_nothing_fails(self):
        records = [record(None, core("c1")), record(None, item()), record(None, item("ASSET#a2"))]
        bus = Bus()
        outcome = process_batch(records, bus, now=CREATED_AT + 5)
        assert outcome.failed == []
        assert outcome.published == 4
        assert len(bus.calls) == 1  # events and realtime messages share the call
        assert outcome.max_lag_seconds == 5

    def test_only_the_records_of_rejected_events_fail(self):
        a, b, c = record(None, core("c1")), record(None, core("c2")), record(None, core("c3"))
        rejected = classify(b).events[0].event_id
        outcome = process_batch([a, b, c], Bus({rejected}))
        assert outcome.failed == [b["dynamodb"]["SequenceNumber"]]
        assert outcome.rejected == 1

    def test_a_record_fails_when_any_of_its_events_fails(self):
        rec = record(None, core())
        created = classify(rec).events[0].event_id
        assert process_batch([rec], Bus({created})).failed == [rec["dynamodb"]["SequenceNumber"]]

    def test_records_after_a_failure_of_the_same_collection_fail_with_it(self):
        first = record(None, item("ASSET#a1"))
        second = record(None, item("ASSET#a2"))
        other = record(None, item("ASSET#b1", collection_id="c2"))
        later_same = record(None, item("ASSET#a3"))
        rejected = classify(second).events[0].event_id
        outcome = process_batch([first, second, other, later_same], Bus({rejected}))
        assert outcome.failed == [
            second["dynamodb"]["SequenceNumber"],
            later_same["dynamodb"]["SequenceNumber"],
        ]

    def test_an_unprocessable_record_fails_and_holds_back_its_collection(self):
        good = record(None, item("ASSET#a1"))
        bad_row = {**item("ASSET#a2"), "kind": "nonsense"}
        bad = record(None, bad_row)
        after = record(None, item("ASSET#a3"))
        elsewhere = record(None, item("ASSET#z", collection_id="c9"))
        outcome = process_batch([good, bad, after, elsewhere], Bus())
        assert outcome.failed == [
            bad["dynamodb"]["SequenceNumber"],
            after["dynamodb"]["SequenceNumber"],
        ]
        assert outcome.unprocessable == 1

    def test_a_collection_type_row_is_skipped_quietly_and_blocks_nothing(self, caplog):
        type_row = {"PK": "TENANT#t#COLLECTION_TYPE#default", "SK": "META#CORE", "name": "x"}
        good = record(None, item("ASSET#a1"))
        type_record = record(None, type_row)
        after = record(None, item("ASSET#a2"))
        with caplog.at_level("DEBUG"):
            outcome = process_batch([good, type_record, after], Bus())
        assert outcome.failed == []
        assert outcome.skipped == 1 and outcome.unprocessable == 0
        assert not [r for r in caplog.records if r.levelname in ("ERROR", "WARNING")]

    def test_a_publisher_that_raises_fails_every_record_with_events(self):
        def boom(_events):
            raise RuntimeError("bus down")

        silent = record(None, core())
        silent_row = record(core("c2"), core("c2", version=2, updated_at="2026-02-01T00:00:00Z"))
        outcome = process_batch([silent, silent_row], boom)
        assert outcome.failed == [silent["dynamodb"]["SequenceNumber"]]
        assert outcome.published == 0

    def test_a_record_without_events_is_acknowledged_and_publishes_nothing(self):
        rec = record(core(), core(version=2, updated_at="2026-02-01T00:00:00Z"))
        bus = Bus()
        outcome = process_batch([rec], bus)
        assert outcome.failed == [] and bus.calls == []

    def test_redelivery_publishes_the_same_ids(self):
        records = [record(None, core()), record(None, item())]
        first, second = Bus(), Bus()
        process_batch(records, first)
        process_batch(records, second)
        assert [e.event_id for e in first.sent] == [e.event_id for e in second.sent]
        assert [e.detail for e in first.sent] == [e.detail for e in second.sent]

    def test_events_of_one_collection_keep_stream_order(self):
        rows = [item(f"ASSET#a{i}", version=i) for i in range(5)]
        bus = Bus()
        process_batch([record(None, row) for row in rows], bus)
        sent = [e for e in bus.sent if e.detail_type == ev.COLLECTION_ITEM_ADDED]
        assert [e.detail["ref_key"] for e in sent] == [f"ASSET#a{i}" for i in range(5)]

    def test_a_record_without_a_sequence_number_is_an_error(self):
        rec = record(None, core())
        del rec["dynamodb"]["SequenceNumber"]
        with pytest.raises(ValueError):
            process_batch([rec], Bus())


# --- Handler ----------------------------------------------------------------------------


def _load_handler():
    path = ROOT / "backend" / "src" / "collections" / "workers" / "relay" / "handler.py"
    spec = importlib.util.spec_from_file_location("_collections_relay_handler", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class FakeClient:
    """An EventBridge client that rejects the entries whose index is listed."""

    def __init__(self, reject_detail_ids: set[str] | None = None) -> None:
        self.reject = reject_detail_ids or set()
        self.entries: list[dict[str, Any]] = []

    def put_events(self, Entries: list[dict[str, Any]], **_kw: Any) -> dict[str, Any]:  # noqa: N803
        self.entries.extend(Entries)
        results = []
        for entry in Entries:
            if json.loads(entry["Detail"])["event_id"] in self.reject:
                results.append({"ErrorCode": "InternalFailure", "ErrorMessage": "no"})
            else:
                results.append({"EventId": "x"})
        return {"FailedEntryCount": sum("ErrorCode" in r for r in results), "Entries": results}


CONTEXT = SimpleNamespace(
    function_name="collections-relay",
    memory_limit_in_mb=128,
    invoked_function_arn="arn:aws:lambda:us-east-1:000000000000:function:collections-relay",
    aws_request_id="req-1",
)


class TestHandler:
    @pytest.fixture
    def relay(self, monkeypatch):
        monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
        monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "test")
        monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "relay")
        monkeypatch.delenv("EVENT_BUS_ARN", raising=False)
        module = _load_handler()
        from shared_utilities import events as shared_events

        client = FakeClient()
        monkeypatch.setattr(shared_events, "_get_client", lambda: client)
        return module, client

    def test_events_reach_the_bus_with_their_stable_ids_and_valid_envelopes(self, relay):
        module, client = relay
        rec = record(None, item())
        result = module.handler({"Records": [rec]}, CONTEXT)
        assert result == {"batchItemFailures": []}
        entry, message = client.entries  # the event, then its coalesced realtime message
        assert message["DetailType"] == rt.REALTIME_DETAIL_TYPE
        assert entry["Source"] == "media-lake.collections"
        assert entry["DetailType"] == ev.COLLECTION_ITEM_ADDED
        detail = json.loads(entry["Detail"])
        assert detail["event_id"] == classify(rec).events[0].event_id
        assert detail["timestamp"] == "2026-05-28T20:26:40Z"
        assert_valid(ev.DomainEvent(entry["DetailType"], detail))

    def test_a_rejected_entry_fails_its_record_only(self, relay):
        module, client = relay
        a, b = record(None, core("c1")), record(None, core("c2"))
        client.reject = {classify(b).events[0].event_id}
        result = module.handler({"Records": [a, b]}, CONTEXT)
        assert result == {
            "batchItemFailures": [{"itemIdentifier": b["dynamodb"]["SequenceNumber"]}]
        }

    def test_an_empty_batch_reports_nothing(self, relay):
        module, _ = relay
        assert module.handler({"Records": []}, CONTEXT) == {"batchItemFailures": []}


# --- Realtime ---------------------------------------------------------------------------

LATER = "2026-02-01T00:00:00Z"


def realtime_of(records: list[dict[str, Any]], bus: Bus | None = None) -> list[ev.DomainEvent]:
    bus = bus or Bus()
    process_batch(records, bus)
    return [e for e in bus.sent if e.detail_type == rt.REALTIME_DETAIL_TYPE]


def summary(messages: list[ev.DomainEvent]) -> list[tuple[str, str, dict[str, str]]]:
    return sorted(
        (m.detail["message_type"], m.detail["channels"][0], m.detail["payload"]) for m in messages
    )


class TestRealtime:
    def test_an_added_item_signals_membership_on_the_collection_channel_only(self):
        messages = realtime_of([record(None, item())])
        assert summary(messages) == [
            (rt.MEMBERSHIP_CHANGED, "collections:collection:c1", {"collectionId": "c1"})
        ]

    def test_a_removed_item_signals_membership(self):
        messages = realtime_of([record(item(), None)])
        assert [m.detail["message_type"] for m in messages] == [rt.MEMBERSHIP_CHANGED]

    def test_a_rule_hit_and_an_exclusion_signal_membership(self):
        hit = record(None, item(inclusions=("rule:r1",)))
        excluded = record(item(), item(excluded=True, version=2))
        assert len(realtime_of([hit])) == 1
        assert len(realtime_of([excluded])) == 1

    def test_a_batch_is_one_message_per_collection_however_many_items(self):
        records = [record(None, item(f"ASSET#a{i}")) for i in range(250)]
        records += [record(None, item("ASSET#b1", collection_id="c2"))]
        messages = realtime_of(records)
        assert summary(messages) == [
            (rt.MEMBERSHIP_CHANGED, "collections:collection:c1", {"collectionId": "c1"}),
            (rt.MEMBERSHIP_CHANGED, "collections:collection:c2", {"collectionId": "c2"}),
        ]

    def test_a_present_item_that_moved_signals_order_not_membership(self):
        moved = record(item(order_key="m"), item(order_key="n", version=2))
        assert summary(realtime_of([moved])) == [
            (rt.ORDER_CHANGED, "collections:collection:c1", {"collectionId": "c1"})
        ]

    def test_membership_and_order_in_one_batch_are_two_messages(self):
        records = [
            record(None, item("ASSET#a1")),
            record(item("ASSET#a2", order_key="m"), item("ASSET#a2", order_key="n", version=2)),
        ]
        assert [m.detail["message_type"] for m in realtime_of(records)] == [
            rt.MEMBERSHIP_CHANGED,
            rt.ORDER_CHANGED,
        ]

    def test_an_item_write_that_changes_neither_presence_nor_order_signals_nothing(self):
        before = item(inclusions=("manual",))
        after = item(inclusions=("manual", "rule:r1"), version=2)
        still_excluded = record(item(excluded=True), item(excluded=True, order_key="z", version=2))
        assert realtime_of([record(before, after), still_excluded]) == []

    def test_a_rule_state_change_signals_rule_state_with_no_state_or_rule_id(self):
        records = [
            record(None, rule()),
            record(rule(RuleState.PENDING), rule(RuleState.READY, version=2)),
        ]
        messages = realtime_of(records)
        assert summary(messages) == [
            (rt.RULE_STATE_CHANGED, "collections:collection:c1", {"collectionId": "c1"})
        ]
        assert realtime_of([record(rule(), rule(name="renamed"))]) == []

    def test_a_core_change_sends_the_bare_hint_on_the_tenant_channel_only(self):
        messages = realtime_of([record(None, core("c1"))])
        assert summary(messages) == [
            (rt.REFRESH, f"collections:tenant:{TENANT}", {"hint": "refresh"})
        ]

    def test_the_hint_is_one_per_tenant_per_batch(self):
        records = [record(None, core(f"c{n}")) for n in range(30)]
        assert len(realtime_of(records)) == 1

    def test_a_core_write_with_no_event_sends_no_hint(self):
        same = record(core(), core(version=2, updated_at=LATER))
        assert realtime_of([same]) == []

    def test_an_automatic_cover_change_sends_the_hint(self):
        changed = record(core(), core(auto_cover=["ASSET#a1"], version=1))
        assert [m.detail["message_type"] for m in realtime_of([changed])] == [rt.REFRESH]

    def test_a_cover_change_sends_the_hint(self):
        changed = record(
            core(), core(cover={"poster": {"source": "auto"}}, version=2, updated_at=LATER)
        )
        assert [m.detail["message_type"] for m in realtime_of([changed])] == [rt.REFRESH]

    def test_no_message_carries_a_name_count_item_rule_or_other_collection_id(self):
        records = [
            record(None, core("c1", name="Secret Campaign")),
            record(None, item("ASSET#hidden-asset")),
            record(None, rule()),
            record(item(order_key="m"), item(order_key="n", version=2)),
        ]
        for message in realtime_of(records):
            detail = message.detail
            text = json.dumps(detail["payload"])
            for secret in ("Secret Campaign", "hidden-asset", "r1", "u1", "u2", "Campaign"):
                assert secret not in text, (detail["message_type"], text)
            if detail["message_type"] == rt.REFRESH:
                assert detail["payload"] == {"hint": "refresh"}
                assert "c1" not in text
            else:
                assert detail["payload"] == {"collectionId": "c1"}

    def test_messages_have_the_transport_envelope(self):
        from websocket_transport.transport.envelope import parse_publish_envelope

        for message in realtime_of([record(None, core()), record(None, item())]):
            assert message.source == "media-lake.collections"
            assert message.detail["tenant_id"] == TENANT
            assert message.detail["timestamp"] == "2026-05-28T20:26:40Z"
            (parsed,) = parse_publish_envelope(message.detail)
            assert parsed.tenant == TENANT
            assert parsed.channel in (f"collections:tenant:{TENANT}", "collections:collection:c1")
            assert parsed.type == message.detail["message_type"]
            assert parsed.coalesce_key

    def test_redelivery_publishes_the_same_ids(self):
        records = [record(None, core()), record(None, item())]
        first, second = realtime_of(records), realtime_of(records)
        assert [m.event_id for m in first] == [m.event_id for m in second]
        assert len({m.event_id for m in first}) == 2

    def test_a_rejected_realtime_message_fails_no_record(self):
        records = [record(None, core()), record(None, item())]
        ids = {m.event_id for m in realtime_of(records)}
        bus = Bus(reject=ids)
        outcome = process_batch(records, bus)
        assert outcome.failed == []
        assert (outcome.realtime_published, outcome.realtime_rejected) == (0, 2)
        assert outcome.published == 3  # Created, AccessChanged, ItemAdded

    def test_a_batch_that_only_signals_still_publishes_the_messages(self):
        bus = Bus()
        outcome = process_batch([record(item(order_key="m"), item(order_key="n", version=2))], bus)
        assert outcome.published == 0 and outcome.realtime_published == 1

    def test_signals_of_a_classified_record(self):
        assert classify(record(None, item())).signals == {rt.SIGNAL_MEMBERSHIP}
        assert classify(record(None, core())).signals == {rt.SIGNAL_TENANT}
        assert classify(record(None, rule())).signals == {rt.SIGNAL_RULE_STATE}
        assert classify(record(core(), core(version=2, updated_at=LATER))).signals == frozenset()


class TestActivity:
    """Each user act carries the semantic activity block the Activity log lists by.

    The relay publishes dicts, so no class declaration can attach it: found live, every
    collection row of the Activity page had no actor, action or name.
    """

    def test_create_names_the_collection_and_the_actor(self):
        out = events_of(record(None, core(name="Spring Campaign")))
        block = out[ev.COLLECTION_CREATED].detail["activity"]
        assert block["action"] == "created"
        assert block["resource"] == {"type": "collection", "id": "c1", "label": "Spring Campaign"}
        assert block["actor"]["id"] == "user:u1"
        assert block["severity"] == "info"
        assert_valid(out[ev.COLLECTION_CREATED])

    def test_delete_is_a_labelled_delete(self):
        old = core(name="Spring Campaign")
        new = core(name="Spring Campaign", status="deleted", deleted_at=T0, version=2)
        block = events_of(record(old, new))[ev.COLLECTION_DELETED].detail["activity"]
        assert block["action"] == "deleted"
        assert block["resource"]["label"] == "Spring Campaign"

    def test_an_added_item_names_who_added_it(self):
        detail = events_of(record(None, item(version=1)))[ev.COLLECTION_ITEM_ADDED].detail
        assert detail["activity"]["action"] == "added"
        assert detail["activity"]["resource"]["type"] == "collection"
        assert_valid(events_of(record(None, item(version=1)))[ev.COLLECTION_ITEM_ADDED])

    def test_derived_access_facts_are_not_activity(self):
        out = events_of(record(None, core()))
        assert "activity" not in out[ev.COLLECTION_ACCESS_CHANGED].detail
