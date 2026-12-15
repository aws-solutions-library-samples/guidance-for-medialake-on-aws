"""Platform face-index management routes.

These are the only routes in the Entity Service that act on a tenant OTHER than the
caller's, so most of what is pinned here is the boundary around that:

* the in-handler ``platform.faces:*`` re-assertion (a tenant ``*:*`` is refused);
* the path tenant reaches the repository, the caller's does not;
* an unknown / deleted tenant is a 404 (the lifecycle projection is the source);
* enrollment-off gates CREATE only — list and erasure keep working;
* ``person`` cannot be routed to a custom index; the default cannot be erased or made
  non-searchable; ``searchable=false`` clears the index's routes;
* erasure is a REQUEST: the API marks the row, clears routes, publishes an event, and
  never touches Rekognition.

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — triggers route registration
import pytest

TENANT = "tnt_target"
DEFAULT_ID = "mlake-dev-t-tnt_target-deadbeef"
CUSTOM_ID = f"{DEFAULT_ID}-newsroom"
BASE = f"/entities/platform/tenants/{TENANT}/face-indexes"

PLATFORM_ADMIN = "platform.*:*"
TENANT_ADMIN = "*:*"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("RESOURCE_PREFIX", "mlake")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("FACES_ENABLED", "true")
    monkeypatch.setenv("FACES_ENROLLMENT_ENABLED", "true")


def _event(
    method: str, path: str, *, body: dict | None = None, permissions: str = PLATFORM_ADMIN
) -> dict:
    claims = {"custom:tenant_id": "default", "sub": "admin-1", "custom:permissions": permissions}
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": {},
        "requestContext": {"authorizer": {"claims": claims}, "requestId": "test-req-id"},
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _call(event):
    from api.handler import handler

    response = handler(event, MagicMock())
    raw = json.loads(response["body"]) if response.get("body") else {}
    body = raw.get("data", raw) if isinstance(raw, dict) else raw
    return response["statusCode"], body


def _default_row(**overrides):
    row = {
        "collection_id": DEFAULT_ID,
        "index_slug": "default",
        "display_name": "default",
        "is_default": True,
        "searchable": True,
        "status": "active",
        "face_model_version": "7.0",
        "face_count": 4,
        "custom_index_count": 1,
        "created_at": "2026-01-01T00:00:00+00:00",
    }
    row.update(overrides)
    return row


def _custom_row(**overrides):
    row = {
        "collection_id": CUSTOM_ID,
        "index_slug": "newsroom",
        "display_name": "Newsroom",
        "is_default": False,
        "searchable": True,
        "status": "active",
        "face_model_version": "7.0",
        "face_count": 2,
        "created_at": "2026-02-01T00:00:00+00:00",
        "created_by": {"principal": "admin-1", "principal_type": "user"},
    }
    row.update(overrides)
    return row


@pytest.fixture
def identity():
    with patch("routes.platform_face_indexes._identity") as mock:
        mock.get_tenant_lifecycle.return_value = {"status": "active"}
        mock.list_collections.return_value = [_default_row(), _custom_row()]
        mock.list_type_routes.return_value = {"contestant": CUSTOM_ID}
        mock.page_profiles_by_collection.return_value = ([{"entity_id": "e-1"}], None)
        mock.get_collection_by_slug.side_effect = lambda _t, slug: {
            "default": _default_row(),
            "newsroom": _custom_row(),
        }.get(slug)
        yield mock


@pytest.fixture
def entities():
    with patch("routes.platform_face_indexes._entities") as mock:
        mock.list_entity_types.return_value = [
            {"entity_type_id": "person"},
            {"entity_type_id": "contestant"},
            {"entity_type_id": "mascot"},
        ]
        yield mock


class TestBoundary:
    def test_a_tenant_admin_is_refused_by_the_carve_out(self, identity):
        status, body = _call(_event("GET", BASE, permissions=TENANT_ADMIN))
        assert status == 403
        identity.list_collections.assert_not_called()

    def test_the_path_tenant_reaches_the_repository_not_the_callers(self, identity):
        status, body = _call(_event("GET", BASE))
        assert status == 200
        assert identity.list_collections.call_args.args[0] == TENANT
        assert body["tenantId"] == TENANT

    def test_an_unknown_tenant_is_404(self, identity):
        identity.get_tenant_lifecycle.return_value = None
        status, _ = _call(_event("GET", BASE))
        assert status == 404

    def test_a_deleted_tenant_is_404(self, identity):
        identity.get_tenant_lifecycle.return_value = {"status": "deleted"}
        status, _ = _call(_event("GET", BASE))
        assert status == 404


class TestList:
    def test_lists_default_first_with_routes_and_counts(self, identity):
        status, body = _call(_event("GET", BASE))
        assert status == 200
        assert [i["indexSlug"] for i in body["items"]] == ["default", "newsroom"]
        newsroom = body["items"][1]
        assert newsroom["associatedEntityTypes"] == ["contestant"]
        assert newsroom["identityCount"] == 1
        assert body["maxCustomIndexes"] == 10
        assert body["customIndexCount"] == 1
        assert body["enrollmentEnabled"] is True

    def test_list_works_with_enrollment_off(self, identity, monkeypatch):
        monkeypatch.setenv("FACES_ENROLLMENT_ENABLED", "false")
        status, body = _call(_event("GET", BASE))
        assert status == 200
        assert body["enrollmentEnabled"] is False


class TestCreate:
    def _body(self, **overrides):
        body = {
            "indexSlug": "Archive Talent",
            "displayName": "Archive",
            "associatedEntityTypes": ["mascot"],
        }
        body.update(overrides)
        return body

    def test_provisions_and_routes(self, identity, entities):
        with patch("routes.platform_face_indexes.provisioner.ensure_index") as ensure:
            ensure.return_value = _custom_row(
                collection_id=f"{DEFAULT_ID}-archivetalent", index_slug="archivetalent"
            )
            identity.list_type_routes.return_value = {"mascot": f"{DEFAULT_ID}-archivetalent"}
            status, body = _call(_event("POST", BASE, body=self._body()))

        assert status == 201
        kwargs = ensure.call_args.kwargs
        assert kwargs["index_slug"] == "archivetalent"  # sanitized
        assert ensure.call_args.args[0] == TENANT
        identity.set_type_routes.assert_called_once_with(
            TENANT, f"{DEFAULT_ID}-archivetalent", ["mascot"]
        )
        assert body["associatedEntityTypes"] == ["mascot"]

    def test_person_cannot_be_routed(self, identity, entities):
        status, body = _call(
            _event("POST", BASE, body=self._body(associatedEntityTypes=["person"]))
        )
        assert status == 422
        assert "FACE_INDEX_TYPE_NOT_ROUTABLE" in json.dumps(body)

    def test_unknown_type_is_refused(self, identity, entities):
        status, _ = _call(_event("POST", BASE, body=self._body(associatedEntityTypes=["ghost"])))
        assert status == 422

    def test_reserved_slug_is_refused(self, identity, entities):
        status, _ = _call(_event("POST", BASE, body=self._body(indexSlug="default")))
        assert status == 422

    def test_slug_conflict_is_409(self, identity, entities):
        from infra.identity_repository import FaceIndexConflictError

        with patch(
            "routes.platform_face_indexes.provisioner.ensure_index",
            side_effect=FaceIndexConflictError("newsroom"),
        ):
            status, body = _call(_event("POST", BASE, body=self._body(indexSlug="newsroom")))
        assert status == 409

    def test_cap_is_422(self, identity, entities):
        from infra.identity_repository import FaceIndexCapError

        with patch(
            "routes.platform_face_indexes.provisioner.ensure_index",
            side_effect=FaceIndexCapError(10),
        ):
            status, body = _call(_event("POST", BASE, body=self._body()))
        assert status == 422
        assert "FACE_INDEX_CAP_REACHED" in json.dumps(body)

    def test_model_version_mismatch_is_422(self, identity, entities):
        from infra.face_index_provisioner import ModelVersionMismatchError

        with patch(
            "routes.platform_face_indexes.provisioner.ensure_index",
            side_effect=ModelVersionMismatchError(index_slug="x", got="8.0", expected="7.0"),
        ):
            status, body = _call(_event("POST", BASE, body=self._body()))
        assert status == 422
        assert "FACE_INDEX_MODEL_VERSION_MISMATCH" in json.dumps(body)

    def test_enrollment_off_is_404_for_create_only(self, identity, entities, monkeypatch):
        monkeypatch.setenv("FACES_ENROLLMENT_ENABLED", "false")
        with patch("routes.platform_face_indexes.provisioner.ensure_index") as ensure:
            status, _ = _call(_event("POST", BASE, body=self._body()))
        assert status == 404
        ensure.assert_not_called()

    def test_tenant_admin_cannot_create(self, identity, entities):
        with patch("routes.platform_face_indexes.provisioner.ensure_index") as ensure:
            status, _ = _call(_event("POST", BASE, body=self._body(), permissions=TENANT_ADMIN))
        assert status == 403
        ensure.assert_not_called()


class TestPatch:
    def test_renames(self, identity, entities):
        identity.update_collection_metadata.return_value = _custom_row(display_name="News desk")
        status, body = _call(_event("PATCH", f"{BASE}/newsroom", body={"displayName": "News desk"}))
        assert status == 200
        assert body["displayName"] == "News desk"
        identity.set_type_routes.assert_not_called()

    def test_default_cannot_be_made_non_searchable(self, identity, entities):
        status, body = _call(_event("PATCH", f"{BASE}/default", body={"searchable": False}))
        assert status == 422
        assert "FACE_INDEX_DEFAULT_IMMUTABLE" in json.dumps(body)

    def test_non_searchable_clears_routes(self, identity, entities):
        identity.update_collection_metadata.return_value = _custom_row(searchable=False)
        identity.clear_type_routes_for.return_value = 1
        status, _ = _call(_event("PATCH", f"{BASE}/newsroom", body={"searchable": False}))
        assert status == 200
        identity.clear_type_routes_for.assert_called_once_with(TENANT, CUSTOM_ID)

    def test_reassigns_routes(self, identity, entities):
        status, _ = _call(
            _event(
                "PATCH",
                f"{BASE}/newsroom",
                body={"associatedEntityTypes": ["mascot", "contestant"]},
            )
        )
        assert status == 200
        identity.set_type_routes.assert_called_once_with(
            TENANT, CUSTOM_ID, ["mascot", "contestant"]
        )

    def test_person_cannot_be_routed_on_patch_either(self, identity, entities):
        status, _ = _call(
            _event("PATCH", f"{BASE}/newsroom", body={"associatedEntityTypes": ["person"]})
        )
        assert status == 422

    @pytest.mark.parametrize("narrative_type", ["character", "narrative-location"])
    def test_a_narrative_type_cannot_be_routed(self, identity, entities, narrative_type):
        """A character or a story place carries no faces at all — the face routes refuse
        the type — so a route for one would be configuration
        nothing can ever use, read by an admin as a promise that it works."""
        status, body = _call(
            _event(
                "PATCH",
                f"{BASE}/newsroom",
                body={"associatedEntityTypes": ["mascot", narrative_type]},
            )
        )
        assert status == 422
        assert "FACE_INDEX_TYPE_NOT_ROUTABLE" in json.dumps(body)
        assert narrative_type in json.dumps(body)
        identity.set_type_routes.assert_not_called()

    def test_is_default_is_not_a_field(self, identity, entities):
        status, _ = _call(_event("PATCH", f"{BASE}/newsroom", body={"isDefault": True}))
        assert status == 400

    def test_unknown_slug_is_404(self, identity, entities):
        status, _ = _call(_event("PATCH", f"{BASE}/ghost", body={"displayName": "x"}))
        assert status == 404


class TestErasure:
    def test_requests_erasure_without_touching_rekognition(self, identity):
        identity.get_face_index_erasure_record.return_value = None
        with patch("routes.platform_face_indexes.publish_event") as publish:
            status, body = _call(_event("POST", f"{BASE}/newsroom/erasure"))
        assert status == 202
        assert body["erasureJobId"] == CUSTOM_ID
        assert body["status"] == "requested"
        identity.mark_collection_erasing.assert_called_once_with(TENANT, CUSTOM_ID)
        identity.clear_type_routes_for.assert_called_once_with(TENANT, CUSTOM_ID)
        event = publish.call_args.args[0]
        assert event.detail_type == "FaceIndexErasureRequested"
        assert event.tenant_id == TENANT
        assert event.collection_id == CUSTOM_ID

    def test_the_default_cannot_be_erased(self, identity):
        with patch("routes.platform_face_indexes.publish_event") as publish:
            status, _ = _call(_event("POST", f"{BASE}/default/erasure"))
        assert status == 422
        publish.assert_not_called()
        identity.mark_collection_erasing.assert_not_called()

    def test_a_repeat_request_is_idempotent(self, identity):
        identity.get_face_index_erasure_record.return_value = {
            "status": "running",
            "step_counts": {"identities": 3},
            "started_at": "t0",
            "updated_at": "t1",
        }
        with patch("routes.platform_face_indexes.publish_event") as publish:
            status, body = _call(_event("POST", f"{BASE}/newsroom/erasure"))
        assert status == 202
        assert body["status"] == "running"
        publish.assert_not_called()
        identity.mark_collection_erasing.assert_not_called()

    def test_erasure_works_with_enrollment_off(self, identity, monkeypatch):
        monkeypatch.setenv("FACES_ENROLLMENT_ENABLED", "false")
        identity.get_face_index_erasure_record.return_value = None
        with patch("routes.platform_face_indexes.publish_event"):
            status, _ = _call(_event("POST", f"{BASE}/newsroom/erasure"))
        assert status == 202

    def test_status_after_the_row_is_gone(self, identity):
        """The job deletes the registry row last, so the slug must still resolve."""
        identity.get_collection_by_slug.side_effect = lambda _t, slug: None
        identity.get_face_index_erasure_record.return_value = {
            "status": "completed",
            "step_counts": {"identities": 3, "vectors_deleted": 12},
            "completed_at": "t9",
        }
        status, body = _call(_event("GET", f"{BASE}/newsroom/erasure"))
        assert status == 200
        assert body["status"] == "completed"
        counts = body["stepCounts"]
        assert counts.get("vectorsDeleted", counts.get("vectors_deleted")) == 12

    def test_status_404_when_never_requested(self, identity):
        identity.get_face_index_erasure_record.return_value = None
        status, _ = _call(_event("GET", f"{BASE}/newsroom/erasure"))
        assert status == 404
