"""The face-cluster registry routes (person-faces) on moto DynamoDB and a fake collection.

``resolve`` (mint, match across assets, the same-frame safeguard, too little evidence,
idempotent re-runs), ``retire`` (a re-run replaces, never adds), ``bind`` (card binds, the
card-wins split, voice needs two scopes), the labels read, and the authorization checks.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import api.handler  # noqa: F401 — triggers route registration
import pytest

from shared_utilities.exceptions import ForbiddenError
from tests._support.activity import make_test_ctx

TENANT = "tenant-1"
A1 = "a" * 24
A2 = "b" * 24


@pytest.fixture()
def routes(face_registry, monkeypatch):
    from routes import face_registry as fr_routes
    from routes import face_settings

    repo, rekognition = face_registry
    monkeypatch.setenv("FACES_ENABLED", "true")
    monkeypatch.setenv("FACES_ENROLLMENT_ENABLED", "true")
    monkeypatch.setattr(fr_routes, "activity_context", lambda _ctx: make_test_ctx())
    monkeypatch.setattr(fr_routes, "_sleep", lambda _s: None)
    monkeypatch.setattr(
        fr_routes.face_enrollment, "enroll_cluster", lambda *a, **k: {"enrolled": 0}
    )
    face_settings._identity.put_face_settings(
        TENANT,
        faces="persistent",
        retention_days=None,
        cluster_retention_days=None,
        identity_review_team_id=None,
        updated_by="u-1",
    )
    return fr_routes, repo, rekognition


def _ctx(principal: str = "service", allowed: bool = True):
    ctx = MagicMock(tenant_id=TENANT, user_id="svc", principal_type=principal)
    ctx.has_permission.side_effect = lambda _p: allowed
    return ctx


def _face(
    face_id: str,
    person: str,
    frames: list[int],
    *,
    screen_ms: int = 9000,
    crops: int = 3,
    identity=None,
):
    entry = {
        "faceId": face_id,
        "frames": frames,
        "resolve": crops > 0,
        "screenMs": screen_ms,
        "crops": [
            {"key": f"tenants/{TENANT}/faces/candidates/{person}/crop-{i}.jpg", "frameTimeMs": i}
            for i in range(crops)
        ],
    }
    if identity:
        entry["identity"] = identity
    if not crops:
        entry.pop("screenMs")
    return entry


def _resolve(fr_routes, scope: str, assignment: str, faces: list[dict], cooccurring=()):
    from models import FaceClusterResolveRequest

    req = FaceClusterResolveRequest.model_validate(
        {
            "scopeAssetId": scope,
            "sourceAssetId": scope,
            "assignmentId": assignment,
            "authorization": {"policyRef": "faces/asset-faces@v1", "runId": "run-1"},
            "faces": faces,
            "cooccurring": [list(p) for p in cooccurring],
        }
    )
    return {f.face_id: f for f in fr_routes.resolve(_ctx(), req).faces}


def _person_of(rekognition, person: str) -> None:
    for i in range(3):
        rekognition.person_of_crop[f"tenants/{TENANT}/faces/candidates/{person}/crop-{i}.jpg"] = (
            person
        )


class TestResolve:
    def test_a_new_face_mints_and_the_same_face_in_another_asset_matches(self, routes):
        fr_routes, _repo, rekognition = routes
        _person_of(rekognition, "alice")
        first = _resolve(fr_routes, "asset-1", A1, [_face("F1", "alice", [1, 2, 3])])
        assert first["F1"].status == "minted" and first["F1"].global_face_id == "fc_1"
        later = _resolve(fr_routes, "asset-2", A2, [_face("F4", "alice", [7, 8])])
        assert later["F4"].status == "matched" and later["F4"].global_face_id == "fc_1"

    def test_two_faces_of_one_frame_never_share_a_cluster(self, routes):
        fr_routes, _repo, rekognition = routes
        _person_of(rekognition, "alice")
        _resolve(fr_routes, "asset-1", A1, [_face("F1", "alice", [1, 2, 3])])
        # Both new faces look like alice to the search, and they share frame 9.
        rekognition.person_of_crop.update(
            {f"tenants/{TENANT}/faces/candidates/twin/crop-{i}.jpg": "alice" for i in range(3)}
        )
        out = _resolve(
            fr_routes,
            "asset-2",
            A2,
            [_face("F1", "alice", [9], screen_ms=9000), _face("F2", "twin", [9], screen_ms=5000)],
        )
        assert out["F1"].global_face_id == "fc_1"
        assert out["F2"].global_face_id != "fc_1"

    def test_too_little_evidence_defers(self, routes):
        fr_routes, _repo, _rek = routes
        out = _resolve(fr_routes, "asset-1", A1, [_face("F1", "bob", [1], screen_ms=1000)])
        assert out["F1"].status == "deferred" and out["F1"].reason == "too_little_evidence"

    def test_a_retried_resolve_keeps_the_face(self, routes):
        fr_routes, repo, rekognition = routes
        _person_of(rekognition, "alice")
        _resolve(fr_routes, "asset-1", A1, [_face("F1", "alice", [1, 2])])
        again = _resolve(fr_routes, "asset-1", A1, [_face("F1", "alice", [1, 2])])
        assert again["F1"].status == "kept"
        assert len(repo.contributions(TENANT, "fc_1")) == 1

    def test_a_crop_that_can_no_longer_be_read_skips_its_comparison(self, routes, monkeypatch):
        """a test deployment: a recent mint's registry crop is replaced when its contribution is
        re-indexed, and the hour's final resolve answered 500 on the CompareFaces of it."""
        from infra.rekognition import CropUnavailableError

        fr_routes, _repo, rekognition = routes
        _person_of(rekognition, "alice")
        _person_of(rekognition, "bob")
        _resolve(fr_routes, "asset-1", A1, [_face("F1", "alice", [1, 2, 3])])

        def unreadable(**_kw):
            raise CropUnavailableError("Rekognition could not read the crop")

        monkeypatch.setattr(rekognition, "compare_faces", unreadable)
        out = _resolve(fr_routes, "asset-2", A2, [_face("F2", "bob", [7, 8])])
        assert out["F2"].status == "minted"
        again = _resolve(fr_routes, "asset-1", A1, [_face("F1", "alice", [1, 2, 3])])
        assert again["F1"].status == "kept"


