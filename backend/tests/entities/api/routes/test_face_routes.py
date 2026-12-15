"""Route-level tests for the Entity Service's face surface.

Three routes, and every test here is about a rule that only exists because a pipeline
node cannot reach durable state itself:

* ``POST /entities/{id}/faces`` — the deployment's ONLY ``IndexFaces`` call site on a
  tenant collection. The tests pin the ordering (index, then transact), the fact that
  a lost transaction leaves an orphan for the sweeper rather than being deleted by a
  role that must not hold ``DeleteFaces``, the capacity cap, and the enrollment gate.
* ``GET /entities/face-collection`` — resolves the id ``face-suggest`` needs, and
  distinguishes "nothing enrolled yet" from "lookup failed". Conflating those would
  make an empty tenant look like an outage.
* ``GET /entities/match-exclusions`` — how a reviewer's keep-distinct decision
  reaches the unattended path. An unfiltered listing is refused, because the one real
  caller does not want a tenant-wide scan and a default that expensive gets used.

"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — triggers route registration
import pytest


@pytest.fixture(autouse=True)
def _faces_persistent(monkeypatch):
    """person-faces these tests run with the tenant face switch at `persistent`.

    The switch itself and every refusal it causes are covered by
    ``test_face_routes_mode_gate.py``.
    """
    monkeypatch.setattr("routes.face_settings.effective_mode_for", lambda _tenant: "persistent")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("RESOURCE_PREFIX", "mlake")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("DERIVED_BUCKET", "mlake-dev-derived")
    monkeypatch.setenv("FACES_ENABLED", "true")


@pytest.fixture()
def enrollment_on(monkeypatch):
    """Opt a test into a deployment that stores face vectors.

    Opt-in, not autouse: ``faces.enrollment_enabled`` defaults OFF, and it is "the one
    place face-vector storage is decided". A test that exercises the attach path
    has to say so, or a regression in the gate would pass silently in all of them.
    """
    monkeypatch.setenv("FACES_ENROLLMENT_ENABLED", "true")


#: The tenant collection id `tenant-1` derives to under prefix `mlake`, env `dev`.
#: Written out rather than imported so a change to the derivation shows up here as a
#: failing assertion — the id is an IAM boundary, and a silent change to it is a
#: silent change to which wildcard grants what.
COLLECTION_ID = "mlake-dev-t-tenant-1-a1a1a1a1"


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
        "cropKey": "tenants/tenant-1/faces/e-1/crop-0.jpg",
        "sourceAssetId": "asset-1",
        "sourceRepresentationId": "rep-1",
        "frameTimeMs": 41200,
        "boundingBox": {"Left": 0.1, "Top": 0.2, "Width": 0.1, "Height": 0.2},
        "authorization": {"reviewId": "rev-1"},
    }
    body.update(overrides)
    return body


def _indexed(face_id="face-abc"):
    result = MagicMock()
    result.face_id = face_id
    result.face_model_version = "7.0"
    result.bounding_box = {"Left": 0.1, "Top": 0.2, "Width": 0.1, "Height": 0.2}
    return result


def _face_row(face_id="face-abc", **overrides) -> dict:
    row = {
        "rekognition_face_id": face_id,
        "collection_id": COLLECTION_ID,
        "face_model_version": "7.0",
        "status": "active",
        "indexed_at": "2026-08-13T00:00:00+00:00",
        "source_asset_id": "asset-1",
        "source_representation_id": "rep-1",
        "frame_time_ms": 41200,
        "bounding_box": {"Left": 0.1},
        "crop_key": "tenants/tenant-1/faces/e-1/crop-0.jpg",
        "attached_by": {"principal": "user-1"},
        "authorized_by": {"review_id": "rev-1"},
    }
    row.update(overrides)
    return row


# ---------------------------------------------------------------------------
# POST /entities/{id}/faces
# ---------------------------------------------------------------------------


class TestAttachFace:
    def test_enrollment_off_is_a_404_not_a_403(self, monkeypatch):
        """With ``faces.enrollment_enabled`` off no vector is stored anywhere in the
        deployment, so the resource genuinely does not exist. A 403 reads as "ask for
        permission" and a caller treating it as retryable would keep asking."""
        monkeypatch.delenv("FACES_ENROLLMENT_ENABLED", raising=False)
        status, body = _call(_event("POST", "/entities/e-1/faces", body=_attach_body()))
        assert status == 404
        assert "enrollment_enabled" in json.dumps(body)

    @patch("routes.faces._rekognition")
    @patch("routes.faces.ensure_collection")
    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_a_character_is_refused_before_anything_is_indexed(
        self, mock_ctx, mock_entities, mock_identity, mock_ensure, mock_rek, enrollment_on
    ):
        """A face vector is biometric data about a REAL person. Enrolled on a role, a
         future ``identify`` would name the character instead of the actor — and the
         vector would sit outside every erasure walk that follows a person's profile
        ."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity(entity_type_id="character")

        status, body = _call(_event("POST", "/entities/e-1/faces", body=_attach_body()))

        assert status == 422
        assert "ENT_NOT_AN_IDENTITY" in json.dumps(body)
        mock_rek.index_face.assert_not_called()
        mock_ensure.assert_not_called()
        mock_identity.attach_face.assert_not_called()

    @patch("routes.faces._rekognition")
    @patch("routes.faces.ensure_collection")
    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_indexes_the_crop_and_records_the_row(
        self, mock_ctx, mock_entities, mock_identity, mock_ensure, mock_rek, enrollment_on
    ):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity()
        mock_identity.get_face_profile.return_value = {"face_count": 2}
        mock_ensure.return_value = {"collection_id": COLLECTION_ID, "face_model_version": "7.0"}
        mock_rek.index_face.return_value = _indexed()
        mock_identity.attach_face.return_value = _face_row()

        status, body = _call(_event("POST", "/entities/e-1/faces", body=_attach_body()))

        assert status == 201
        assert body["faceId"] == "face-abc"
        # Indexed from the DERIVED bucket, not the execution prefix: a vector whose
        # source image expired with the run cannot be audited or re-derived.
        index_kwargs = mock_rek.index_face.call_args.kwargs
        assert index_kwargs["bucket"] == "mlake-dev-derived"
        assert index_kwargs["key"] == "tenants/tenant-1/faces/e-1/crop-0.jpg"
        # The entity id rides on the Rekognition side so the sweeper can walk the
        # collection and find rows for its vectors, not only the reverse.
        assert index_kwargs["external_image_id"] == "e-1"
        # The row is keyed on the face id Rekognition returned — that key is what
        # makes a retry converge instead of double-counting.
        assert mock_identity.attach_face.call_args.kwargs["face_id"] == "face-abc"
        assert mock_identity.attach_face.call_args.kwargs["face_model_version"] == "7.0"

    @patch("routes.faces._rekognition")
    @patch("routes.faces.ensure_collection")
    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_a_review_authorization_is_recorded_without_the_policy_half(
        self, mock_ctx, mock_entities, mock_identity, mock_ensure, mock_rek, enrollment_on
    ):
        """A row carrying both keys with one empty would make "was this a human
        decision" a truthiness question rather than a presence one, and that is the
        single question the record exists to answer."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity()
        mock_identity.get_face_profile.return_value = None
        mock_ensure.return_value = {"collection_id": COLLECTION_ID}
        mock_rek.index_face.return_value = _indexed()
        mock_identity.attach_face.return_value = _face_row()

        _call(_event("POST", "/entities/e-1/faces", body=_attach_body()))

        authorized = mock_identity.attach_face.call_args.kwargs["authorized_by"]
        assert authorized["review_id"] == "rev-1"
        assert "policy_ref" not in authorized
        assert authorized["authorized_at"]

    @patch("routes.faces._rekognition")
    @patch("routes.faces.ensure_collection")
    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_an_unattended_authorization_records_the_policy_and_run(
        self, mock_ctx, mock_entities, mock_identity, mock_ensure, mock_rek, enrollment_on
    ):
        """A review outcome and a face-resolve chunk call the identical route — one
        path, two callers — so the only thing that differs is this block."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="service:pipeline-node")
        mock_entities.get.return_value = _entity()
        mock_identity.get_face_profile.return_value = None
        mock_ensure.return_value = {"collection_id": COLLECTION_ID}
        mock_rek.index_face.return_value = _indexed()
        mock_identity.attach_face.return_value = _face_row()

        _call(
            _event(
                "POST",
                "/entities/e-1/faces",
                body=_attach_body(
                    authorization={"policyRef": "faces/unattended@v1", "runId": "nr-1"}
                ),
            )
        )

        authorized = mock_identity.attach_face.call_args.kwargs["authorized_by"]
        assert authorized["policy_ref"] == "faces/unattended@v1"
        assert authorized["run_id"] == "nr-1"
        assert "review_id" not in authorized

    def test_authorization_is_required(self, enrollment_on):
        body = _attach_body()
        body.pop("authorization")
        status, _ = _call(_event("POST", "/entities/e-1/faces", body=body))
        assert status in (400, 422)

    def test_neither_form_of_authorization_is_refused(self, enrollment_on):
        status, _ = _call(
            _event("POST", "/entities/e-1/faces", body=_attach_body(authorization={}))
        )
        assert status in (400, 422)

    @patch("routes.faces._rekognition")
    @patch("routes.faces.ensure_collection")
    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_there_is_no_per_identity_face_limit(
        self, mock_ctx, mock_entities, mock_identity, mock_ensure, mock_rek, enrollment_on
    ):
        """The former 32-face cap is gone: an identity past it still indexes and
        records a face. The collection's own ceiling (20M vectors) is Rekognition's."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity()
        mock_identity.get_face_profile.return_value = {"face_count": 500}
        mock_ensure.return_value = {"collection_id": COLLECTION_ID, "face_model_version": "7.0"}
        mock_rek.index_face.return_value = _indexed()
        mock_identity.attach_face.return_value = _face_row()

        status, body = _call(_event("POST", "/entities/e-1/faces", body=_attach_body()))

        assert status == 201
        assert body["faceId"] == "face-abc"
        mock_rek.index_face.assert_called_once()

    @patch("routes.faces._rekognition")
    @patch("routes.faces.ensure_collection")
    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_a_crop_with_no_face_is_a_422(
        self, mock_ctx, mock_entities, mock_identity, mock_ensure, mock_rek, enrollment_on
    ):
        """Surfaced rather than absorbed: an identity named with no stored vector
        cannot be matched by a later run, so the next run mints a duplicate — and
        nothing in the data would record why."""
        from infra.rekognition import NoFaceInCropError

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity()
        mock_identity.get_face_profile.return_value = None
        mock_ensure.return_value = {"collection_id": COLLECTION_ID}
        mock_rek.index_face.side_effect = NoFaceInCropError("no face")

        status, _ = _call(_event("POST", "/entities/e-1/faces", body=_attach_body()))
        assert status == 422
        mock_identity.attach_face.assert_not_called()

    @patch("routes.faces._rekognition")
    @patch("routes.faces.ensure_collection")
    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_an_ambiguous_crop_is_a_422(
        self, mock_ctx, mock_entities, mock_identity, mock_ensure, mock_rek, enrollment_on
    ):
        from infra.rekognition import TooManyFacesInCropError

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity()
        mock_identity.get_face_profile.return_value = None
        mock_ensure.return_value = {"collection_id": COLLECTION_ID}
        mock_rek.index_face.side_effect = TooManyFacesInCropError("two faces")

        status, body = _call(_event("POST", "/entities/e-1/faces", body=_attach_body()))
        assert status == 422
        # Its own code: a caller holding other crops of this person should try the next
        # one, which is not true of any other 422 this route returns.
        assert "FACE_CROP_UNUSABLE" in json.dumps(body)

    @patch("routes.faces._report_orphan")
    @patch("routes.faces._rekognition")
    @patch("routes.faces.ensure_collection")
    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_a_backstop_refusal_reports_the_vector_it_could_not_prevent(
        self,
        mock_ctx,
        mock_entities,
        mock_identity,
        mock_ensure,
        mock_rek,
        mock_report,
        enrollment_on,
    ):
        """The pre-check passed but IndexFaces then showed a second face: the vector is
        stored under this identity's ExternalImageId, so it must be reported."""
        from infra.rekognition import TooManyFacesInCropError

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity()
        mock_identity.get_face_profile.return_value = None
        mock_ensure.return_value = {"collection_id": COLLECTION_ID}
        mock_rek.index_face.side_effect = TooManyFacesInCropError(
            "two faces", stray_face_id="face-stray"
        )

        status, _ = _call(_event("POST", "/entities/e-1/faces", body=_attach_body()))
        assert status == 422
        mock_report.assert_called_once_with(
            COLLECTION_ID,
            "face-stray",
            entity_id="e-1",
            tenant_id="tenant-1",
            reason="ambiguous_crop_backstop",
        )
        mock_identity.attach_face.assert_not_called()

    @patch("routes.faces._report_orphan")
    @patch("routes.faces._rekognition")
    @patch("routes.faces.ensure_collection")
    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_a_pre_check_refusal_reports_nothing_because_nothing_was_stored(
        self,
        mock_ctx,
        mock_entities,
        mock_identity,
        mock_ensure,
        mock_rek,
        mock_report,
        enrollment_on,
    ):
        from infra.rekognition import TooManyFacesInCropError

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity()
        mock_identity.get_face_profile.return_value = None
        mock_ensure.return_value = {"collection_id": COLLECTION_ID}
        mock_rek.index_face.side_effect = TooManyFacesInCropError("two faces")

        status, _ = _call(_event("POST", "/entities/e-1/faces", body=_attach_body()))
        assert status == 422
        mock_report.assert_not_called()

    @patch("routes.faces._report_orphan")
    @patch("routes.faces._rekognition")
    @patch("routes.faces.ensure_collection")
    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_a_lost_transaction_leaves_the_vector_for_the_sweeper(
        self,
        mock_ctx,
        mock_entities,
        mock_identity,
        mock_ensure,
        mock_rek,
        mock_report,
        enrollment_on,
    ):
        """The route holds no DeleteFaces — a request-path role able to remove a
        tenant's stored biometrics is a blast radius nothing here needs. The design assigns
        this reconciliation to the sweeper; the route only makes the drift visible
        immediately."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity()
        mock_identity.get_face_profile.return_value = None
        mock_ensure.return_value = {"collection_id": COLLECTION_ID}
        mock_rek.index_face.return_value = _indexed()
        mock_identity.attach_face.side_effect = RuntimeError("transaction failed")

        # The failure is not swallowed — the caller must learn the attachment did not
        # land, or a review would record a face the identity does not have.
        with pytest.raises(RuntimeError, match="transaction failed"):
            _call(_event("POST", "/entities/e-1/faces", body=_attach_body()))

        mock_report.assert_called_once()
        assert mock_report.call_args.args[1] == "face-abc"
        # Never deleted from the collection by this role.
        mock_rek.delete_faces.assert_not_called()

    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_a_merged_identity_cannot_take_a_face(
        self, mock_ctx, mock_entities, mock_identity, enrollment_on
    ):
        """The vector would point at an identity nothing browses, and the survivor —
        the one a future match should hit — would still have nothing."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity(lifecycle_state="merged", merged_into="e-2")

        status, body = _call(_event("POST", "/entities/e-1/faces", body=_attach_body()))
        assert status == 422
        assert "e-2" in json.dumps(body)

    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_an_unknown_entity_is_a_404(self, mock_ctx, mock_entities, enrollment_on):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = None
        status, _ = _call(_event("POST", "/entities/e-1/faces", body=_attach_body()))
        assert status == 404

    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_missing_derived_bucket_is_refused_rather_than_indexing_from_the_run(
        self, mock_ctx, mock_entities, mock_identity, enrollment_on, monkeypatch
    ):
        monkeypatch.delenv("DERIVED_BUCKET", raising=False)
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity()
        mock_identity.get_face_profile.return_value = None

        status, body = _call(_event("POST", "/entities/e-1/faces", body=_attach_body()))
        assert status == 422
        assert "DERIVED_BUCKET" in json.dumps(body)


