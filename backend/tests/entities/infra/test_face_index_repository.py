"""``IdentityRepository`` — the face-index rows, against moto.

Everything here is a TRANSACTION property that a read-then-write would only hope for:

* the custom-index claim and the cap counter move together, so the 11th index is
  refused by DynamoDB and not by a count that was true a moment ago;
* the home index on ``EPROFILE#`` is conditional, so a second attach cannot move a
  person to another index;
* the index row's ``face_count`` rides in the attach transaction, so the management
  surface's number is true;
* a type routes to at most one index, and moving it is one transaction;
* a lapsed claim can be taken over, a live one cannot;
* a legacy default row (written before this feature) reads with the new defaults.

"""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

_entities_src = str(Path(__file__).resolve().parents[2].parent / "src" / "entities")
if _entities_src not in sys.path:
    sys.path.insert(0, _entities_src)

os.environ.setdefault("ENTITIES_DATA_TABLE_NAME", "test-entities-table")

os.environ.setdefault("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")

import boto3  # noqa: E402
import pytest  # noqa: E402
from infra import identity_keys as keys  # noqa: E402
from infra import identity_repository as repo_module  # noqa: E402
from infra.identity_repository import (  # noqa: E402
    FaceIndexCapError,
    FaceIndexConflictError,
    HomeIndexMismatchError,
    IdentityRepository,
)
from moto import mock_aws  # noqa: E402

from tests._support.activity import make_test_ctx
from tests._support.entity_tables import seed_core

TABLE = "test-entities-table"
TENANT = "tenant-1"
DEFAULT_ID = "mlake-dev-t-tenant-1-a1a1a1a1"
CUSTOM_A = f"{DEFAULT_ID}-alpha"
CUSTOM_B = f"{DEFAULT_ID}-beta"
AUTH = {"review_id": "rev-1"}
BY = {"principal": "user-1", "principal_type": "user"}


@pytest.fixture()
def repo(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", TABLE)
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    with mock_aws():
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        monkeypatch.setattr(repo_module, "_resource", None)
        monkeypatch.setattr(repo_module, "_dynamodb_client", None)
        yield IdentityRepository()


def _activate_default(repo):
    repo.claim_collection(TENANT, DEFAULT_ID)
    repo.activate_collection(TENANT, DEFAULT_ID, face_model_version="7.0", arn="arn:d")


def _claim_custom(repo, collection_id, slug, *, max_custom=10):
    return repo.claim_custom_collection(
        TENANT,
        collection_id,
        default_collection_id=DEFAULT_ID,
        index_slug=slug,
        display_name=slug.title(),
        searchable=True,
        created_by=BY,
        max_custom=max_custom,
    )


def _attach(repo, entity_id, collection_id, face_id):
    seed_core(TABLE, TENANT, entity_id)
    return repo.attach_face(
        TENANT,
        entity_id,
        face_id=face_id,
        collection_id=collection_id,
        face_model_version="7.0",
        source_asset_id="asset-1",
        source_representation_id="rep-1",
        frame_time_ms=0,
        bounding_box={},
        crop_key="k",
        attached_by=BY,
        authorized_by=AUTH,
        ctx=make_test_ctx(),
    )


class TestCustomClaimAndCap:
    def test_claim_increments_the_counter_in_the_same_transaction(self, repo):
        _activate_default(repo)
        _claim_custom(repo, CUSTOM_A, "alpha")
        default = repo.get_collection(TENANT, DEFAULT_ID)
        assert default["custom_index_count"] == 1
        row = repo.get_collection(TENANT, CUSTOM_A)
        assert row["status"] == "provisioning"
        assert row["is_default"] is False
        assert row["index_slug"] == "alpha"

    def test_the_cap_is_a_condition_not_a_count(self, repo):
        _activate_default(repo)
        _claim_custom(repo, CUSTOM_A, "alpha", max_custom=1)
        with pytest.raises(FaceIndexCapError):
            _claim_custom(repo, CUSTOM_B, "beta", max_custom=1)
        assert repo.get_collection(TENANT, CUSTOM_B) is None
        assert repo.get_collection(TENANT, DEFAULT_ID)["custom_index_count"] == 1

    def test_a_duplicate_slug_is_a_conflict_and_does_not_burn_a_slot(self, repo):
        _activate_default(repo)
        _claim_custom(repo, CUSTOM_A, "alpha")
        with pytest.raises(FaceIndexConflictError):
            _claim_custom(repo, CUSTOM_A, "alpha")
        assert repo.get_collection(TENANT, DEFAULT_ID)["custom_index_count"] == 1

    def test_a_custom_index_needs_an_active_default(self, repo):
        """No default row → the counter update's condition fails. The provisioner
        creates the default first; the repository refuses rather than inventing one."""
        with pytest.raises(Exception):  # noqa: B017 — TransactionCanceled surfaces raw
            _claim_custom(repo, CUSTOM_A, "alpha")

    def test_rollback_gives_the_slot_back(self, repo):
        _activate_default(repo)
        _claim_custom(repo, CUSTOM_A, "alpha")
        repo.rollback_claim(TENANT, CUSTOM_A, default_collection_id=DEFAULT_ID)
        assert repo.get_collection(TENANT, CUSTOM_A) is None
        assert repo.get_collection(TENANT, DEFAULT_ID)["custom_index_count"] == 0

    def test_delete_row_gives_the_slot_back(self, repo):
        _activate_default(repo)
        _claim_custom(repo, CUSTOM_A, "alpha")
        repo.activate_collection(TENANT, CUSTOM_A, face_model_version="7.0", arn="a")
        repo.delete_collection_row(TENANT, CUSTOM_A, default_collection_id=DEFAULT_ID)
        assert repo.get_collection(TENANT, CUSTOM_A) is None
        assert repo.get_collection(TENANT, DEFAULT_ID)["custom_index_count"] == 0


class TestStaleClaims:
    def test_a_live_claim_cannot_be_taken_over(self, repo):
        repo.claim_collection(TENANT, DEFAULT_ID)
        assert repo.take_over_stale_claim(TENANT, DEFAULT_ID, lease_seconds=120) is None

    def test_a_lapsed_claim_can(self, repo):
        repo.claim_collection(TENANT, DEFAULT_ID)
        stale = (datetime.now(UTC) - timedelta(seconds=600)).isoformat()
        boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE).update_item(
            Key={"PK": f"TENANT#{TENANT}", "SK": keys.face_collection_sk(DEFAULT_ID)},
            UpdateExpression="SET claimed_at = :c",
            ExpressionAttributeValues={":c": stale},
        )
        taken = repo.take_over_stale_claim(TENANT, DEFAULT_ID, lease_seconds=120)
        assert taken is not None
        assert taken["claimed_at"] > stale

    def test_an_active_row_is_never_taken_over(self, repo):
        _activate_default(repo)
        assert repo.take_over_stale_claim(TENANT, DEFAULT_ID, lease_seconds=0) is None


