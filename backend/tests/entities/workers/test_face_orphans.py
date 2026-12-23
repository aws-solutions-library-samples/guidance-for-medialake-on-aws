"""Orphaned face vectors — recorded, erased with their identity, reconciled by the sweep.

A vector in a tenant collection that no ``EFACE#`` row owns is invisible to identity
erasure, which walks rows. So "we erased that person" could leave their vector matching
every later search. The attach path now RECORDS the orphans it knows it left
(``ORPHANFACE#``), erasure deletes an identity's recorded orphans, and the retention
sweeper's pass 4 finds the ones nobody recorded and deletes any that stay unowned past
the grace period.

Everything runs against the real repository on moto; only Rekognition is faked.

"""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime
from pathlib import Path

_entities_src = str(Path(__file__).resolve().parents[2].parent / "src" / "entities")
if _entities_src not in sys.path:
    sys.path.insert(0, _entities_src)

os.environ.setdefault("ENTITIES_DATA_TABLE_NAME", "test-entities-table")

os.environ.setdefault("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")

import boto3  # noqa: E402
import pytest  # noqa: E402
from infra import identity_repository as repo_module  # noqa: E402
from infra.identity_repository import IdentityRepository  # noqa: E402
from moto import mock_aws  # noqa: E402

from tests._support.activity import make_test_ctx
from tests._support.entity_tables import seed_core

TABLE = "test-entities-table"
TENANT = "tenant-1"
INDEX = "mlake-dev-t-tenant-1-a1a1a1a1"
OTHER_INDEX = f"{INDEX}-cast"
NOW = datetime(2026, 9, 25, 12, 0, tzinfo=UTC)
DAY = 24 * 3600.0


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
        identity = IdentityRepository()
        identity.put_tenant_lifecycle(TENANT, "active")
        for collection_id in (INDEX, OTHER_INDEX):
            identity.claim_collection(TENANT, collection_id)
            identity.activate_collection(
                TENANT, collection_id, face_model_version="7.0", arn=f"arn:{collection_id}"
            )
        yield identity


def _attach(repo, entity_id, face_id, collection_id=INDEX):
    seed_core(TABLE, TENANT, entity_id)
    repo.attach_face(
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
        attached_by={"principal": "pipeline-node"},
        authorized_by={"policy_ref": "faces/unattended-resolve@v1", "run_id": "run-1"},
        ctx=make_test_ctx(),
    )


class FakeRekognition:
    """The collections as Rekognition holds them: {collection_id: {face_id: entity_id}}."""

    def __init__(self, faces: dict[str, dict[str, str]]):
        self.faces = faces
        self.deleted: list[tuple[str, str]] = []

    def list_faces(self, collection_id):
        return [
            {"FaceId": face_id, "ExternalImageId": entity_id}
            for face_id, entity_id in self.faces.get(collection_id, {}).items()
        ]

    def delete_faces(self, collection_id, face_ids):
        gone = [f for f in face_ids if f in self.faces.get(collection_id, {})]
        for face_id in gone:
            del self.faces[collection_id][face_id]
            self.deleted.append((collection_id, face_id))
        return len(gone)


# ---------------------------------------------------------------------------
# The records
# ---------------------------------------------------------------------------


class TestOrphanRecords:
    def test_the_earliest_sighting_sticks(self, repo):
        """The grace period runs from when the orphan was FIRST known; a later sighting
        must not restart it, or a vector sighted daily would never age out."""
        assert repo.record_orphan_face(
            TENANT,
            collection_id=INDEX,
            face_id="f-1",
            entity_id="e-1",
            reason="row_write_failed",
            first_seen_epoch=100.0,
        )
        assert not repo.record_orphan_face(
            TENANT,
            collection_id=INDEX,
            face_id="f-1",
            entity_id="e-1",
            reason="sweep_found",
            first_seen_epoch=900.0,
        )
        (row,) = repo.list_orphan_faces(TENANT)
        assert float(row["first_seen_epoch"]) == 100.0
        assert row["reason"] == "row_write_failed"

    def test_listing_by_identity_finds_its_orphans_in_any_index(self, repo):
        repo.record_orphan_face(
            TENANT, collection_id=INDEX, face_id="f-1", entity_id="e-1", reason="r"
        )
        repo.record_orphan_face(
            TENANT, collection_id=OTHER_INDEX, face_id="f-2", entity_id="e-1", reason="r"
        )
        repo.record_orphan_face(
            TENANT, collection_id=INDEX, face_id="f-3", entity_id="e-2", reason="r"
        )
        mine = {
            (r["collection_id"], r["rekognition_face_id"])
            for r in repo.list_orphan_faces(TENANT, entity_id="e-1")
        }
        assert mine == {(INDEX, "f-1"), (OTHER_INDEX, "f-2")}

    def test_registered_ids_are_the_active_face_rows(self, repo):
        _attach(repo, "e-1", "f-registered")
        assert repo.registered_face_ids(TENANT) == {"f-registered"}
        assert repo.face_row_is_active(TENANT, "e-1", "f-registered")
        assert not repo.face_row_is_active(TENANT, "e-1", "f-other")


