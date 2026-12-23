"""Identity and key-art rows land in the right table.

Entity-lifetime rows (face profile and faces, evidence, match exclusions, rollups,
art) live in the entity's ``entities-data`` partition; tenant-lifetime rows (face
collections, face pointers and members, evidence pointers, the art register) live
in ``entities-control``. Run against moto with both tables, so a row written to the
wrong table fails here rather than reading back empty in production.
"""

from __future__ import annotations

import pytest
from moto import mock_aws

from shared_utilities import entity_keys as ek
from tests._support.activity import make_test_ctx
from tests._support.entity_tables import DATA_TABLE_NAME, create_entity_tables, partition, seed_core

T = "tenant-a"
AUTH = {"review_id": "rev-1"}
BY = {"kind": "user", "id": "u1"}


@pytest.fixture()
def tables(monkeypatch):
    from infra import display_art_repository, entity_writes, identity_repository

    with mock_aws():
        monkeypatch.setattr(entity_writes, "_client_cache", None)
        monkeypatch.setattr(identity_repository, "_resource", None)
        monkeypatch.setattr(identity_repository, "_dynamodb_client", None)
        monkeypatch.setattr(display_art_repository, "_resource", None)
        yield create_entity_tables(monkeypatch)


@pytest.fixture()
def identity(tables):
    from infra.identity_repository import IdentityRepository

    repo = IdentityRepository()
    repo.claim_collection(T, "coll-1")
    repo.activate_collection(T, "coll-1", face_model_version="7", arn="arn:x")
    return repo


def _attach(repo, entity_id: str, face_id: str):
    seed_core(DATA_TABLE_NAME, T, entity_id)
    return repo.attach_face(
        T,
        entity_id,
        face_id=face_id,
        collection_id="coll-1",
        face_model_version="7",
        source_asset_id="a1",
        source_representation_id="r1",
        frame_time_ms=10,
        bounding_box={"Left": 0},
        crop_key="k",
        attached_by=BY,
        authorized_by=AUTH,
        ctx=make_test_ctx(),
    )


def _sks(table, pk: str) -> set[str]:
    return {r["SK"] for r in partition(table, pk)}


class TestFaces:
    def test_face_rows_split_between_entity_partition_and_control(self, identity, tables):
        _attach(identity, "e1", "f1")
        assert {"FACE#PROFILE", "FACE#f1"} <= _sks(tables.data, ek.entity_pk(T, "e1"))
        control = _sks(tables.control, ek.tenant_pk(T))
        assert {"FACEPTR#coll-1#f1", "FACEMEMBER#coll-1#e1"} <= control
        assert [f["rekognition_face_id"] for f in identity.list_faces(T, "e1")] == ["f1"]

    def test_registration_and_membership_reads_use_control_rows(self, identity):
        _attach(identity, "e1", "f1")
        _attach(identity, "e2", "f2")
        assert identity.registered_face_ids(T) == {"f1", "f2"}
        members, _ = identity.page_profiles_by_collection(T, "coll-1")
        assert sorted(m["entity_id"] for m in members) == ["e1", "e2"]

    def test_deactivation_unregisters_the_vector_but_keeps_the_record(self, identity):
        _attach(identity, "e1", "f1")
        identity.deactivate_face(T, "e1", "f1", ctx=make_test_ctx())
        assert identity.registered_face_ids(T) == set()
        assert identity.list_faces(T, "e1") == []
        assert len(identity.list_faces(T, "e1", include_deactivated=True)) == 1

    def test_deactivation_hands_the_vector_to_the_sweeper(self, identity):
        _attach(identity, "e1", "f1")
        _attach(identity, "e2", "f2")
        assert identity.deactivate_face(T, "e1", "f1", ctx=make_test_ctx()) is True
        orphans = identity.list_orphan_faces(T)
        assert [(o["rekognition_face_id"], o["reason"]) for o in orphans] == [("f1", "deactivated")]
        # identify filters on live pointers, so the vector stops matching at once
        assert identity.registered_faces(T, [("coll-1", "f1"), ("coll-1", "f2")]) == {
            ("coll-1", "f2")
        }
        # a second removal is not a silent success
        assert identity.deactivate_face(T, "e1", "f1", ctx=make_test_ctx()) is False

    def test_a_trashed_identity_cannot_have_a_face_removed(self, identity, tables):
        """Face removal is a live-only write: only relationship and match-exclusion
        removal accept an entity in Trash."""
        from domain.write_errors import ENTITY_TRASHED, EntityWriteError

        _attach(identity, "e1", "f1")
        tables.data.update_item(
            Key={"PK": ek.entity_pk(T, "e1"), "SK": ek.CORE},
            UpdateExpression="SET #s = :d",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":d": "deleted"},
        )
        with pytest.raises(EntityWriteError) as info:
            identity.deactivate_face(T, "e1", "f1", ctx=make_test_ctx())
        assert info.value.code == ENTITY_TRASHED

    def test_erasure_removes_rows_pointers_and_membership(self, identity, tables):
        _attach(identity, "e1", "f1")
        identity.delete_face_rows(T, "e1")
        assert not any(sk.startswith("FACE#") for sk in _sks(tables.data, ek.entity_pk(T, "e1")))
        assert not any(
            sk.startswith(("FACEPTR#", "FACEMEMBER#"))
            for sk in _sks(tables.control, ek.tenant_pk(T))
        )

    def test_repeat_attach_converges(self, identity):
        _attach(identity, "e1", "f1")
        _attach(identity, "e1", "f1")
        assert identity.get_face_profile(T, "e1")["face_count"] == 1