# ---------------------------------------------------------------------------
# GET /entities/{id}/faces
# ---------------------------------------------------------------------------


class TestListFaces:
    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_returns_the_rows_and_the_count(self, mock_ctx, mock_entities, mock_identity):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity()
        mock_identity.list_faces.return_value = [_face_row(), _face_row("face-def")]
        mock_identity.get_face_profile.return_value = {"face_count": 2}

        status, body = _call(_event("GET", "/entities/e-1/faces"))

        assert status == 200
        assert body["faceCount"] == 2
        # No cap to report: the listing no longer carries a maxFaces field.
        assert "maxFaces" not in body
        assert [item["faceId"] for item in body["items"]] == ["face-abc", "face-def"]

    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_listing_does_not_require_enrollment(
        self, mock_ctx, mock_entities, mock_identity, monkeypatch
    ):
        """Reading what was stored before the flag was turned off is not storage. An
        operator turning enrollment off needs to still see the vectors that exist —
        that is the set erasure has to clear."""
        monkeypatch.delenv("FACES_ENROLLMENT_ENABLED", raising=False)
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity()
        mock_identity.list_faces.return_value = [_face_row()]
        mock_identity.get_face_profile.return_value = {"face_count": 1}

        status, _ = _call(_event("GET", "/entities/e-1/faces"))
        assert status == 200