class TestStickyHome:
    def test_first_attach_records_the_home_and_bumps_both_counts(self, repo):
        _activate_default(repo)
        _attach(repo, "e-1", DEFAULT_ID, "f-1")
        profile = repo.get_face_profile(TENANT, "e-1")
        assert profile["collection_id"] == DEFAULT_ID
        assert profile["face_count"] == 1
        assert repo.get_collection(TENANT, DEFAULT_ID)["face_count"] == 1
        face = repo.list_faces(TENANT, "e-1")[0]
        assert face["collection_id"] == DEFAULT_ID

    def test_a_second_attach_to_another_index_is_refused(self, repo):
        _activate_default(repo)
        _claim_custom(repo, CUSTOM_A, "alpha")
        repo.activate_collection(TENANT, CUSTOM_A, face_model_version="7.0", arn="a")
        _attach(repo, "e-1", DEFAULT_ID, "f-1")
        with pytest.raises(HomeIndexMismatchError):
            _attach(repo, "e-1", CUSTOM_A, "f-2")
        # Nothing moved, nothing double-counted.
        assert repo.get_face_profile(TENANT, "e-1")["face_count"] == 1
        assert repo.get_collection(TENANT, CUSTOM_A)["face_count"] == 0
        assert repo.list_faces(TENANT, "e-1", include_deactivated=True) == repo.list_faces(
            TENANT, "e-1"
        )

    def test_attach_to_a_missing_index_row_is_refused(self, repo):
        """The third transact item's ``attribute_exists`` — a vector must never be
        counted against an index the registry does not know."""
        with pytest.raises(Exception):  # noqa: B017
            _attach(repo, "e-1", CUSTOM_B, "f-1")

    def test_a_repeat_of_the_same_face_converges_on_the_stored_row(self, repo):
        """IndexFaces returns the SAME FaceId for a repeat of the same image, collection
        and ExternalImageId — which is what every re-run of a pipeline does for a reused
        identity. That used to cancel the transaction, surface as a 409, and have the
        route report the identity's own registered vector as an orphan."""
        _activate_default(repo)
        first = _attach(repo, "e-1", DEFAULT_ID, "f-1")
        again = _attach(repo, "e-1", DEFAULT_ID, "f-1")
        assert again["rekognition_face_id"] == first["rekognition_face_id"] == "f-1"
        assert again["indexed_at"] == first["indexed_at"]
        # Counted once, on the profile and on the index.
        assert repo.get_face_profile(TENANT, "e-1")["face_count"] == 1
        assert repo.get_collection(TENANT, DEFAULT_ID)["face_count"] == 1
        assert len(repo.list_faces(TENANT, "e-1")) == 1

    def test_an_identity_can_hold_more_than_the_former_cap(self, repo):
        """No per-identity limit: past the old 32, faces still attach and count."""
        _activate_default(repo)
        for index in range(40):
            _attach(repo, "e-1", DEFAULT_ID, f"f-{index}")
        assert repo.get_face_profile(TENANT, "e-1")["face_count"] == 40
        assert len(repo.list_faces(TENANT, "e-1")) == 40

    def test_the_same_face_id_on_another_entity_is_not_a_repeat(self, repo):
        """The row is keyed on (entity, face id); another entity's row never matches."""
        _activate_default(repo)
        _attach(repo, "e-1", DEFAULT_ID, "f-1")
        row = _attach(repo, "e-2", DEFAULT_ID, "f-1")
        assert row["entity_id"] == "e-2"
        assert repo.get_face_profile(TENANT, "e-2")["face_count"] == 1

    def test_deactivate_and_delete_decrement_the_index_count(self, repo):
        _activate_default(repo)
        _attach(repo, "e-1", DEFAULT_ID, "f-1")
        _attach(repo, "e-1", DEFAULT_ID, "f-2")
        repo.deactivate_face(TENANT, "e-1", "f-1", ctx=make_test_ctx())
        assert repo.get_collection(TENANT, DEFAULT_ID)["face_count"] == 1
        deleted = repo.delete_face_rows(TENANT, "e-1")
        assert deleted == 2  # both rows, including the deactivated one
        assert repo.get_collection(TENANT, DEFAULT_ID)["face_count"] == 0  # only the live one