class TestEvidenceAndExclusions:
    def test_binding_in_the_entity_partition_pointer_in_control(self, identity, tables):
        seed_core(DATA_TABLE_NAME, T, "e1")
        identity.attach_evidence(
            T,
            "e1",
            modality="celebrity",
            evidence_key="c9",
            pointer={"provider": "x"},
            source_asset_id="a1",
            attached_by=BY,
            authorized_by=AUTH,
            ctx=make_test_ctx(),
        )
        assert "EVIDENCE#celebrity#c9" in _sks(tables.data, ek.entity_pk(T, "e1"))
        assert identity.get_evidence_holder(T, "celebrity", "c9")["entity_id"] == "e1"
        assert identity.deactivate_evidence(T, "e1", "celebrity", "c9", ctx=make_test_ctx()) is True
        assert identity.get_evidence_holder(T, "celebrity", "c9") is None
        assert (
            identity.deactivate_evidence(T, "e1", "celebrity", "c9", ctx=make_test_ctx()) is False
        )

    def test_match_exclusion_is_written_in_both_entity_partitions(self, identity, tables):
        seed_core(DATA_TABLE_NAME, T, "e1")
        seed_core(DATA_TABLE_NAME, T, "e2")
        identity.put_match_exclusion(
            T,
            entity_a="e1",
            entity_b="e2",
            scope="tenant",
            expires_at="9999",
            decided_by=BY,
            ctx=make_test_ctx(),
        )
        assert "MATCH-EXCLUSION#e2" in _sks(tables.data, ek.entity_pk(T, "e1"))
        assert "MATCH-EXCLUSION#e1" in _sks(tables.data, ek.entity_pk(T, "e2"))
        acts = [r for r in partition(tables.data, ek.entity_pk(T, "e2")) if r.get("kind")]
        assert [(a["kind"], a["role"]) for a in acts] == [("match_exclusion.added", "mirror")]
        assert identity.delete_match_exclusions(T, "e1") == 1
        assert "MATCH-EXCLUSION#e1" not in _sks(tables.data, ek.entity_pk(T, "e2"))

    def test_removing_a_match_exclusion_deletes_both_rows_with_activity(self, identity, tables):
        seed_core(DATA_TABLE_NAME, T, "e1")
        seed_core(DATA_TABLE_NAME, T, "e2")
        identity.put_match_exclusion(
            T,
            entity_a="e1",
            entity_b="e2",
            scope="tenant",
            expires_at="9999",
            decided_by=BY,
            ctx=make_test_ctx(),
        )
        # Either order names the same exclusion.
        assert identity.remove_match_exclusion(T, "e2", "e1", ctx=make_test_ctx()) is True
        for a, b in (("e1", "e2"), ("e2", "e1")):
            assert f"MATCH-EXCLUSION#{b}" not in _sks(tables.data, ek.entity_pk(T, a))
        kinds = sorted(
            (r["kind"], r["role"])
            for pk in (ek.entity_pk(T, "e1"), ek.entity_pk(T, "e2"))
            for r in partition(tables.data, pk)
            if r.get("kind") == "match_exclusion.removed"
        )
        assert kinds == [
            ("match_exclusion.removed", "mirror"),
            ("match_exclusion.removed", "primary"),
        ]
        assert identity.remove_match_exclusion(T, "e1", "e2", ctx=make_test_ctx()) is False


class TestRollups:
    def test_ledger_and_aggregate_in_the_entity_partition_reverse_view_in_the_asset(
        self, identity, tables
    ):
        identity.replace_contribution(
            T,
            "e1",
            dimension_type="asset",
            dimension_id="a1",
            run_id="run1",
            asset_id="a1",
            segment_namespace_version=1,
            appearance_count=2,
            screen_time_ms=100,
            first_seen_at="x",
            last_seen_at="y",
        )
        identity.put_asset_rollup(
            T,
            asset_id="a1",
            entity_id="e1",
            appearance_count=2,
            screen_time_ms=100,
            first_seen_at="x",
            last_seen_at="y",
        )
        assert "LEDGER#asset#a1#run1" in _sks(tables.data, ek.entity_pk(T, "e1"))
        assert [r["entity_id"] for r in identity.list_asset_rollups(T, "a1")] == ["e1"]
        assert identity.delete_rollups(T, "e1") == 2
        assert identity.list_asset_rollups(T, "a1") == []


class TestArt:
    def test_art_row_and_register_move_together(self, tables):
        from infra.display_art_repository import DisplayArtRepository

        tables.data.put_item(Item={"PK": ek.entity_pk(T, "e1"), "SK": "CORE", "status": "active"})
        repo = DisplayArtRepository()
        repo.put(
            T,
            "e1",
            "poster",
            object_key="o",
            media_path="m",
            content_type="image/webp",
            content_hash="h",
            size_bytes=1,
            width=1,
            height=1,
            origin="human",
            created_by="u1",
            ctx=make_test_ctx(),
        )
        sks = _sks(tables.data, ek.entity_pk(T, "e1"))
        assert "ART#poster" in sks and any(sk.startswith("ACT#") for sk in sks)
        rows, more = repo.list_for_tenant(T)
        assert [r["entity_id"] for r in rows] == ["e1"] and not more
        assert repo.delete_all_for_entity(T, "e1") == ["o"]
        assert repo.list_for_tenant(T) == ([], False)