class TestRetire:
    def test_two_runs_of_one_asset_leave_one_contribution_per_face(self, routes):
        fr_routes, repo, rekognition = routes
        _person_of(rekognition, "alice")
        _resolve(fr_routes, "asset-1", A1, [_face("F1", "alice", [1, 2])])
        _resolve(fr_routes, "asset-2", A2, [_face("F1", "alice", [3, 4])])
        members_before = int(repo.get_cluster(TENANT, "fc_1")["member_count"])
        from infra import face_cluster_provisioner, face_registry_ops

        collection = face_cluster_provisioner.active_collection(TENANT)
        a3 = "c" * 24
        counts = face_registry_ops.retire_scope(repo, TENANT, "asset-1", a3, collection)
        assert counts["retired_contributions"] == 1
        _resolve(fr_routes, "asset-1", a3, [_face("F1", "alice", [1, 2])])
        contributions = repo.contributions(TENANT, "fc_1")
        assert sorted(c["scope_asset_id"] for c in contributions) == ["asset-1", "asset-2"]
        assert int(repo.get_cluster(TENANT, "fc_1")["member_count"]) == members_before
        again = face_registry_ops.retire_scope(repo, TENANT, "asset-1", a3, collection)
        assert again == {"retired_contributions": 0, "deleted_clusters": 0}

    def test_a_bound_cluster_survives_retire(self, routes):
        fr_routes, repo, rekognition = routes
        from infra import face_cluster_provisioner, face_registry_ops

        _person_of(rekognition, "alice")
        _resolve(fr_routes, "asset-1", A1, [_face("F1", "alice", [1, 2])])
        face_registry_ops.bind_cluster(repo, TENANT, "fc_1", "person-1", via="confirmed")
        collection = face_cluster_provisioner.active_collection(TENANT)
        counts = face_registry_ops.retire_scope(repo, TENANT, "asset-1", "d" * 24, collection)
        assert counts["deleted_clusters"] == 0
        assert repo.get_cluster(TENANT, "fc_1")["status"] == "active"

    def test_an_empty_card_bound_cluster_is_retired(self, routes):
        fr_routes, repo, rekognition = routes
        from infra import face_cluster_provisioner, face_registry_ops

        _person_of(rekognition, "alice")
        _resolve(fr_routes, "asset-1", A1, [_face("F1", "alice", [1, 2])])
        face_registry_ops.bind_cluster(repo, TENANT, "fc_1", "person-1", via="card")
        collection = face_cluster_provisioner.active_collection(TENANT)
        counts = face_registry_ops.retire_scope(repo, TENANT, "asset-1", "d" * 24, collection)
        assert counts["deleted_clusters"] == 1
        assert repo.get_cluster(TENANT, "fc_1")["status"] == "deleted"

    def test_a_card_bound_cluster_with_another_asset_stays(self, routes):
        fr_routes, repo, rekognition = routes
        from infra import face_cluster_provisioner, face_registry_ops

        _person_of(rekognition, "alice")
        _resolve(fr_routes, "asset-1", A1, [_face("F1", "alice", [1, 2])])
        _resolve(fr_routes, "asset-2", A2, [_face("F4", "alice", [7, 8])])
        face_registry_ops.bind_cluster(repo, TENANT, "fc_1", "person-1", via="card")
        collection = face_cluster_provisioner.active_collection(TENANT)
        counts = face_registry_ops.retire_scope(repo, TENANT, "asset-1", "d" * 24, collection)
        assert counts["deleted_clusters"] == 0
        assert repo.get_cluster(TENANT, "fc_1")["status"] == "active"