# ---------------------------------------------------------------------------
# Erasure
# ---------------------------------------------------------------------------


@pytest.fixture()
def erasure(repo, monkeypatch):
    from workers.erasure import handler

    monkeypatch.setattr(handler, "_identity", repo)
    return handler


class TestErasureFindsOrphans:
    def test_the_plan_includes_the_identitys_orphans_wherever_they_live(self, repo, erasure):
        repo.record_orphan_face(
            TENANT, collection_id=OTHER_INDEX, face_id="f-stray", entity_id="e-1", reason="r"
        )
        repo.record_orphan_face(
            TENANT, collection_id=INDEX, face_id="f-else", entity_id="e-2", reason="r"
        )
        plan = erasure._enumerate(TENANT, "e-1")
        assert plan.orphans == [(OTHER_INDEX, "f-stray")]

    def test_the_vectors_are_deleted_and_then_the_records(self, repo, erasure, monkeypatch):
        fake = FakeRekognition({OTHER_INDEX: {"f-stray": "e-1"}, INDEX: {"f-else": "e-2"}})
        monkeypatch.setattr(erasure.clients, "delete_faces", fake.delete_faces)
        repo.record_orphan_face(
            TENANT, collection_id=OTHER_INDEX, face_id="f-stray", entity_id="e-1", reason="r"
        )
        repo.record_orphan_face(
            TENANT, collection_id=INDEX, face_id="f-else", entity_id="e-2", reason="r"
        )

        deleted = erasure._erase_orphans(TENANT, erasure._enumerate(TENANT, "e-1").orphans)

        assert deleted == 1
        assert fake.deleted == [(OTHER_INDEX, "f-stray")]
        assert repo.list_orphan_faces(TENANT, entity_id="e-1") == []
        # Somebody else's orphan is not this erasure's business.
        assert len(repo.list_orphan_faces(TENANT, entity_id="e-2")) == 1

    def test_a_rerun_after_the_vector_went_is_idempotent(self, repo, erasure, monkeypatch):
        fake = FakeRekognition({})
        monkeypatch.setattr(erasure.clients, "delete_faces", fake.delete_faces)
        repo.record_orphan_face(
            TENANT, collection_id=INDEX, face_id="f-1", entity_id="e-1", reason="r"
        )
        assert erasure._erase_orphans(TENANT, [(INDEX, "f-1")]) == 0
        assert repo.list_orphan_faces(TENANT) == []

    def test_a_failed_delete_keeps_the_record_for_the_retry(self, repo, erasure, monkeypatch):
        """Vector first, record second: a record dropped before its vector is the gap."""
        repo.record_orphan_face(
            TENANT, collection_id=INDEX, face_id="f-1", entity_id="e-1", reason="r"
        )

        def boom(*_a, **_k):
            raise erasure.clients.ErasureStepError("throttled")

        monkeypatch.setattr(erasure.clients, "delete_faces", boom)
        with pytest.raises(erasure.clients.ErasureStepError):
            erasure._erase_orphans(TENANT, [(INDEX, "f-1")])
        assert len(repo.list_orphan_faces(TENANT)) == 1


# ---------------------------------------------------------------------------
# The sweep (pass 4)
# ---------------------------------------------------------------------------


@pytest.fixture()
def sweep(repo, monkeypatch):
    from workers.erasure import sweeper

    def _run(fake, *, now=NOW, grace_seconds=None):
        monkeypatch.setattr(sweeper.clients, "list_faces", fake.list_faces)
        monkeypatch.setattr(sweeper.clients, "delete_faces", fake.delete_faces)
        return sweeper.reconcile_face_orphans(now=now, grace_seconds=grace_seconds, identity=repo)

    return _run