# ---------------------------------------------------------------------------
# GET /entities/face-collection
# ---------------------------------------------------------------------------


class TestFaceCollection:
    @patch("routes.face_collection._identity")
    @patch("routes.face_collection.get_current_context")
    def test_no_row_reports_the_id_with_exists_false(self, mock_ctx, mock_identity):
        """Not a 404. "Nothing enrolled yet" and "the lookup failed" are different
        facts, and face-suggest has to tell them apart — searching an empty tenant is
        not an error condition."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_identity.get_collection.return_value = None

        status, body = _call(_event("GET", "/entities/face-collection"))

        assert status == 200
        assert body["exists"] is False
        assert body["collectionId"].startswith("mlake-dev-t-tenant-1-")

    @patch("routes.face_collection._identity")
    @patch("routes.face_collection.get_current_context")
    def test_an_active_collection_reports_its_pinned_model_version(self, mock_ctx, mock_identity):
        """The model version is pinned per collection and rides every match, because
        a similarity score is meaningless without the model that produced it."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_identity.get_collection.return_value = {
            "collection_id": COLLECTION_ID,
            "status": "active",
            "face_model_version": "7.0",
            "face_count": 412,
            "created_at": "2026-01-01T00:00:00+00:00",
        }

        status, body = _call(_event("GET", "/entities/face-collection"))

        assert status == 200
        assert body["exists"] is True
        assert body["faceModelVersion"] == "7.0"
        assert body["faceCount"] == 412

    @patch("routes.face_collection._identity")
    @patch("routes.face_collection.get_current_context")
    def test_a_provisioning_collection_is_not_yet_searchable(self, mock_ctx, mock_identity):
        """``exists`` tracks ACTIVE rather than row presence — otherwise a caller
        would search a collection Rekognition has not finished creating."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_identity.get_collection.return_value = {
            "collection_id": COLLECTION_ID,
            "status": "provisioning",
        }

        status, body = _call(_event("GET", "/entities/face-collection"))
        assert status == 200
        assert body["exists"] is False
        assert body["status"] == "provisioning"

    @patch("routes.face_collection._identity")
    @patch("routes.face_collection.get_current_context")
    def test_index_count_covers_every_index_the_tenant_has(self, mock_ctx, mock_identity):
        """A tenant-visible count, not the list: the entity page only calls out an
        identity's home index when there is more than one place it could be (Req 7.6),
        and the indexes themselves stay behind the platform route."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_identity.get_collection.return_value = {
            "collection_id": COLLECTION_ID,
            "status": "active",
        }
        mock_identity.list_collections.return_value = [
            {"collection_id": COLLECTION_ID, "index_slug": "default"},
            {"collection_id": COLLECTION_ID + "-cast", "index_slug": "cast"},
            {"collection_id": COLLECTION_ID + "-crew", "index_slug": "crew", "status": "erasing"},
        ]

        status, body = _call(_event("GET", "/entities/face-collection"))
        assert status == 200
        assert body["indexCount"] == 3
        mock_identity.list_collections.assert_called_once_with("tenant-1")

    @patch("routes.face_collection.get_current_context")
    def test_faces_disabled_is_refused(self, mock_ctx, monkeypatch):
        monkeypatch.setenv("FACES_ENABLED", "false")
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        status, _ = _call(_event("GET", "/entities/face-collection"))
        assert status in (400, 422)

    def test_the_route_is_not_shadowed_by_get_entity(self):
        """Both are two-segment GET routes and Powertools matches on first
        registration, so an import-order regression in handler.py would make this
        path look up an entity named "face-collection" — a 404 that reads as a
        missing tenant rather than a routing bug."""
        with (
            patch("routes.face_collection._identity") as mock_identity,
            patch("routes.face_collection.get_current_context") as mock_ctx,
        ):
            mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
            mock_identity.get_collection.return_value = None
            status, body = _call(_event("GET", "/entities/face-collection"))
        assert status == 200
        assert "collectionId" in body


