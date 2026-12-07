"""The face-cluster registry lifecycle (person-faces) on moto and a fake collection."""

from __future__ import annotations

TENANT = "tenant-1"
A1 = "a" * 24


def _seed(repo, rekognition):
    from infra import face_cluster_provisioner
    from infra import face_registry_ops as ops

    collection = face_cluster_provisioner.ensure_collection(TENANT)
    row = ops.cluster_item(TENANT, cluster_id="fc_1", number=1, evidence_names=[])
    repo.resolve_rows(
        cluster=row,
        ref=repo.ref_item(
            TENANT,
            scope="asset-1",
            assignment_id=A1,
            face="F1",
            cluster_id="fc_1",
            frames=[1],
            source_asset_id="asset-1",
        ),
        contribution=repo.contribution_item(
            TENANT,
            cluster_id="fc_1",
            scope="asset-1",
            assignment_id=A1,
            face="F1",
            face_ids=[],
            crop_keys=[],
            screen_ms=5000,
            frames=[1],
            source_asset_id="asset-1",
            seen_at="2026-01-01",
        ),
        member=repo.member_item(
            TENANT,
            cluster_id="fc_1",
            scope="asset-1",
            assignment_id=A1,
            face="F1",
            source_asset_id="asset-1",
            seen_at="2026-01-01",
        ),
        pointers=repo.pointer_items(
            TENANT, scope="asset-1", assignment_id=A1, face="F1", source="asset-1"
        ),
    )
    face_ids, crop_keys = ops.index_crops(
        repo,
        TENANT,
        collection,
        cluster_id="fc_1",
        scope="asset-1",
        assignment_id=A1,
        face="F1",
        crops=[{"key": f"tenants/{TENANT}/faces/candidates/x/crop-{i}.jpg"} for i in range(3)],
    )
    repo.put_row(
        repo.contribution_item(
            TENANT,
            cluster_id="fc_1",
            scope="asset-1",
            assignment_id=A1,
            face="F1",
            face_ids=face_ids,
            crop_keys=crop_keys,
            screen_ms=5000,
            frames=[1],
            source_asset_id="asset-1",
            seen_at="2026-01-01",
        )
    )
    return collection, face_ids


def test_an_asset_purge_deletes_its_faces_vectors_and_the_emptied_cluster(face_registry):
    from infra import face_lifecycle

    repo, rekognition = face_registry
    _collection, face_ids = _seed(repo, rekognition)
    counts = face_lifecycle.purge_asset(TENANT, "asset-1")
    assert counts["face_clusters_deleted"] == 1
    assert set(face_ids) <= set(rekognition.deleted)
    assert repo.get_cluster(TENANT, "fc_1")["status"] == "deleted"
    assert repo.refs(TENANT, "asset-1") == []


def test_a_persons_clusters_are_deleted_keeping_markers(face_registry):
    from infra import face_lifecycle
    from infra import face_registry_ops as ops

    repo, rekognition = face_registry
    _seed(repo, rekognition)
    ops.bind_cluster(repo, TENANT, "fc_1", "person-1", via="confirmed")
    assert face_lifecycle.delete_person_clusters(TENANT, "person-1") == 1
    refs = repo.refs(TENANT, "asset-1")
    assert [r["status"] for r in refs] == ["deleted"]


def test_the_purge_deletes_every_registry_row(face_registry):
    from infra import face_lifecycle
    from infra import identity_keys as keys

    repo, rekognition = face_registry
    _seed(repo, rekognition)
    face_lifecycle.purge_tenant(TENANT)
    for prefix in keys.FACE_REGISTRY_PREFIXES:
        assert list(repo._query(TENANT, prefix)) == []


def test_pass_7_expires_human_decisions_whose_assignment_is_gone(face_registry):
    """Design older than 30 days and no FACEHOURREF#/VOICEHOUR# row left → deleted."""
    from datetime import UTC, datetime, timedelta

    from infra import face_lifecycle
    from infra import identity_keys as keys
    from infra.face_registry_repository import _pk

    repo, rekognition = face_registry
    _seed(repo, rekognition)  # FACEHOURREF#asset-1#A1#F1
    now = datetime(2026, 6, 1, tzinfo=UTC)
    old = (now - timedelta(days=31)).isoformat()
    young = (now - timedelta(days=5)).isoformat()
    gone, speaker = "c" * 24, "d" * 24

    def decision(scope: str, assignment: str, subject: str, at: str) -> str:
        sk = keys.human_decision_sk(scope, assignment, subject)
        repo.put_row(
            {
                "PK": _pk(TENANT),
                "SK": sk,
                "item_type": "human_decision",
                "scope": scope,
                "assignment_id": assignment,
                "subject": subject,
                "person_id": "p-1",
                "decided_at": at,
            }
        )
        return sk

    kept_live = decision("asset-1", A1, "F1", old)
    expired = decision("asset-1", gone, "F2", old)
    kept_young = decision("asset-1", gone, "F3", young)
    kept_vod_speaker = decision("asset-1", speaker, "S1", old)
    expired_no_rows = decision("asset-9", speaker, "S1", old)

    counts = face_lifecycle.sweep_human_decisions(TENANT, now=now)

    left = {r["SK"] for r in repo._query(TENANT, keys.HUMANDECISION)}
    assert counts == {"human_decisions_expired": 2}
    assert left == {kept_live, kept_young, kept_vod_speaker}
    assert expired not in left and expired_no_rows not in left