class TestTheSweepReconcilesOrphans:
    def test_a_registered_vector_is_never_touched(self, repo, sweep):
        _attach(repo, "e-1", "f-1")
        fake = FakeRekognition({INDEX: {"f-1": "e-1"}})
        result = sweep(fake, grace_seconds=0)
        assert fake.deleted == []
        assert result["orphans_recorded"] == 0

    def test_a_first_sighting_is_recorded_not_deleted(self, repo, sweep):
        """The attach path stores the vector before its row: an unowned vector may be a
        row in flight, so the first sighting only starts the clock."""
        fake = FakeRekognition({INDEX: {"f-new": "e-1"}})
        result = sweep(fake)
        assert result["orphans_recorded"] == 1
        assert fake.deleted == []
        (row,) = repo.list_orphan_faces(TENANT)
        assert row["reason"] == "sweep_found"
        assert row["entity_id"] == "e-1"

    def test_an_orphan_inside_its_grace_period_survives(self, repo, sweep):
        repo.record_orphan_face(
            TENANT,
            collection_id=INDEX,
            face_id="f-1",
            entity_id="e-1",
            reason="row_write_failed",
            first_seen_epoch=NOW.timestamp() - DAY / 2,
        )
        fake = FakeRekognition({INDEX: {"f-1": "e-1"}})
        result = sweep(fake)
        assert result["orphans_in_grace"] == 1
        assert fake.deleted == []

    def test_a_deactivated_face_is_deleted_on_the_next_sweep_without_grace(self, repo, sweep):
        _attach(repo, "e-1", "f-1")
        assert repo.deactivate_face(TENANT, "e-1", "f-1", ctx=make_test_ctx()) is True
        fake = FakeRekognition({INDEX: {"f-1": "e-1"}})
        result = sweep(fake, now=datetime.now(UTC))
        assert fake.deleted == [(INDEX, "f-1")]
        assert result["orphans_in_grace"] == 0
        assert repo.list_orphan_faces(TENANT) == []

    def test_an_orphan_past_its_grace_period_is_deleted_with_its_record(self, repo, sweep):
        repo.record_orphan_face(
            TENANT,
            collection_id=INDEX,
            face_id="f-1",
            entity_id="e-1",
            reason="row_write_failed",
            first_seen_epoch=NOW.timestamp() - 2 * DAY,
        )
        fake = FakeRekognition({INDEX: {"f-1": "e-1"}})
        result = sweep(fake)
        assert fake.deleted == [(INDEX, "f-1")]
        assert result["orphans_deleted"] == 1
        assert repo.list_orphan_faces(TENANT) == []

    def test_a_vector_registered_since_the_snapshot_is_kept(self, repo, sweep, monkeypatch):
        """A retried attachment of the same crop can register the same face id at any
        time — the last check before a delete is a fresh read of the row."""
        repo.record_orphan_face(
            TENANT,
            collection_id=INDEX,
            face_id="f-1",
            entity_id="e-1",
            reason="row_write_failed",
            first_seen_epoch=NOW.timestamp() - 2 * DAY,
        )
        real = repo.registered_face_ids
        # The snapshot misses the row; the row exists by the time of the delete.
        monkeypatch.setattr(repo, "registered_face_ids", lambda tenant_id: set())
        _attach(repo, "e-1", "f-1")
        fake = FakeRekognition({INDEX: {"f-1": "e-1"}})
        result = sweep(fake)
        assert fake.deleted == []
        assert result["records_cleared"] == 1
        assert real(TENANT) == {"f-1"}

    def test_a_vector_with_no_owner_label_is_still_reconciled(self, repo, sweep):
        """Drift the search already filters out, but it is still a stored biometric."""
        fake = FakeRekognition({INDEX: {"f-anon": ""}})
        sweep(fake)
        result = sweep(fake, now=datetime.fromtimestamp(NOW.timestamp() + 2 * DAY, UTC))
        assert fake.deleted == [(INDEX, "f-anon")]
        assert result["orphans_deleted"] == 1

    def test_records_for_gone_vectors_and_registered_faces_are_dropped(self, repo, sweep):
        _attach(repo, "e-1", "f-registered")
        for face_id in ("f-registered", "f-vanished"):
            repo.record_orphan_face(
                TENANT, collection_id=INDEX, face_id=face_id, entity_id="e-1", reason="r"
            )
        repo.record_orphan_face(
            TENANT, collection_id=f"{INDEX}-erased", face_id="f-x", entity_id="e-1", reason="r"
        )
        fake = FakeRekognition({INDEX: {"f-registered": "e-1"}})
        result = sweep(fake)
        assert result["records_cleared"] == 3
        assert repo.list_orphan_faces(TENANT) == []
        assert fake.deleted == []

    def test_deletions_are_capped_per_run(self, repo, sweep, monkeypatch):
        from workers.erasure import sweeper

        monkeypatch.setattr(sweeper, "MAX_ORPHAN_DELETIONS_PER_RUN", 2)
        faces = {f"f-{n}": "e-1" for n in range(5)}
        for face_id in faces:
            repo.record_orphan_face(
                TENANT,
                collection_id=INDEX,
                face_id=face_id,
                entity_id="e-1",
                reason="r",
                first_seen_epoch=NOW.timestamp() - 2 * DAY,
            )
        fake = FakeRekognition({INDEX: dict(faces)})
        result = sweep(fake)
        assert result["orphans_deleted"] == 2
        assert result["orphans_deferred"] == 3
        assert len(repo.list_orphan_faces(TENANT)) == 3

    def test_an_operator_grace_override_clears_known_orphans_now(self, repo, sweep):
        repo.record_orphan_face(
            TENANT, collection_id=INDEX, face_id="f-1", entity_id="e-1", reason="r"
        )
        fake = FakeRekognition({INDEX: {"f-1": "e-1"}})
        result = sweep(fake, grace_seconds=0)
        assert result["orphans_deleted"] == 1

    def test_an_index_that_is_not_active_is_left_alone(self, repo, sweep):
        """A provisioning or erasing index belongs to another worker."""
        from infra import identity_keys as keys

        boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE).update_item(
            Key={"PK": f"TENANT#{TENANT}", "SK": keys.face_collection_sk(OTHER_INDEX)},
            UpdateExpression="SET #s = :e",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":e": "erasing"},
        )
        fake = FakeRekognition({OTHER_INDEX: {"f-1": "e-1"}})
        result = sweep(fake, grace_seconds=0)
        assert result["collections_scanned"] == 1
        assert fake.deleted == []