class TestBind:
    def _binding(self, face_id: str, person: str, via: str = "card"):
        from models import FaceClusterBinding

        return FaceClusterBinding.model_validate(
            {"faceId": face_id, "personId": person, "via": via}
        )

    def test_a_card_binds_an_unbound_cluster(self, routes, monkeypatch):
        fr_routes, repo, rekognition = routes
        monkeypatch.setattr(
            fr_routes,
            "_persons",
            lambda _t, ids: {p: {"status": "active", "resolved_id": p} for p in ids},
        )
        _person_of(rekognition, "alice")
        _resolve(fr_routes, "asset-1", A1, [_face("F1", "alice", [1, 2])])
        out = fr_routes.bind(
            _ctx(),
            "asset-1",
            A1,
            [self._binding("F1", "person-1")],
            {"policy_ref": "p", "run_id": "r"},
        )
        assert out.bound[0]["globalFaceId"] == "fc_1"
        assert repo.get_cluster(TENANT, "fc_1")["person_id"] == "person-1"

    def test_a_voice_needs_two_scopes(self, routes, monkeypatch):
        fr_routes, repo, rekognition = routes
        monkeypatch.setattr(
            fr_routes,
            "_persons",
            lambda _t, ids: {p: {"status": "active", "resolved_id": p} for p in ids},
        )
        _person_of(rekognition, "alice")
        _resolve(fr_routes, "asset-1", A1, [_face("F1", "alice", [1, 2])])
        _resolve(fr_routes, "asset-2", A2, [_face("F1", "alice", [3, 4])])
        first = fr_routes.bind(
            _ctx(), "asset-1", A1, [self._binding("F1", "person-1", "voice")], {}
        )
        assert first.skipped[0]["reason"] == "voice_needs_second_scope"
        second = fr_routes.bind(
            _ctx(), "asset-2", A2, [self._binding("F1", "person-1", "voice")], {}
        )
        assert second.bound[0]["via"] == "voice"
        assert repo.get_cluster(TENANT, "fc_1")["bound_via"] == "voice"
        assert second.proposal_ids


class TestAuthorization:
    def test_a_user_principal_is_refused(self, routes):
        fr_routes, _repo, _rek = routes
        auth = MagicMock(policy_ref="p", run_id="r")
        with pytest.raises(ForbiddenError):
            fr_routes._require_registry_caller(_ctx(principal="user"), auth)

    def test_the_capability_is_required(self, routes):
        fr_routes, _repo, _rek = routes
        auth = MagicMock(policy_ref="p", run_id="r")
        with pytest.raises(ForbiddenError):
            fr_routes._require_registry_caller(_ctx(allowed=False), auth)