class TestTypeRoutes:
    def test_a_type_routes_to_at_most_one_index(self, repo):
        repo.set_type_routes(TENANT, CUSTOM_A, ["character", "mascot"])
        repo.set_type_routes(TENANT, CUSTOM_B, ["mascot"])
        assert repo.list_type_routes(TENANT) == {"character": CUSTOM_A, "mascot": CUSTOM_B}
        assert repo.find_collection_for_type(TENANT, "mascot") == CUSTOM_B
        assert repo.find_collection_for_type(TENANT, "person") is None

    def test_setting_a_shorter_list_removes_the_dropped_types(self, repo):
        repo.set_type_routes(TENANT, CUSTOM_A, ["character", "mascot"])
        repo.set_type_routes(TENANT, CUSTOM_A, ["character"])
        assert repo.list_type_routes(TENANT) == {"character": CUSTOM_A}

    def test_clear_removes_only_that_indexs_routes(self, repo):
        repo.set_type_routes(TENANT, CUSTOM_A, ["character"])
        repo.set_type_routes(TENANT, CUSTOM_B, ["mascot"])
        assert repo.clear_type_routes_for(TENANT, CUSTOM_A) == 1
        assert repo.list_type_routes(TENANT) == {"mascot": CUSTOM_B}


class TestLegacyRows:
    def test_a_pre_feature_default_row_reads_with_the_new_defaults(self, repo):
        boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE).put_item(
            Item={
                "PK": f"TENANT#{TENANT}",
                "SK": keys.face_collection_sk(DEFAULT_ID),
                "item_type": "face_collection",
                "tenant_id": TENANT,
                "collection_id": DEFAULT_ID,
                "status": "active",
                "face_model_version": "7.0",
                "face_count": 3,
                "created_at": "2026-01-01T00:00:00+00:00",
            }
        )
        row = repo.get_collection(TENANT, DEFAULT_ID)
        assert row["index_slug"] == "default"
        assert row["is_default"] is True
        assert row["searchable"] is True
        assert row["custom_index_count"] == 0
        assert row["face_count"] == 3
        # And a custom claim against it works: the counter starts from the default.
        _claim_custom(repo, CUSTOM_A, "alpha")
        assert repo.get_collection(TENANT, DEFAULT_ID)["custom_index_count"] == 1


class TestProfilePaging:
    def test_pages_profiles_by_collection(self, repo):
        _activate_default(repo)
        _claim_custom(repo, CUSTOM_A, "alpha")
        repo.activate_collection(TENANT, CUSTOM_A, face_model_version="7.0", arn="a")
        for i in range(5):
            _attach(repo, f"e-{i}", CUSTOM_A if i % 2 else DEFAULT_ID, f"f-{i}")
        seen: list[str] = []
        start = None
        while True:
            items, start = repo.page_profiles_by_collection(
                TENANT, CUSTOM_A, start_key=start, limit=2
            )
            seen.extend(str(i["entity_id"]) for i in items)
            if not start:
                break
        assert sorted(seen) == ["e-1", "e-3"]


class TestLifecycleProjection:
    def test_last_writer_wins_on_observed_at(self, repo):
        repo.put_tenant_lifecycle("t1", "active", observed_at="2026-01-02T00:00:00+00:00")
        repo.put_tenant_lifecycle("t1", "deleted", observed_at="2026-01-03T00:00:00+00:00")
        # A LATE TenantCreated must not resurrect the tenant.
        repo.put_tenant_lifecycle("t1", "active", observed_at="2026-01-01T00:00:00+00:00")
        assert repo.get_tenant_lifecycle("t1")["status"] == "deleted"

    def test_lists_only_active(self, repo):
        repo.put_tenant_lifecycle("a", "active")
        repo.put_tenant_lifecycle("b", "suspended")
        repo.put_tenant_lifecycle("c", "active")
        assert repo.list_active_tenants() == ["a", "c"]
