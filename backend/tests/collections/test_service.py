"""Collections service — business rules end-to-end against moto.

The behaviours worth pinning here are the ones we deliberately designed away
from the original spec:

* **Exclusion tombstones** — removing a rule-added asset must stop the evaluator
  re-adding it (the hybrid-collection papercut).
* **Bidirectional reconciliation** — metadata changes both add *and* remove.
* **Delete authority** — a shared admin can do everything except delete.
* **Immutable provenance** — ``creationContext`` cannot be updated.
"""

from __future__ import annotations

import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[2] / "src" / "collections")
if _src not in sys.path:
    sys.path.insert(0, _src)

TABLE = "test-collections-service"
TENANT = "tenant-1"
OWNER = "user-owner"
OTHER = "user-other"
TEAM = "team-1"


def _create_table(dynamodb):
    return dynamodb.create_table(
        TableName=TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI4PK", "AttributeType": "S"},
            {"AttributeName": "GSI4SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI4",
                "KeySchema": [
                    {"AttributeName": "GSI4PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI4SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


class RecordingPublisher:
    """Captures emitted events so tests can assert on the contract."""

    def __init__(self) -> None:
        self.events: list[object] = []

    def publish(self, event: object) -> None:
        self.events.append(event)

    def types(self) -> list[str]:
        return [getattr(e, "detail_type", "?") for e in self.events]

    def of(self, detail_type: str) -> list[object]:
        return [e for e in self.events if getattr(e, "detail_type", None) == detail_type]


@pytest.fixture
def ctx():
    """Service + repository + publisher wired against a moto table."""
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        from domain.services import CollectionsService
        from infra.repositories import CollectionsRepository

        repo = CollectionsRepository(TABLE, TENANT)
        publisher = RecordingPublisher()
        service = CollectionsService(repo, publisher)
        service.seed_default_type(TENANT)
        yield service, repo, publisher


def _items(asset_ids):
    """Whole-asset item inputs for the ids (items, not asset ids)."""
    return [{"ref": {"kind": "asset", "assetId": a}} for a in asset_ids]


def _keys(asset_ids):
    return [f"ASSET#{a}" for a in asset_ids]


def _ids(keys):
    """Owning asset ids back out of whole-asset item keys (for set comparisons)."""
    return {k.removeprefix("ASSET#") for k in keys}


def _caller(user_id=OWNER, **kw):
    from domain.services import Caller

    return Caller(user_id, **kw)


def _create(service, name="Campaign", **kw):
    return service.create_collection(
        name=name, caller=kw.pop("caller", _caller()), tenant_id=TENANT, **kw
    )


# --- creation --------------------------------------------------------------


class TestCreate:
    def test_creates_user_owned_by_default(self, ctx):
        service, _, publisher = ctx
        collection = _create(service)
        assert collection.owner_id == OWNER
        assert collection.owner_team_id is None
        assert collection.collection_type_id == "default"
        assert "CollectionCreated" in publisher.types()

    def test_default_provenance_is_manual(self, ctx):
        service, _, _ = ctx
        collection = _create(service)
        assert collection.creation_context.source == "manual"
        assert collection.creation_context.created_by == OWNER

    def test_pipeline_provenance_requires_ids(self, ctx):
        from domain.errors import CollectionValidationError

        service, _, _ = ctx
        with pytest.raises(CollectionValidationError):
            _create(service, creation_context={"source": "pipeline"})

    def test_pipeline_provenance_accepted_when_complete(self, ctx):
        service, _, _ = ctx
        collection = _create(
            service,
            creation_context={
                "source": "pipeline",
                "pipeline_id": "p-1",
                "execution_id": "e-1",
                "node_id": "n-1",
                "pipeline_name": "Daily Ingest",
            },
        )
        assert collection.creation_context.source == "pipeline"
        assert collection.creation_context.pipeline_id == "p-1"

    def test_unknown_source_rejected(self, ctx):
        from domain.errors import CollectionValidationError

        service, _, _ = ctx
        with pytest.raises(CollectionValidationError):
            _create(service, creation_context={"source": "aliens"})

    def test_unknown_type_rejected(self, ctx):
        from domain.errors import CollectionTypeNotFoundError

        service, _, _ = ctx
        with pytest.raises(CollectionTypeNotFoundError):
            _create(service, collection_type_id="ghost")

    def test_duplicate_sibling_name_rejected(self, ctx):
        from domain.errors import NameConflictError

        service, _, _ = ctx
        _create(service, name="Same")
        with pytest.raises(NameConflictError):
            _create(service, name="Same")

    def test_team_owned_requires_membership(self, ctx):
        from domain.errors import NotTeamMemberError

        service, _, _ = ctx
        with pytest.raises(NotTeamMemberError):
            _create(service, owner_team_id=TEAM)

    def test_team_owned_created_for_team_member(self, ctx):
        service, _, _ = ctx
        collection = _create(
            service,
            owner_team_id=TEAM,
            caller=_caller(team_roles={TEAM: "member"}),
        )
        assert collection.owner_team_id == TEAM
        assert collection.owner_id is None

    def test_invalid_membership_type_rejected(self, ctx):
        from domain.errors import CollectionValidationError

        service, _, _ = ctx
        with pytest.raises(CollectionValidationError):
            _create(service, membership_type="telepathic")

    def test_child_records_ancestors_and_bumps_parent_count(self, ctx):
        service, repo, _ = ctx
        parent = _create(service, name="Parent")
        child = _create(service, name="Child", parent_collection_id=parent.collection_id)
        assert child.ancestor_ids == [parent.collection_id]
        assert repo.get_collection(parent.collection_id).sub_collection_count == 1


# --- update / delete / recover --------------------------------------------


class TestUpdate:
    def test_updates_name_and_emits_changes(self, ctx):
        service, _, publisher = ctx
        collection = _create(service)
        updated = service.update_collection(
            collection.collection_id, {"name": "Renamed"}, _caller()
        )
        assert updated.name == "Renamed"
        events = publisher.of("CollectionUpdated")
        assert events and events[0].changes["name"]["new"] == "Renamed"

    def test_creation_context_is_immutable(self, ctx):
        from domain.errors import CollectionValidationError

        service, _, _ = ctx
        collection = _create(service)
        with pytest.raises(CollectionValidationError):
            service.update_collection(
                collection.collection_id,
                {"creation_context": {"source": "agent"}},
                _caller(),
            )

    def test_owner_cannot_be_reassigned_via_update(self, ctx):
        from domain.errors import CollectionValidationError

        service, _, _ = ctx
        collection = _create(service)
        with pytest.raises(CollectionValidationError):
            service.update_collection(collection.collection_id, {"owner_id": OTHER}, _caller())

    def test_cover_art_is_stored_per_slot(self, ctx):
        """``set_cover_art`` records the art and reports what it replaced.

        The replaced object key is RETURNED rather than acted on: this layer owns
        no S3 client, and the route is what starts the retention clock on the
        object that is no longer referenced.
        """
        service, _, _ = ctx
        collection = _create(service)
        record = {
            "mediaPath": "/media/display/tenant/t1/collection/c1/poster/aaa.webp",
            "objectKey": "tenant/t1/collection/c1/poster/aaa.webp",
            "contentType": "image/webp",
            "origin": "human",
        }

        updated, replaced = service.set_cover_art(
            collection.collection_id, _caller(), slot="poster", record=record
        )

        assert replaced is None, "nothing was there to replace"
        assert updated.cover_art["poster"]["mediaPath"] == record["mediaPath"]

    def test_replacing_cover_art_reports_the_previous_object(self, ctx):
        service, _, _ = ctx
        collection = _create(service)
        first = {
            "mediaPath": "/media/display/tenant/t1/collection/c1/poster/one.webp",
            "objectKey": "tenant/t1/collection/c1/poster/one.webp",
        }
        second = {
            "mediaPath": "/media/display/tenant/t1/collection/c1/poster/two.webp",
            "objectKey": "tenant/t1/collection/c1/poster/two.webp",
        }
        service.set_cover_art(collection.collection_id, _caller(), slot="poster", record=first)

        updated, replaced = service.set_cover_art(
            collection.collection_id, _caller(), slot="poster", record=second
        )

        assert replaced == "tenant/t1/collection/c1/poster/one.webp"
        assert updated.cover_art["poster"]["mediaPath"] == second["mediaPath"]

    def test_slots_are_independent(self, ctx):
        service, _, _ = ctx
        collection = _create(service)
        for slot in ("poster", "banner"):
            service.set_cover_art(
                collection.collection_id,
                _caller(),
                slot=slot,
                record={"mediaPath": f"/media/display/{slot}.webp", "objectKey": f"{slot}.webp"},
            )

        updated = service.get_collection(collection.collection_id, _caller())
        assert set(updated.cover_art) == {"poster", "banner"}

    def test_clearing_cover_art_reports_the_dropped_object(self, ctx):
        service, _, _ = ctx
        collection = _create(service)
        service.set_cover_art(
            collection.collection_id,
            _caller(),
            slot="poster",
            record={"mediaPath": "/media/display/x.webp", "objectKey": "x.webp"},
        )

        updated, dropped = service.clear_cover_art(
            collection.collection_id, _caller(), slot="poster"
        )

        assert dropped == "x.webp"
        assert "poster" not in updated.cover_art

    def test_clearing_an_empty_slot_is_idempotent(self, ctx):
        """No write and no event — otherwise a repeated DELETE would emit a
        CollectionUpdated saying nothing changed."""
        service, _, _ = ctx
        collection = _create(service)

        updated, dropped = service.clear_cover_art(
            collection.collection_id, _caller(), slot="poster"
        )

        assert dropped is None
        assert updated.version == collection.version

    def test_viewer_cannot_edit(self, ctx):
        from shared_utilities.exceptions import ForbiddenError

        service, _, _ = ctx
        collection = _create(service)
        service.add_member(collection.collection_id, OTHER, _caller(), permission="viewer")
        with pytest.raises(ForbiddenError):
            service.update_collection(collection.collection_id, {"name": "Nope"}, _caller(OTHER))


class TestDelete:
    def test_soft_delete_then_recover(self, ctx):
        service, repo, publisher = ctx
        collection = _create(service)
        deleted = service.delete_collection(collection.collection_id, _caller())
        assert deleted.status == "deleted"
        assert deleted.scheduled_purge_at
        assert "CollectionDeleted" in publisher.types()

        recovered = service.recover_collection(collection.collection_id, _caller())
        assert recovered.status == "active"
        assert "CollectionRecovered" in publisher.types()

    def test_shared_admin_cannot_delete(self, ctx):
        """The invariant: sharing never confers delete."""
        from shared_utilities.exceptions import ForbiddenError

        service, _, _ = ctx
        collection = _create(service)
        service.add_member(collection.collection_id, OTHER, _caller(), permission="admin")
        with pytest.raises(ForbiddenError):
            service.delete_collection(collection.collection_id, _caller(OTHER))

    def test_delete_with_children_requires_cascade(self, ctx):
        from domain.errors import CollectionValidationError

        service, _, _ = ctx
        parent = _create(service, name="Parent")
        _create(service, name="Child", parent_collection_id=parent.collection_id)
        with pytest.raises(CollectionValidationError):
            service.delete_collection(parent.collection_id, _caller())

    def test_cascade_deletes_subtree(self, ctx):
        service, repo, _ = ctx
        parent = _create(service, name="Parent")
        child = _create(service, name="Child", parent_collection_id=parent.collection_id)
        service.delete_collection(parent.collection_id, _caller(), cascade=True)
        assert repo.find_collection(parent.collection_id) is None
        assert repo.find_collection(child.collection_id) is None

    def test_team_admin_can_delete_team_owned(self, ctx):
        service, _, _ = ctx
        collection = _create(
            service, owner_team_id=TEAM, caller=_caller(team_roles={TEAM: "admin"})
        )
        deleted = service.delete_collection(
            collection.collection_id, _caller(OTHER, team_roles={TEAM: "admin"})
        )
        assert deleted.status == "deleted"

    def test_team_member_cannot_delete_team_owned(self, ctx):
        from shared_utilities.exceptions import ForbiddenError

        service, _, _ = ctx
        collection = _create(
            service, owner_team_id=TEAM, caller=_caller(team_roles={TEAM: "member"})
        )
        with pytest.raises(ForbiddenError):
            service.delete_collection(
                collection.collection_id, _caller(OTHER, team_roles={TEAM: "member"})
            )


# --- hierarchy -------------------------------------------------------------


class TestHierarchy:
    def test_move_updates_parent_and_emits_event(self, ctx):
        service, _, publisher = ctx
        a = _create(service, name="A")
        b = _create(service, name="B")
        moved = service.move_collection(b.collection_id, a.collection_id, _caller())
        assert moved.parent_collection_id == a.collection_id
        assert moved.ancestor_ids == [a.collection_id]
        assert "CollectionMoved" in publisher.types()

    def test_move_into_self_rejected(self, ctx):
        from domain.errors import HierarchyCycleError

        service, _, _ = ctx
        a = _create(service, name="A")
        with pytest.raises(HierarchyCycleError):
            service.move_collection(a.collection_id, a.collection_id, _caller())

    def test_move_into_descendant_rejected(self, ctx):
        from domain.errors import HierarchyCycleError

        service, _, _ = ctx
        parent = _create(service, name="Parent")
        child = _create(service, name="Child", parent_collection_id=parent.collection_id)
        with pytest.raises(HierarchyCycleError):
            service.move_collection(parent.collection_id, child.collection_id, _caller())

    def test_move_to_root(self, ctx):
        service, _, _ = ctx
        parent = _create(service, name="Parent")
        child = _create(service, name="Child", parent_collection_id=parent.collection_id)
        moved = service.move_collection(child.collection_id, None, _caller())
        assert moved.parent_collection_id is None
        assert moved.ancestor_ids == []

    def test_ancestors_chain(self, ctx):
        service, _, _ = ctx
        a = _create(service, name="A")
        b = _create(service, name="B", parent_collection_id=a.collection_id)
        c = _create(service, name="C", parent_collection_id=b.collection_id)
        chain = service.get_ancestors(c.collection_id, _caller())
        assert [x.collection_id for x in chain] == [a.collection_id, b.collection_id]

    def test_list_children(self, ctx):
        service, _, _ = ctx
        parent = _create(service, name="Parent")
        _create(service, name="C1", parent_collection_id=parent.collection_id)
        _create(service, name="C2", parent_collection_id=parent.collection_id)
        children, next_cursor = service.list_children(parent.collection_id, _caller())
        assert {c.name for c in children} == {"C1", "C2"}
        assert next_cursor is None

    def test_children_are_paged(self, ctx):
        """A collection with many children must not return an unbounded payload."""
        service, _, _ = ctx
        parent = _create(service, name="Parent")
        for i in range(5):
            _create(service, name=f"C{i}", parent_collection_id=parent.collection_id)
        page, cursor = service.list_children(parent.collection_id, _caller(), limit=2)
        assert len(page) == 2
        assert cursor is not None
        rest, _ = service.list_children(parent.collection_id, _caller(), limit=10, cursor=cursor)
        assert len(rest) == 3

    def test_move_is_noop_when_parent_unchanged(self, ctx):
        service, _, publisher = ctx
        a = _create(service, name="A")
        service.move_collection(a.collection_id, None, _caller())
        assert publisher.of("CollectionMoved") == []


# --- asset membership ------------------------------------------------------


class TestAssetMembership:
    def test_add_assets_and_count(self, ctx):
        service, repo, publisher = ctx
        collection = _create(service)
        result = service.add_items(collection.collection_id, _items(["a-1", "a-2"]), _caller())
        assert result["added"]["count"] == 2
        assert repo.get_collection(collection.collection_id).asset_count == 2
        assert len(publisher.of("CollectionItemAdded")) == 2

    def test_duplicate_add_is_idempotent(self, ctx):
        service, repo, _ = ctx
        collection = _create(service)
        service.add_items(collection.collection_id, _items(["a-1"]), _caller())
        result = service.add_items(collection.collection_id, _items(["a-1"]), _caller())
        assert result["added"]["count"] == 0
        # An already-present asset is skipped, not failed — adds are idempotent,
        # so reporting it as a failure made a re-add look like an error.
        assert result["skipped"]["count"] == 1
        assert result["failed"]["count"] == 0
        assert repo.get_collection(collection.collection_id).asset_count == 1

    def test_remove_assets(self, ctx):
        service, repo, publisher = ctx
        collection = _create(service)
        service.add_items(collection.collection_id, _items(["a-1", "a-2"]), _caller())
        result = service.remove_items(collection.collection_id, _keys(["a-1"]), _caller())
        assert result["removed_count"] == 1
        assert repo.get_collection(collection.collection_id).asset_count == 1
        assert publisher.of("CollectionItemsRemoved")

    def test_remove_unknown_asset_reported_not_found(self, ctx):
        service, _, _ = ctx
        collection = _create(service)
        result = service.remove_items(collection.collection_id, _keys(["ghost"]), _caller())
        assert result["not_found"] == ["ASSET#ghost"]
        assert result["removed_count"] == 0

    def test_batch_cap_enforced(self, ctx):
        from domain.errors import BatchSizeExceededError

        service, _, _ = ctx
        collection = _create(service)
        with pytest.raises(BatchSizeExceededError):
            service.add_items(
                collection.collection_id, _items([f"a-{i}" for i in range(101)]), _caller()
            )

    def test_contributor_can_add_but_viewer_cannot(self, ctx):
        from shared_utilities.exceptions import ForbiddenError

        service, _, _ = ctx
        collection = _create(service)
        service.add_member(collection.collection_id, OTHER, _caller(), permission="contributor")
        service.add_items(collection.collection_id, _items(["a-1"]), _caller(OTHER))

        viewer = "user-viewer"
        service.add_member(collection.collection_id, viewer, _caller(), permission="viewer")
        with pytest.raises(ForbiddenError):
            service.add_items(collection.collection_id, _items(["a-2"]), _caller(viewer))


class TestRemovalStaysConsistentWhenExclusionsFail:
    """A failed tombstone must not cost the count adjustment or the events.

    The exclusion write happens after the asset is already deleted. Letting that
    failure escape aborted the whole call, so ``adjust_counts`` never ran and no
    ``AssetRemovedFromCollection`` events were emitted — the collection's
    ``asset_count`` drifted above reality and the projection never learned about
    removals that had actually happened.
    """

    def test_count_and_events_still_happen_when_a_tombstone_write_fails(self, ctx):
        service, repo, publisher = ctx
        collection = _create(service, membership_type="hybrid")
        service.add_items(
            collection.collection_id, _items(["a-1", "a-2"]), _caller(), added_via="rule"
        )
        before = repo.get_collection(collection.collection_id).asset_count

        def explode(_exclusion):
            raise RuntimeError("dynamo throttled")

        original = repo.add_exclusion
        repo.add_exclusion = explode
        try:
            result = service.remove_items(
                collection.collection_id, _keys(["a-1", "a-2"]), _caller()
            )
        finally:
            repo.add_exclusion = original

        # Both assets are gone and reported as removed.
        assert result["removed_count"] == 2
        assert _ids(repo.list_all_item_keys(collection.collection_id)) == set()
        # The failure is surfaced rather than silently swallowed.
        assert result["failed_exclusions"] == ["ASSET#a-1", "ASSET#a-2"]
        # And the count matches reality instead of drifting.
        assert repo.get_collection(collection.collection_id).asset_count == before - 2
        # One coalesced removal event per operation, naming both items.
        removals = [e for e in publisher.events if type(e).__name__ == "CollectionItemsRemoved"]
        assert len(removals) == 1
        assert removals[0].ref_keys == ["ASSET#a-1", "ASSET#a-2"]

    def test_exceeding_the_exclusion_cap_removes_nothing(self, ctx):
        """Fail before deleting, not halfway through.

        The cap used to be checked inside the loop, so an over-cap batch deleted
        assets and then raised, leaving the collection short of assets with an
        unchanged count.
        """
        from domain.models import MAX_EXCLUSIONS_PER_COLLECTION

        service, repo, _ = ctx
        collection = _create(service, membership_type="hybrid")
        asset_ids = [f"a-{i}" for i in range(3)]
        service.add_items(collection.collection_id, _items(asset_ids), _caller(), added_via="rule")

        # Fill the exclusion list to the cap so any further tombstone overflows.
        repo.list_exclusions = lambda _cid: {
            f"old-{i}" for i in range(MAX_EXCLUSIONS_PER_COLLECTION)
        }

        from domain.errors import CollectionValidationError

        with pytest.raises(CollectionValidationError):
            service.remove_items(collection.collection_id, _keys(asset_ids), _caller())

        # Nothing was deleted, so nothing is inconsistent.
        assert _ids(repo.list_all_item_keys(collection.collection_id)) == set(asset_ids)
        assert repo.get_collection(collection.collection_id).asset_count == len(asset_ids)


class TestExclusionTombstones:
    """the hybrid-collection fix."""

    def test_manual_removal_of_rule_added_asset_writes_exclusion(self, ctx):
        service, repo, _ = ctx
        collection = _create(service, membership_type="hybrid")
        service.add_items(collection.collection_id, _items(["a-1"]), _caller(), added_via="rule")
        result = service.remove_items(collection.collection_id, _keys(["a-1"]), _caller())
        assert result["excluded_from_rules"] == ["ASSET#a-1"]
        assert repo.list_exclusions(collection.collection_id) == {"ASSET#a-1"}

    def test_manual_removal_of_manual_asset_writes_no_exclusion(self, ctx):
        service, repo, _ = ctx
        collection = _create(service)
        service.add_items(collection.collection_id, _items(["a-1"]), _caller())
        result = service.remove_items(collection.collection_id, _keys(["a-1"]), _caller())
        assert result["excluded_from_rules"] == []
        assert repo.list_exclusions(collection.collection_id) == set()

    def test_rule_driven_removal_writes_no_exclusion(self, ctx):
        service, repo, _ = ctx
        collection = _create(service, membership_type="dynamic")
        service.add_items(collection.collection_id, _items(["a-1"]), _caller(), added_via="rule")
        service.remove_items(
            collection.collection_id, _keys(["a-1"]), _caller(), removed_via="rule"
        )
        assert repo.list_exclusions(collection.collection_id) == set()

    def test_reinclude_clears_the_tombstone(self, ctx):
        service, repo, _ = ctx
        collection = _create(service, membership_type="hybrid")
        service.add_items(collection.collection_id, _items(["a-1"]), _caller(), added_via="rule")
        service.remove_items(collection.collection_id, _keys(["a-1"]), _caller())
        service.reinclude_item(collection.collection_id, "ASSET#a-1", _caller())
        assert repo.list_exclusions(collection.collection_id) == set()


class TestBidirectionalReconciliation:
    """Evaluation adds *and* removes, honouring exclusions."""

    def test_adds_matched_assets(self, ctx):
        service, repo, _ = ctx
        collection = _create(service, membership_type="dynamic")
        stats = service.reconcile_rule_membership(collection.collection_id, {"a-1", "a-2"})
        assert stats == {"added": 2, "removed": 0}
        assert _ids(repo.list_all_item_keys(collection.collection_id)) == {"a-1", "a-2"}

    def test_removes_assets_that_no_longer_match(self, ctx):
        service, repo, _ = ctx
        collection = _create(service, membership_type="dynamic")
        service.reconcile_rule_membership(collection.collection_id, {"a-1", "a-2"})
        stats = service.reconcile_rule_membership(collection.collection_id, {"a-1"})
        assert stats == {"added": 0, "removed": 1}
        assert _ids(repo.list_all_item_keys(collection.collection_id)) == {"a-1"}

    def test_never_removes_manually_added_assets(self, ctx):
        """A hybrid collection's manual base set is stable."""
        service, repo, _ = ctx
        collection = _create(service, membership_type="hybrid")
        service.add_items(collection.collection_id, _items(["manual-1"]), _caller())
        stats = service.reconcile_rule_membership(collection.collection_id, {"a-1"})
        assert stats["removed"] == 0
        assert _ids(repo.list_all_item_keys(collection.collection_id)) == {"manual-1", "a-1"}

    def test_never_re_adds_excluded_assets(self, ctx):
        service, repo, _ = ctx
        collection = _create(service, membership_type="hybrid")
        service.reconcile_rule_membership(collection.collection_id, {"a-1"})
        # User manually removes the rule-added asset → tombstone.
        service.remove_items(collection.collection_id, _keys(["a-1"]), _caller())
        # A later evaluation still matches it, but must not re-add.
        stats = service.reconcile_rule_membership(collection.collection_id, {"a-1"})
        assert stats["added"] == 0
        assert _ids(repo.list_all_item_keys(collection.collection_id)) == set()

    def test_counts_track_reconciliation(self, ctx):
        service, repo, _ = ctx
        collection = _create(service, membership_type="dynamic")
        service.reconcile_rule_membership(collection.collection_id, {"a-1", "a-2", "a-3"})
        assert repo.get_collection(collection.collection_id).asset_count == 3
        service.reconcile_rule_membership(collection.collection_id, {"a-1"})
        assert repo.get_collection(collection.collection_id).asset_count == 1


# --- members (sharing) -----------------------------------------------------


class TestMembers:
    def test_add_member_persists_to_sharing_map(self, ctx):
        service, repo, publisher = ctx
        collection = _create(service)
        member = service.add_member(collection.collection_id, OTHER, _caller(), permission="editor")
        assert member.permission == "editor"
        stored = repo.get_collection(collection.collection_id)
        assert stored.shared_with_users[OTHER].permission == "editor"
        assert "CollectionShared" in publisher.types()

    def test_add_team_member(self, ctx):
        service, repo, _ = ctx
        collection = _create(service)
        service.add_member(
            collection.collection_id,
            TEAM,
            _caller(),
            principal_type="team",
            permission="contributor",
        )
        stored = repo.get_collection(collection.collection_id)
        assert stored.shared_with_teams[TEAM].permission == "contributor"

    def test_list_members_covers_users_and_teams(self, ctx):
        service, _, _ = ctx
        collection = _create(service)
        service.add_member(collection.collection_id, OTHER, _caller())
        service.add_member(collection.collection_id, TEAM, _caller(), principal_type="team")
        members = service.list_members(collection.collection_id, _caller())
        assert {(m.principal_type, m.principal_id) for m in members} == {
            ("user", OTHER),
            ("team", TEAM),
        }

    def test_remove_member_emits_revoked(self, ctx):
        service, repo, publisher = ctx
        collection = _create(service)
        service.add_member(collection.collection_id, OTHER, _caller())
        assert service.remove_member(collection.collection_id, OTHER, _caller()) is True
        assert repo.get_collection(collection.collection_id).shared_with_users == {}
        assert "ShareRevoked" in publisher.types()

    def test_remove_absent_member_returns_false(self, ctx):
        service, _, _ = ctx
        collection = _create(service)
        assert service.remove_member(collection.collection_id, "ghost", _caller()) is False

    def test_principal_can_remove_itself(self, ctx):
        service, _, _ = ctx
        collection = _create(service)
        service.add_member(collection.collection_id, OTHER, _caller(), permission="viewer")
        # A viewer cannot manage shares, but may remove its own.
        assert service.remove_member(collection.collection_id, OTHER, _caller(OTHER)) is True

    def test_sharing_with_owner_rejected(self, ctx):
        from domain.errors import CollectionValidationError

        service, _, _ = ctx
        collection = _create(service)
        with pytest.raises(CollectionValidationError):
            service.add_member(collection.collection_id, OWNER, _caller())

    def test_invalid_permission_rejected(self, ctx):
        from domain.errors import CollectionValidationError

        service, _, _ = ctx
        collection = _create(service)
        with pytest.raises(CollectionValidationError):
            service.add_member(collection.collection_id, OTHER, _caller(), permission="god")

    def test_editor_cannot_manage_members(self, ctx):
        from shared_utilities.exceptions import ForbiddenError

        service, _, _ = ctx
        collection = _create(service)
        service.add_member(collection.collection_id, OTHER, _caller(), permission="editor")
        with pytest.raises(ForbiddenError):
            service.add_member(collection.collection_id, "third", _caller(OTHER))


# --- team ownership --------------------------------------------------------


class TestOwnershipTransfer:
    def test_transfer_to_team(self, ctx):
        service, _, publisher = ctx
        collection = _create(service)
        updated = service.transfer_ownership(
            collection.collection_id, TEAM, _caller(team_roles={TEAM: "admin"})
        )
        assert updated.owner_team_id == TEAM
        assert updated.owner_id is None
        assert "CollectionOwnershipTransferred" in publisher.types()

    def test_transfer_requires_target_team_membership(self, ctx):
        from domain.errors import NotTeamMemberError

        service, _, _ = ctx
        collection = _create(service)
        with pytest.raises(NotTeamMemberError):
            service.transfer_ownership(collection.collection_id, TEAM, _caller())

    def test_shared_admin_cannot_transfer(self, ctx):
        from shared_utilities.exceptions import ForbiddenError

        service, _, _ = ctx
        collection = _create(service)
        service.add_member(collection.collection_id, OTHER, _caller(), permission="admin")
        with pytest.raises(ForbiddenError):
            service.transfer_ownership(
                collection.collection_id, TEAM, _caller(OTHER, team_roles={TEAM: "admin"})
            )


# --- favorites -------------------------------------------------------------


class TestFavorites:
    def test_add_list_remove(self, ctx):
        service, _, publisher = ctx
        collection = _create(service)
        service.add_favorite(collection.collection_id, _caller())
        favorites, cursor = service.list_favorites(_caller())
        assert [c.collection_id for c in favorites] == [collection.collection_id]
        assert cursor is None
        assert "CollectionFavorited" in publisher.types()

        service.remove_favorite(collection.collection_id, _caller(), TENANT)
        assert service.list_favorites(_caller())[0] == []
        assert "CollectionUnfavorited" in publisher.types()

    def test_favorites_are_paged(self, ctx):
        service, _, _ = ctx
        for i in range(4):
            collection = _create(service, name=f"F{i}")
            service.add_favorite(collection.collection_id, _caller())
        page, cursor = service.list_favorites(_caller(), limit=2)
        assert len(page) == 2
        assert cursor is not None
        rest, _ = service.list_favorites(_caller(), limit=10, cursor=cursor)
        assert len(rest) == 2

    def test_favorites_filtered_by_readability(self, ctx):
        service, _, _ = ctx
        collection = _create(service)
        service.add_favorite(collection.collection_id, _caller())
        # A different user favoriting is independent; they see nothing.
        assert service.list_favorites(_caller(OTHER))[0] == []

    def test_favoriting_requires_read(self, ctx):
        from shared_utilities.exceptions import ForbiddenError

        service, _, _ = ctx
        collection = _create(service)
        with pytest.raises(ForbiddenError):
            service.add_favorite(collection.collection_id, _caller(OTHER))


# --- rules ----------------------------------------------------------------


class TestRules:
    def _conditions(self):
        return [{"field": "metadata.department", "operator": "equals", "value": "Marketing"}]

    def test_create_and_list(self, ctx):
        service, _, _ = ctx
        collection = _create(service, membership_type="dynamic")
        rule = service.create_rule(
            collection.collection_id,
            _caller(),
            name="Marketing",
            rule_type="metadata",
            conditions=self._conditions(),
        )
        assert rule.rule_id
        assert len(service.list_rules(collection.collection_id, _caller())) == 1

    def test_semantic_rules_are_deferred(self, ctx):
        from domain.errors import CollectionValidationError

        service, _, _ = ctx
        collection = _create(service, membership_type="dynamic")
        with pytest.raises(CollectionValidationError):
            service.create_rule(
                collection.collection_id,
                _caller(),
                name="Vibes",
                rule_type="semantic",
                conditions=self._conditions(),
            )

    def test_rule_cap_enforced(self, ctx):
        from domain.errors import CollectionValidationError

        service, _, _ = ctx
        collection = _create(service, membership_type="dynamic")
        for i in range(20):
            service.create_rule(
                collection.collection_id,
                _caller(),
                name=f"Rule {i}",
                rule_type="metadata",
                conditions=self._conditions(),
            )
        with pytest.raises(CollectionValidationError):
            service.create_rule(
                collection.collection_id,
                _caller(),
                name="One too many",
                rule_type="metadata",
                conditions=self._conditions(),
            )

    def test_delete_rule_keeps_assets(self, ctx):
        service, repo, _ = ctx
        collection = _create(service, membership_type="dynamic")
        rule = service.create_rule(
            collection.collection_id,
            _caller(),
            name="R",
            rule_type="metadata",
            conditions=self._conditions(),
        )
        service.add_items(collection.collection_id, _items(["a-1"]), _caller(), added_via="rule")
        assert service.delete_rule(collection.collection_id, rule.rule_id, _caller()) is True
        assert _ids(repo.list_all_item_keys(collection.collection_id)) == {"a-1"}


# --- collection types -----------------------------------------------------


class TestCollectionTypes:
    def test_default_type_is_seeded_and_system(self, ctx):
        service, _, _ = ctx
        types = service.list_collection_types()
        assert [t.type_id for t in types] == ["default"]
        assert types[0].is_system is True

    def test_seed_is_idempotent(self, ctx):
        service, _, _ = ctx
        assert service.seed_default_type(TENANT) is False

    def test_create_custom_type(self, ctx):
        service, _, publisher = ctx
        created = service.create_collection_type(
            tenant_id=TENANT,
            type_id="campaign",
            name="Campaign",
            caller=_caller(),
            schema_id="campaign-schema-v1",
        )
        assert created.type_id == "campaign"
        assert created.is_system is False
        assert "CollectionTypeCreated" in publisher.types()

    def test_duplicate_type_rejected(self, ctx):
        from domain.errors import NameConflictError

        service, _, _ = ctx
        service.create_collection_type(
            tenant_id=TENANT, type_id="campaign", name="Campaign", caller=_caller()
        )
        with pytest.raises(NameConflictError):
            service.create_collection_type(
                tenant_id=TENANT, type_id="campaign", name="Dup", caller=_caller()
            )

    def test_system_type_cannot_be_modified_or_deleted(self, ctx):
        from domain.errors import CollectionValidationError

        service, _, _ = ctx
        with pytest.raises(CollectionValidationError):
            service.update_collection_type("default", {"name": "X"}, _caller(), TENANT)
        with pytest.raises(CollectionValidationError):
            service.delete_collection_type("default", _caller(), TENANT)

    def test_type_in_use_cannot_be_deleted(self, ctx):
        from domain.errors import CollectionTypeInUseError

        service, _, _ = ctx
        service.create_collection_type(
            tenant_id=TENANT, type_id="campaign", name="Campaign", caller=_caller()
        )
        _create(service, collection_type_id="campaign")
        with pytest.raises(CollectionTypeInUseError):
            service.delete_collection_type("campaign", _caller(), TENANT)

    def test_unused_custom_type_deleted(self, ctx):
        service, _, publisher = ctx
        service.create_collection_type(
            tenant_id=TENANT, type_id="campaign", name="Campaign", caller=_caller()
        )
        assert service.delete_collection_type("campaign", _caller(), TENANT) is True
        assert "CollectionTypeDeleted" in publisher.types()

    def test_update_custom_type(self, ctx):
        service, _, publisher = ctx
        service.create_collection_type(
            tenant_id=TENANT, type_id="campaign", name="Campaign", caller=_caller()
        )
        updated = service.update_collection_type(
            "campaign", {"name": "Campaigns", "color": "#fff"}, _caller(), TENANT
        )
        assert updated.name == "Campaigns"
        assert updated.color == "#fff"
        assert "CollectionTypeUpdated" in publisher.types()


# --- event resilience ------------------------------------------------------


class TestEventResilience:
    def test_publish_failure_does_not_fail_the_write(self, ctx):
        service, repo, _ = ctx

        class Exploding:
            def publish(self, event):  # noqa: ANN001, ARG002
                raise RuntimeError("bus down")

        from domain.services import CollectionsService

        resilient = CollectionsService(repo, Exploding())
        collection = resilient.create_collection(
            name="Still works", caller=_caller(), tenant_id=TENANT
        )
        assert repo.get_collection(collection.collection_id).name == "Still works"


class TestSortFieldAliases:
    """A camelCase sort field must sort, not silently fall back.

    The wire convention is camelCase and the route passes ``sortBy`` straight
    through, but the sort map is keyed on the internal snake_case names. A caller
    asking for ``updatedAt`` therefore hit the ``keys.get(...)`` default: the
    request succeeded and quietly ignored what was asked for, which is worse than
    rejecting it.
    """

    def _seed(self, service):
        # Names deliberately out of creation order so a real sort is observable.
        for name in ("Charlie", "alpha", "Bravo"):
            _create(service, name=name)

    def test_name_ascending_is_case_insensitive(self, ctx):
        service, _, _ = ctx
        self._seed(service)
        page, _ = service.list_collections(_caller(), sort_by="name", sort_order="asc")
        assert [c.name for c in page] == ["alpha", "Bravo", "Charlie"]

    def test_camel_case_asset_count_sorts(self, ctx):
        """Constructed so assetCount order is the OPPOSITE of the fallback.

        `add_assets` does not bump `updated_at`, so creating Big first and Small
        second makes the default (updatedAt desc) yield Small, Big — while
        assetCount desc must yield Big, Small. Without that opposition the test
        would pass whether or not the alias resolved.
        """
        service, _, _ = ctx
        big = _create(service, name="Big")
        small = _create(service, name="Small")
        service.add_items(big.collection_id, _items(["a-1", "a-2"]), _caller())
        service.add_items(small.collection_id, _items(["a-3"]), _caller())

        default_page, _ = service.list_collections(_caller())
        default_names = [c.name for c in default_page]
        assert default_names.index("Small") < default_names.index("Big"), (
            "precondition: the fallback sort must put Small first"
        )

        page, _ = service.list_collections(_caller(), sort_by="assetCount", sort_order="desc")
        names = [c.name for c in page]
        assert names.index("Big") < names.index("Small"), (
            "assetCount was ignored and the default sort applied"
        )

    def test_camel_case_matches_the_internal_spelling(self, ctx):
        service, _, _ = ctx
        self._seed(service)
        camel, _ = service.list_collections(_caller(), sort_by="updatedAt", sort_order="asc")
        snake, _ = service.list_collections(_caller(), sort_by="updated_at", sort_order="asc")
        assert [c.collection_id for c in camel] == [c.collection_id for c in snake]

    def test_an_unknown_field_still_falls_back(self, ctx):
        """Unknown is not the same as misspelled; a bad field must not raise."""
        service, _, _ = ctx
        self._seed(service)
        page, _ = service.list_collections(_caller(), sort_by="nonsense", sort_order="desc")
        assert len(page) == 3


# ---------------------------------------------------------------------------
# Items beyond whole assets
# ---------------------------------------------------------------------------

_RANGE = {
    "kind": "time_range",
    "timeRange": {"start_time": {"value": 2, "rate": 1}, "duration": {"value": 3, "rate": 1}},
}
_SEG_KEY = "ASEG#a-1#T#0000000002000000#0000000005000000"


def _validation_error():
    from domain.errors import CollectionValidationError

    return CollectionValidationError


def _segment(asset_id="a-1", extent=None, provenance=None):
    item = {"ref": {"kind": "asset_segment", "assetId": asset_id, "extent": extent or _RANGE}}
    if provenance:
        item["provenance"] = provenance
    return item


class TestSegmentItems:
    def test_a_segment_and_its_asset_are_two_items_with_distinct_keys(self, ctx):
        service, repo, publisher = ctx
        collection = _create(service)
        result = service.add_items(
            collection.collection_id,
            [_segment(provenance=[{"namespace": "shots", "version": 2, "rowId": "r-1"}])]
            + _items(["a-1"]),
            _caller(),
        )
        assert [i["ref_key"] for i in result["added"]["items"]] == [_SEG_KEY, "ASSET#a-1"]
        assert repo.get_collection(collection.collection_id).asset_count == 2
        stored = repo.get_item(collection.collection_id, _SEG_KEY)
        assert stored.provenance == [{"namespace": "shots", "version": 2, "rowId": "r-1"}]
        assert stored.asset_id == "a-1"
        added = publisher.of("CollectionItemAdded")
        assert [e.asset_id for e in added] == ["a-1", "a-1"], "events name the OWNING asset"

    def test_positions_append_in_request_order(self, ctx):
        service, repo, _ = ctx
        collection = _create(service)
        service.add_items(collection.collection_id, _items(["b", "a"]), _caller())
        service.add_items(collection.collection_id, _items(["c"]), _caller())
        assert [i.ref_key for i in repo.list_all_items(collection.collection_id)] == [
            "ASSET#b",
            "ASSET#a",
            "ASSET#c",
        ]

    def test_an_entity_is_refused(self, ctx):
        service, _, _ = ctx
        collection = _create(service)
        with pytest.raises(_validation_error(), match="assets and asset segments only"):
            service.add_items(
                collection.collection_id, [{"ref": {"kind": "entity", "entityId": "e"}}], _caller()
            )

    def test_a_location_shaped_ref_is_refused_by_the_shared_parser(self, ctx):
        service, _, _ = ctx
        collection = _create(service)
        with pytest.raises(_validation_error(), match="Invalid item"):
            service.add_items(
                collection.collection_id,
                [{"ref": {"kind": "asset", "assetId": "a", "uri": "s3://b/k"}}],
                _caller(),
            )

    def test_replace_changes_the_extent_at_the_same_position(self, ctx):
        service, repo, publisher = ctx
        collection = _create(service)
        service.add_items(collection.collection_id, _items(["a-0"]) + [_segment()], _caller())
        wider = {
            "kind": "time_range",
            "timeRange": {
                "start_time": {"value": 1, "rate": 1},
                "duration": {"value": 5, "rate": 1},
            },
        }
        replaced = service.replace_item(
            collection.collection_id, _SEG_KEY, _segment(extent=wider), _caller()
        )
        assert replaced.ref_key == "ASEG#a-1#T#0000000001000000#0000000006000000"
        items = repo.list_all_items(collection.collection_id)
        assert [i.ref_key for i in items] == ["ASSET#a-0", replaced.ref_key]
        assert items[1].position == 2048, "the replacement took the old item's slot"
        assert repo.get_collection(collection.collection_id).asset_count == 2
        assert publisher.of("CollectionItemsRemoved")[-1].ref_keys == [_SEG_KEY]

    def test_replace_must_keep_the_owning_asset(self, ctx):
        service, _, _ = ctx
        collection = _create(service)
        service.add_items(collection.collection_id, [_segment()], _caller())
        with pytest.raises(_validation_error(), match="same owning asset"):
            service.replace_item(
                collection.collection_id, _SEG_KEY, _segment(asset_id="a-2"), _caller()
            )

    def test_reorder_by_midpoint_and_renumber_when_the_gap_closes(self, ctx):
        service, repo, _ = ctx
        collection = _create(service)
        service.add_items(collection.collection_id, _items(["a", "b", "c"]), _caller())
        items = service.reorder_item(
            collection.collection_id, "ASSET#c", _caller(), after="ASSET#a", before="ASSET#b"
        )
        assert [i.ref_key for i in items] == ["ASSET#a", "ASSET#c", "ASSET#b"]
        assert items[1].position == (1024 + 2048) // 2
        # Squeeze the gap shut: a and c now sit at 1024 and 1536; force adjacency.
        repo.set_position(collection.collection_id, "ASSET#c", 1025)
        items = service.reorder_item(
            collection.collection_id, "ASSET#b", _caller(), after="ASSET#a", before="ASSET#c"
        )
        assert [i.ref_key for i in items] == ["ASSET#a", "ASSET#b", "ASSET#c"]
        positions = [i.position for i in items]
        assert positions == sorted(positions) and len(set(positions)) == 3

    def test_reorder_to_the_start_and_end(self, ctx):
        service, _, _ = ctx
        collection = _create(service)
        service.add_items(collection.collection_id, _items(["a", "b", "c"]), _caller())
        items = service.reorder_item(
            collection.collection_id, "ASSET#c", _caller(), after=None, before="ASSET#a"
        )
        assert [i.ref_key for i in items] == ["ASSET#c", "ASSET#a", "ASSET#b"]
        items = service.reorder_item(
            collection.collection_id, "ASSET#c", _caller(), after="ASSET#b", before=None
        )
        assert [i.ref_key for i in items] == ["ASSET#a", "ASSET#b", "ASSET#c"]

    def test_reorder_refuses_non_adjacent_neighbours(self, ctx):
        service, _, _ = ctx
        collection = _create(service)
        service.add_items(collection.collection_id, _items(["a", "b", "c", "d"]), _caller())
        with pytest.raises(_validation_error(), match="not adjacent"):
            service.reorder_item(
                collection.collection_id, "ASSET#d", _caller(), after="ASSET#a", before="ASSET#c"
            )

    def test_rules_never_touch_a_manually_added_segment_of_a_matched_asset(self, ctx):
        service, repo, _ = ctx
        collection = _create(service)
        service.add_items(collection.collection_id, [_segment()], _caller())
        # The rule matches a-1: it adds the WHOLE asset and leaves the segment alone.
        service.reconcile_rule_membership(collection.collection_id, {"a-1"}, actor="rule")
        keys = repo.list_all_item_keys(collection.collection_id)
        assert keys == {_SEG_KEY, "ASSET#a-1"}
        # The rule stops matching: only the rule-added whole asset goes.
        service.reconcile_rule_membership(collection.collection_id, set(), actor="rule")
        assert repo.list_all_item_keys(collection.collection_id) == {_SEG_KEY}