# ---------------------------------------------------------------------------
# GET /entities/match-exclusions
# ---------------------------------------------------------------------------


class TestMatchExclusions:
    @patch("routes.match_exclusions._identity")
    @patch("routes.match_exclusions.get_current_context")
    def test_returns_live_constraints_for_the_given_ids(self, mock_ctx, mock_identity):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_identity.list_match_exclusions.return_value = [
            {
                "entity_id": "e-1",
                "other_entity_id": "e-2",
                "scope": "tenant",
                "expires_at": "2027-01-01T00:00:00+00:00",
                "review_id": "rev-9",
                "decided_by": {"user_id": "user-7"},
                "created_at": "2026-01-01T00:00:00+00:00",
            }
        ]

        status, body = _call(
            _event(
                "GET",
                "/entities/match-exclusions",
                query={"entityIds": "e-1,e-2"},
            )
        )

        assert status == 200
        assert body["items"][0]["otherEntityId"] == "e-2"
        assert mock_identity.list_match_exclusions.call_args.args[1] == ["e-1", "e-2"]

    @patch("routes.match_exclusions.get_current_context")
    def test_an_unfiltered_listing_is_refused(self, mock_ctx):
        """The only real caller has a handful of candidate ids. Returning everything
        by default is how a tenant-wide scan becomes the default."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        status, body = _call(_event("GET", "/entities/match-exclusions"))
        assert status in (400, 422)
        assert "entityIds" in json.dumps(body)

    @patch("routes.match_exclusions.get_current_context")
    def test_too_many_ids_is_refused(self, mock_ctx):
        from routes.match_exclusions import MAX_ENTITY_IDS

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        ids = ",".join(f"e-{index}" for index in range(MAX_ENTITY_IDS + 1))
        status, _ = _call(_event("GET", "/entities/match-exclusions", query={"entityIds": ids}))
        assert status in (400, 422)

    @patch("routes.match_exclusions._identity")
    @patch("routes.match_exclusions.get_current_context")
    def test_blank_entries_are_dropped(self, mock_ctx, mock_identity):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_identity.list_match_exclusions.return_value = []
        status, _ = _call(
            _event("GET", "/entities/match-exclusions", query={"entityIds": "e-1, ,e-2,"})
        )
        assert status == 200
        assert mock_identity.list_match_exclusions.call_args.args[1] == ["e-1", "e-2"]


# ---------------------------------------------------------------------------
# Home-index resolution
# ---------------------------------------------------------------------------

CUSTOM_ID = f"{COLLECTION_ID}-newsroom"


def _index(collection_id=COLLECTION_ID, **overrides) -> dict:
    row = {
        "collection_id": collection_id,
        "index_slug": "default"
        if collection_id == COLLECTION_ID
        else collection_id.rsplit("-", 1)[-1],
        "display_name": "Default" if collection_id == COLLECTION_ID else "Newsroom",
        "status": "active",
        "searchable": True,
        "face_model_version": "7.0",
    }
    row.update(overrides)
    return row


class TestHomeIndexResolution:
    """Four rungs, and the ORDER is the contract: sticky → explicit → type route →
    default. Each test pins one rung and the rung it must NOT fall through to."""

    def _wire(self, mock_identity, *, profile, by_slug=None, by_id=None, route=None):
        mock_identity.get_face_profile.return_value = profile
        mock_identity.get_collection_by_slug.side_effect = lambda _t, slug: (by_slug or {}).get(
            slug
        )
        mock_identity.get_collection.side_effect = lambda _t, cid: (by_id or {}).get(cid)
        mock_identity.find_collection_for_type.return_value = route
        mock_identity.attach_face.return_value = _face_row()

    @patch("routes.faces._rekognition")
    @patch("routes.faces.ensure_collection")
    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_sticky_home_wins_over_everything(
        self, mock_ctx, mock_entities, mock_identity, mock_ensure, mock_rek, enrollment_on
    ):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="svc", principal_type="service"
        )
        mock_entities.get.return_value = _entity()
        self._wire(
            mock_identity,
            profile={"face_count": 1, "collection_id": CUSTOM_ID},
            by_id={CUSTOM_ID: _index(CUSTOM_ID)},
            by_slug={"other": _index(f"{COLLECTION_ID}-other")},
            route=COLLECTION_ID,
        )
        mock_rek.index_face.return_value = _indexed()

        status, _ = _call(
            _event("POST", "/entities/e-1/faces", body=_attach_body(faceIndex="other"))
        )

        assert status == 201
        assert mock_rek.index_face.call_args.args[0] == CUSTOM_ID
        mock_ensure.assert_not_called()

    @patch("routes.faces._rekognition")
    @patch("routes.faces.ensure_collection")
    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_a_recorded_home_that_is_not_active_refuses_rather_than_relocating(
        self, mock_ctx, mock_entities, mock_identity, mock_ensure, mock_rek, enrollment_on
    ):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user"
        )
        mock_entities.get.return_value = _entity()
        self._wire(
            mock_identity,
            profile={"face_count": 1, "collection_id": CUSTOM_ID},
            by_id={CUSTOM_ID: _index(CUSTOM_ID, status="erasing")},
        )

        status, body = _call(_event("POST", "/entities/e-1/faces", body=_attach_body()))

        assert status == 422
        assert "FACE_INDEX_HOME_UNAVAILABLE" in json.dumps(body)
        mock_rek.index_face.assert_not_called()
        mock_ensure.assert_not_called()

    @patch("routes.faces._rekognition")
    @patch("routes.faces.ensure_collection")
    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_explicit_target_from_a_service_principal_is_honoured(
        self, mock_ctx, mock_entities, mock_identity, mock_ensure, mock_rek, enrollment_on
    ):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="svc", principal_type="service"
        )
        mock_entities.get.return_value = _entity()
        self._wire(
            mock_identity,
            profile=None,
            by_slug={"newsroom": _index(CUSTOM_ID)},
            route=COLLECTION_ID,  # the type route would say default; explicit wins
        )
        mock_rek.index_face.return_value = _indexed()

        status, _ = _call(
            _event("POST", "/entities/e-1/faces", body=_attach_body(faceIndex="newsroom"))
        )

        assert status == 201
        assert mock_rek.index_face.call_args.args[0] == CUSTOM_ID
        assert mock_identity.attach_face.call_args.kwargs["collection_id"] == CUSTOM_ID
        mock_ensure.assert_not_called()

    @patch("routes.faces._rekognition")
    @patch("routes.faces.ensure_collection")
    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_explicit_target_from_a_user_is_403(
        self, mock_ctx, mock_entities, mock_identity, mock_ensure, mock_rek, enrollment_on
    ):
        """The enrollment destination is a platform routing decision, not a per-request one."""
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user"
        )
        mock_entities.get.return_value = _entity()
        self._wire(mock_identity, profile=None, by_slug={"newsroom": _index(CUSTOM_ID)})

        status, _ = _call(
            _event("POST", "/entities/e-1/faces", body=_attach_body(faceIndex="newsroom"))
        )

        assert status == 403
        mock_rek.index_face.assert_not_called()

    @pytest.mark.parametrize(
        "target",
        [None, _index(CUSTOM_ID, status="provisioning"), _index(CUSTOM_ID, searchable=False)],
        ids=["missing", "not-active", "not-searchable"],
    )
    @patch("routes.faces._rekognition")
    @patch("routes.faces.ensure_collection")
    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_an_unusable_explicit_target_fails_and_never_falls_back(
        self, mock_ctx, mock_entities, mock_identity, mock_ensure, mock_rek, enrollment_on, target
    ):
        """A pipeline configured for ``newsroom`` must not silently enroll into the
        default because ``newsroom`` was mistyped or is mid-erasure."""
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="svc", principal_type="service"
        )
        mock_entities.get.return_value = _entity()
        self._wire(mock_identity, profile=None, by_slug={"newsroom": target} if target else {})

        status, body = _call(
            _event("POST", "/entities/e-1/faces", body=_attach_body(faceIndex="newsroom"))
        )

        assert status == 422
        assert "FACE_INDEX_TARGET_UNUSABLE" in json.dumps(body)
        mock_rek.index_face.assert_not_called()
        mock_ensure.assert_not_called()

    @patch("routes.faces._rekognition")
    @patch("routes.faces.ensure_collection")
    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_type_route_is_used_when_no_home_and_no_explicit_target(
        self, mock_ctx, mock_entities, mock_identity, mock_ensure, mock_rek, enrollment_on
    ):
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user"
        )
        mock_entities.get.return_value = _entity(entity_type_id="mascot")
        self._wire(
            mock_identity,
            profile=None,
            by_id={CUSTOM_ID: _index(CUSTOM_ID)},
            route=CUSTOM_ID,
        )
        mock_rek.index_face.return_value = _indexed()

        status, _ = _call(_event("POST", "/entities/e-1/faces", body=_attach_body()))

        assert status == 201
        mock_identity.find_collection_for_type.assert_called_once_with("tenant-1", "mascot")
        assert mock_rek.index_face.call_args.args[0] == CUSTOM_ID
        mock_ensure.assert_not_called()

    @patch("routes.faces._rekognition")
    @patch("routes.faces.ensure_collection")
    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_an_unusable_type_route_degrades_to_the_default_with_a_warning(
        self, mock_ctx, mock_entities, mock_identity, mock_ensure, mock_rek, enrollment_on
    ):
        """Implicit routing is the administrator's standing preference, not this
        caller's instruction — it MAY degrade where an explicit target may not."""
        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user"
        )
        mock_entities.get.return_value = _entity(entity_type_id="mascot")
        self._wire(
            mock_identity,
            profile=None,
            by_id={CUSTOM_ID: _index(CUSTOM_ID, status="erasing")},
            route=CUSTOM_ID,
        )
        mock_ensure.return_value = _index()
        mock_rek.index_face.return_value = _indexed()

        status, _ = _call(_event("POST", "/entities/e-1/faces", body=_attach_body()))

        assert status == 201
        mock_ensure.assert_called_once_with("tenant-1")
        assert mock_rek.index_face.call_args.args[0] == COLLECTION_ID

    @patch("routes.faces._rekognition")
    @patch("routes.faces.ensure_collection")
    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_a_home_mismatch_from_the_transaction_is_reported_as_an_orphan(
        self, mock_ctx, mock_entities, mock_identity, mock_ensure, mock_rek, enrollment_on
    ):
        """Belt and braces: even if the route's read raced a concurrent first attach,
        the transaction's condition refuses the move — and the vector it already
        indexed is logged for the sweeper, not deleted by a role without DeleteFaces."""
        from infra.identity_repository import HomeIndexMismatchError

        mock_ctx.return_value = MagicMock(
            tenant_id="tenant-1", user_id="user-1", principal_type="user"
        )
        mock_entities.get.return_value = _entity()
        self._wire(mock_identity, profile=None, route=None)
        mock_ensure.return_value = _index()
        mock_rek.index_face.return_value = _indexed()
        mock_identity.attach_face.side_effect = HomeIndexMismatchError("moved")

        status, _ = _call(_event("POST", "/entities/e-1/faces", body=_attach_body()))

        assert status == 422
        mock_rek.delete_faces.assert_not_called()


