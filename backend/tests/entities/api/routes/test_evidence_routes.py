"""Route-level tests for the evidence surface.

Every refusal must be BY NAME — the difference between a gate and a silent drop:

* ``face`` on the generic route points at the faces route (one write path per
  modality);
* ``voice`` before enrollment exists is ``EVIDENCE_VOICE_GATED``, never
  accepted-and-dropped, and NOT a 404 — celebrity works in the same deployment;
* ``voice`` while the tenant switch is not ``persistent`` is
  ``EVIDENCE_VOICE_TENANT_OFF``;
* a held pointer is a 409 naming the holder;
* the reverse lookup 404s on no holder and refuses a malformed pointer.

"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — triggers route registration
import pytest
from infra.identity_repository import EvidenceConflictError


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("RESOURCE_PREFIX", "mlake")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")
    monkeypatch.delenv("VOICES_ENROLLMENT_ENABLED", raising=False)


def _event(method: str, path: str, *, body: dict | None = None, query: dict | None = None) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": query or {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-1"}},
            "requestId": "test-req-id",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _call(event):
    from api.handler import handler

    response = handler(event, MagicMock())
    raw = json.loads(response["body"]) if response.get("body") else {}
    body = raw.get("data", raw) if isinstance(raw, dict) else raw
    return response["statusCode"], body


def _entity(entity_id="e-1", **overrides) -> dict:
    item = {
        "PK": f"TENANT#tenant-1#ENTITY#{entity_id}",
        "SK": "CORE",
        "tenant_id": "tenant-1",
        "entity_id": entity_id,
        "entity_type_id": "person",
        "name": "Jane Doe",
        "status": "active",
        "identity_kind": "human_person",
        "lifecycle_state": "active",
        "verification_state": "machine_named",
    }
    item.update(overrides)
    return item


def _attach_body(**overrides) -> dict:
    body = {
        "modality": "celebrity",
        "pointer": {"provider": "aws-rekognition", "celebrity_id": "1abc"},
        "sourceAssetId": "asset-1",
        "authorization": {"reviewId": "rev-1"},
    }
    body.update(overrides)
    return body


def _evidence_row(**overrides) -> dict:
    row = {
        "modality": "celebrity",
        "evidence_key": "aws-rekognition/1abc",
        "pointer": {"provider": "aws-rekognition", "celebrity_id": "1abc"},
        "status": "active",
        "attached_at": "2026-09-07T00:00:00+00:00",
        "source_asset_id": "asset-1",
        "attached_by": {"principal": "user-1"},
        "authorized_by": {"review_id": "rev-1"},
    }
    row.update(overrides)
    return row


# ---------------------------------------------------------------------------
# POST /entities/{id}/evidence
# ---------------------------------------------------------------------------


class TestAttachEvidence:
    @patch("routes.evidence._identity")
    @patch("routes.evidence._entities")
    @patch("routes.evidence.get_current_context")
    def test_attaches_celebrity_evidence(self, mock_ctx, mock_entities, mock_identity):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity()
        mock_identity.attach_evidence.return_value = _evidence_row()

        status, body = _call(_event("POST", "/entities/e-1/evidence", body=_attach_body()))

        assert status == 201
        assert body["evidenceKey"] == "aws-rekognition/1abc"
        kwargs = mock_identity.attach_evidence.call_args.kwargs
        # The canonical key is computed by the ROUTE from the validated pointer —
        # a caller cannot supply its own and disagree with the pointer.
        assert kwargs["evidence_key"] == "aws-rekognition/1abc"
        assert kwargs["authorized_by"] == {"review_id": "rev-1"}

    @patch("routes.evidence._identity")
    @patch("routes.evidence._entities")
    @patch("routes.evidence.get_current_context")
    def test_face_is_refused_pointing_at_the_faces_route(
        self, mock_ctx, mock_entities, mock_identity
    ):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        status, body = _call(
            _event(
                "POST",
                "/entities/e-1/evidence",
                body=_attach_body(
                    modality="face",
                    pointer={"collection_id": "c-1", "face_id": "f-1"},
                ),
            )
        )
        assert status == 400
        assert "/entities/{id}/faces" in json.dumps(body)
        mock_identity.attach_evidence.assert_not_called()

    @patch("routes.evidence._identity")
    @patch("routes.evidence._entities")
    @patch("routes.evidence.get_current_context")
    def test_voice_is_gated_by_name_until_the_diarization_branch_lands(
        self, mock_ctx, mock_entities, mock_identity
    ):
        """Refused, never accepted-and-dropped — and a 400, not a 404, because the
        route exists and celebrity works in the same deployment."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        status, body = _call(
            _event(
                "POST",
                "/entities/e-1/evidence",
                body=_attach_body(
                    modality="voice",
                    pointer={"vector_index_id": "idx-1", "vector_key": "vec-1"},
                ),
            )
        )
        assert status == 400
        assert "EVIDENCE_VOICE_GATED" in json.dumps(body)
        mock_identity.attach_evidence.assert_not_called()

    @patch("routes.evidence._identity")
    @patch("routes.evidence._entities")
    @patch("routes.evidence.get_current_context")
    def test_voice_attaches_once_enrollment_is_enabled(
        self, mock_ctx, mock_entities, mock_identity, monkeypatch
    ):
        """The flag flip is ALL the diarization branch needs — same route, same
        provenance contract."""
        monkeypatch.setenv("VOICES_ENROLLMENT_ENABLED", "true")
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity()
        mock_identity.get_voice_settings.return_value = {"voiceprints": "persistent"}
        mock_identity.attach_evidence.return_value = _evidence_row(
            modality="voice", evidence_key="idx-1/vec-1"
        )
        status, _body = _call(
            _event(
                "POST",
                "/entities/e-1/evidence",
                body=_attach_body(
                    modality="voice",
                    pointer={"vector_index_id": "idx-1", "vector_key": "vec-1"},
                ),
            )
        )
        assert status == 201

    @pytest.mark.parametrize("stored", [None, "off", "hour_only"])
    @patch("routes.evidence._identity")
    @patch("routes.evidence._entities")
    @patch("routes.evidence.get_current_context")
    def test_voice_is_refused_unless_the_tenant_keeps_voiceprints(
        self, mock_ctx, mock_entities, mock_identity, stored, monkeypatch
    ):
        """``off`` and ``hour_only`` keep nothing: a late attach after the
        purge would survive it, so the route refuses by name and stores nothing."""
        monkeypatch.setenv("VOICES_ENROLLMENT_ENABLED", "true")
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity()
        mock_identity.get_voice_settings.return_value = {"voiceprints": stored} if stored else None
        status, body = _call(
            _event(
                "POST",
                "/entities/e-1/evidence",
                body=_attach_body(
                    modality="voice",
                    pointer={"vector_index_id": "idx-1", "vector_key": "vec-1"},
                ),
            )
        )
        assert status == 400
        assert "EVIDENCE_VOICE_TENANT_OFF" in json.dumps(body)
        mock_identity.get_voice_settings.assert_called_once_with("tenant-1")
        mock_identity.attach_evidence.assert_not_called()

    @patch("routes.evidence._identity")
    @patch("routes.evidence._entities")
    @patch("routes.evidence.get_current_context")
    def test_a_malformed_pointer_is_a_400_naming_the_field(
        self, mock_ctx, mock_entities, mock_identity
    ):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        status, body = _call(
            _event(
                "POST",
                "/entities/e-1/evidence",
                body=_attach_body(pointer={"provider": "aws-rekognition"}),
            )
        )
        assert status == 400
        assert "celebrity_id" in json.dumps(body)
        mock_identity.attach_evidence.assert_not_called()

    @patch("routes.evidence._identity")
    @patch("routes.evidence._entities")
    @patch("routes.evidence.get_current_context")
    def test_a_merged_entity_is_refused(self, mock_ctx, mock_entities, mock_identity):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity(lifecycle_state="merged", merged_into="e-2")
        status, body = _call(_event("POST", "/entities/e-1/evidence", body=_attach_body()))
        assert status == 422
        assert "merged" in json.dumps(body)

    @patch("routes.evidence._identity")
    @patch("routes.evidence._entities")
    @patch("routes.evidence.get_current_context")
    def test_a_held_pointer_is_a_409_naming_the_holder(
        self, mock_ctx, mock_entities, mock_identity
    ):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity()
        mock_identity.attach_evidence.side_effect = EvidenceConflictError(
            "celebrity", "aws-rekognition/1abc", "e-9"
        )
        status, body = _call(_event("POST", "/entities/e-1/evidence", body=_attach_body()))
        assert status == 409
        assert "e-9" in json.dumps(body)

    @patch("routes.evidence._identity")
    @patch("routes.evidence._entities")
    @patch("routes.evidence.get_current_context")
    def test_an_unknown_entity_is_a_404(self, mock_ctx, mock_entities, mock_identity):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = None
        status, _body = _call(_event("POST", "/entities/e-x/evidence", body=_attach_body()))
        assert status == 404

    @pytest.mark.parametrize("entity_type_id", ["character", "narrative-location"])
    @patch("routes.evidence._identity")
    @patch("routes.evidence._entities")
    @patch("routes.evidence.get_current_context")
    def test_a_narrative_entity_is_refused(
        self, mock_ctx, mock_entities, mock_identity, entity_type_id
    ):
        """Evidence identifies a REAL identity; a character's face is the face of the
        person who plays it. Refused by type, so a
        celebrity match can never end up bound to a role."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity(entity_type_id=entity_type_id)

        status, body = _call(_event("POST", "/entities/e-1/evidence", body=_attach_body()))

        assert status == 422
        assert "ENT_NOT_AN_IDENTITY" in json.dumps(body)
        mock_identity.attach_evidence.assert_not_called()


# ---------------------------------------------------------------------------
# GET /entities/{id}/evidence
# ---------------------------------------------------------------------------


class TestListEvidence:
    @patch("routes.evidence._identity")
    @patch("routes.evidence._entities")
    @patch("routes.evidence.get_current_context")
    def test_returns_bindings_plus_the_face_summary(self, mock_ctx, mock_entities, mock_identity):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity()
        mock_identity.list_evidence.return_value = [_evidence_row()]
        mock_identity.get_face_profile.return_value = {
            "face_count": 3,
            "collection_id": "mlake-dev-t-tenant-1-a1a1a1a1",
        }
        status, body = _call(_event("GET", "/entities/e-1/evidence"))
        assert status == 200
        assert body["faceCount"] == 3
        assert body["faceCollectionId"] == "mlake-dev-t-tenant-1-a1a1a1a1"
        assert [i["modality"] for i in body["items"]] == ["celebrity"]

    @patch("routes.evidence._identity")
    @patch("routes.evidence._entities")
    @patch("routes.evidence.get_current_context")
    def test_no_profile_reads_as_zero_faces_not_an_error(
        self, mock_ctx, mock_entities, mock_identity
    ):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity()
        mock_identity.list_evidence.return_value = []
        mock_identity.get_face_profile.return_value = None
        status, body = _call(_event("GET", "/entities/e-1/evidence"))
        assert status == 200
        assert body["faceCount"] == 0
        assert body["items"] == []


# ---------------------------------------------------------------------------
# GET /entities/by-evidence
# ---------------------------------------------------------------------------


class TestByEvidence:
    @patch("routes.by_evidence._identity")
    @patch("routes.by_evidence.get_current_context")
    def test_resolves_a_pointer_to_its_holder(self, mock_ctx, mock_identity):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_identity.get_evidence_holder.return_value = {"entity_id": "e-1"}
        status, body = _call(
            _event(
                "GET",
                "/entities/by-evidence",
                query={
                    "modality": "celebrity",
                    "provider": "aws-rekognition",
                    "celebrity_id": "1abc",
                },
            )
        )
        assert status == 200
        assert body["entityId"] == "e-1"
        mock_identity.get_evidence_holder.assert_called_once_with(
            "tenant-1", "celebrity", "aws-rekognition/1abc"
        )

    @patch("routes.by_evidence._identity")
    @patch("routes.by_evidence.get_current_context")
    def test_no_holder_is_a_404(self, mock_ctx, mock_identity):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_identity.get_evidence_holder.return_value = None
        status, _body = _call(
            _event(
                "GET",
                "/entities/by-evidence",
                query={
                    "modality": "celebrity",
                    "provider": "aws-rekognition",
                    "celebrity_id": "nobody",
                },
            )
        )
        assert status == 404

    @patch("routes.by_evidence._identity")
    @patch("routes.by_evidence.get_current_context")
    def test_a_missing_modality_is_a_400(self, mock_ctx, mock_identity):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        status, body = _call(_event("GET", "/entities/by-evidence", query={"provider": "p"}))
        assert status == 400
        assert "modality" in json.dumps(body)

    @patch("routes.by_evidence._identity")
    @patch("routes.by_evidence.get_current_context")
    def test_an_extra_pointer_field_is_refused_not_ignored(self, mock_ctx, mock_identity):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        status, body = _call(
            _event(
                "GET",
                "/entities/by-evidence",
                query={
                    "modality": "celebrity",
                    "provider": "p",
                    "celebrity_id": "c",
                    "tenant_id": "tenant-2",
                },
            )
        )
        assert status == 400
        assert "unknown pointer field" in json.dumps(body)

    @patch("routes.by_evidence._identity")
    @patch("routes.by_evidence.get_current_context")
    def test_the_literal_route_is_not_swallowed_by_get_entity(self, mock_ctx, mock_identity):
        """The Powertools first-registered-wins trap: if get_entity won, this would
        404 with an entity-not-found message instead of reaching this handler."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_identity.get_evidence_holder.return_value = {"entity_id": "e-1"}
        status, body = _call(
            _event(
                "GET",
                "/entities/by-evidence",
                query={
                    "modality": "voice",
                    "vector_index_id": "idx-1",
                    "vector_key": "vec-1",
                },
            )
        )
        assert status == 200
        assert body["entityId"] == "e-1"


class TestRemoveEvidence:
    """DELETE deactivates: 204, or 404 when nothing active."""

    def test_removes_and_returns_204(self):
        with (
            patch("routes.evidence.get_current_context") as ctx,
            patch("routes.evidence._identity.deactivate_evidence", return_value=True) as remove,
        ):
            ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
            from api.handler import handler

            response = handler(
                _event("DELETE", "/entities/e-1/evidence/celebrity/c-9"), MagicMock()
            )
        assert response["statusCode"] == 204
        assert remove.call_args.args == ("tenant-1", "e-1", "celebrity", "c-9")

    def test_nothing_active_is_404(self):
        with (
            patch("routes.evidence.get_current_context") as ctx,
            patch("routes.evidence._identity.deactivate_evidence", return_value=False),
        ):
            ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
            status, _ = _call(_event("DELETE", "/entities/e-1/evidence/celebrity/c-9"))
        assert status == 404