class TestLabels:
    def test_labels_name_the_current_cluster(self, routes):
        fr_routes, _repo, rekognition = routes
        _person_of(rekognition, "alice")
        _resolve(fr_routes, "asset-1", A1, [_face("F1", "alice", [1, 2])])
        labels = fr_routes.labels(TENANT, "asset-1", [])
        assert labels.face_matching is True
        assert labels.faces[f"{A1}/F1"].global_face_id == "fc_1"


class TestPersonAppearances:
    """``GET /entities/{id}/faces/appearances`` (person-faces)."""

    def test_a_bound_global_face_lists_where_it_was_seen(self, routes, monkeypatch):
        fr_routes, _repo, rekognition = routes
        monkeypatch.setattr(
            fr_routes,
            "_persons",
            lambda _t, ids: {p: {"status": "active", "resolved_id": p} for p in ids},
        )
        monkeypatch.setattr(fr_routes._identity, "list_faces", lambda _t, _p: [])
        _person_of(rekognition, "alice")
        _resolve(fr_routes, "asset-1", A1, [_face("F1", "alice", [1, 2])])
        _resolve(fr_routes, "asset-2", A2, [_face("F1", "alice", [3, 4])])
        binding = TestBind()._binding("F1", "person-1")
        fr_routes.bind(_ctx(), "asset-1", A1, [binding], {"policy_ref": "p", "run_id": "r"})
        out = fr_routes.appearances_of(TENANT, "person-1")
        assert [c.global_face_id for c in out.clusters] == ["fc_1"]
        assert out.clusters[0].bound_via == "card"
        assert {a.scope_asset_id for a in out.items} == {"asset-1", "asset-2"}
        assert out.mode == "persistent" and out.next_cursor is None

    def test_pages_by_cursor(self, routes, monkeypatch):
        fr_routes, _repo, _rek = routes
        faces = [
            {"rekognition_face_id": f"f-{i}", "source_asset_id": f"asset-{i}",
             "indexed_at": f"2026-11-0{i}T00:00:00Z", "provenance": {"source": "card"}}
            for i in range(1, 4)
        ]  # fmt: skip
        monkeypatch.setattr(fr_routes._identity, "list_faces", lambda _t, _p: faces)
        first = fr_routes.appearances_of(TENANT, "person-9", size=2)
        assert [a.scope_asset_id for a in first.items] == ["asset-3", "asset-2"]
        second = fr_routes.appearances_of(
            TENANT, "person-9", offset=fr_routes._offset(first.next_cursor), size=2
        )
        assert [a.scope_asset_id for a in second.items] == ["asset-1"]
        assert first.face_sources == {"f-1": "card", "f-2": "card", "f-3": "card"}

    @pytest.mark.parametrize(
        ("row", "source"),
        [
            ({"provenance": {"source": "voice"}}, "voice"),
            ({"authorized_by": {"review_id": "rev-1"}}, "review"),
            ({"authorized_by": {"policy_ref": "faces/x@v1"}}, "unattended"),
        ],
    )
    def test_each_stored_face_says_where_it_came_from(self, routes, row, source):
        fr_routes, _repo, _rek = routes
        assert fr_routes.face_source(row) == source


class TestReviewerRoutesHonourTheFaceSwitch:
    """Design merge, split and person need effective mode persistent (409 otherwise)."""

    @pytest.mark.parametrize(
        ("mode", "code"), [("off", "FACES_OFF"), ("hour_only", "FACES_NOT_PERSISTENT")]
    )
    @pytest.mark.parametrize(
        "route", ["merge_face_cluster", "split_face_cluster", "set_face_person"]
    )
    def test_a_reviewer_route_is_refused_below_persistent(
        self, routes, monkeypatch, route, mode, code
    ):
        from routes import face_settings

        fr_routes, repo, _rek = routes
        face_settings._identity.put_face_settings(
            TENANT,
            faces=mode,
            retention_days=None,
            cluster_retention_days=None,
            identity_review_team_id=None,
            updated_by="u-1",
        )
        monkeypatch.setattr(fr_routes, "get_current_context", lambda: _ctx(principal="user"))
        before = repo.get_cluster(TENANT, "fc_1")
        with pytest.raises(face_settings.FaceModeRefusedError) as raised:
            getattr(fr_routes, route)("fc_1")
        assert raised.value.status_code == 409
        assert code in str(raised.value)
        assert repo.get_cluster(TENANT, "fc_1") == before