class TestListFacesHomeIndex:
    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_names_the_home_index(self, mock_ctx, mock_entities, mock_identity):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity()
        mock_identity.list_faces.return_value = [_face_row()]
        mock_identity.get_face_profile.return_value = {"face_count": 1, "collection_id": CUSTOM_ID}
        mock_identity.get_collection.return_value = _index(CUSTOM_ID)

        status, body = _call(_event("GET", "/entities/e-1/faces"))

        assert status == 200
        assert body["homeIndexSlug"] == "newsroom"
        assert body["homeIndexDisplayName"] == "Newsroom"

    @patch("routes.faces._identity")
    @patch("routes.faces._entities")
    @patch("routes.faces.get_current_context")
    def test_no_home_yet_is_empty_not_an_error(self, mock_ctx, mock_entities, mock_identity):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_entities.get.return_value = _entity()
        mock_identity.list_faces.return_value = []
        mock_identity.get_face_profile.return_value = None

        status, body = _call(_event("GET", "/entities/e-1/faces"))

        assert status == 200
        assert body["homeIndexSlug"] == ""
        mock_identity.get_collection.assert_not_called()


class TestAnOrphanIsRecordedNotOnlyLogged:
    """A vector with no row is invisible to erasure, which walks rows. The record is what
    lets erasure — and the sweeper — find it without walking the collection."""

    @patch("routes.faces._identity")
    def test_the_vector_is_recorded(self, mock_identity):
        from routes.faces import _report_orphan

        _report_orphan(
            COLLECTION_ID,
            "face-abc",
            entity_id="e-1",
            tenant_id="tenant-1",
            reason="row_write_failed",
        )
        mock_identity.record_orphan_face.assert_called_once_with(
            "tenant-1",
            collection_id=COLLECTION_ID,
            face_id="face-abc",
            entity_id="e-1",
            reason="row_write_failed",
        )

    @patch("routes.faces._identity")
    def test_a_bookkeeping_failure_never_replaces_the_requests_own_error(self, mock_identity):
        """The request is already failing for its own reason; the sweeper's scan is the
        backstop for a record that could not be written."""
        from routes.faces import _report_orphan

        mock_identity.record_orphan_face.side_effect = RuntimeError("table unavailable")
        _report_orphan(
            COLLECTION_ID,
            "face-abc",
            entity_id="e-1",
            tenant_id="tenant-1",
            reason="row_write_failed",
        )


class TestRemoveFace:
    """DELETE deactivates: 204, or 404 when nothing active."""

    def test_removes_and_returns_204(self):
        with (
            patch("routes.faces.get_current_context") as ctx,
            patch("routes.faces._identity.deactivate_face", return_value=True) as remove,
        ):
            ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
            from api.handler import handler

            response = handler(_event("DELETE", "/entities/e-1/faces/f-1"), MagicMock())
        assert response["statusCode"] == 204
        assert remove.call_args.args == ("tenant-1", "e-1", "f-1")

    def test_nothing_active_is_404(self):
        with (
            patch("routes.faces.get_current_context") as ctx,
            patch("routes.faces._identity.deactivate_face", return_value=False),
        ):
            ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
            status, _ = _call(_event("DELETE", "/entities/e-1/faces/f-1"))
        assert status == 404
