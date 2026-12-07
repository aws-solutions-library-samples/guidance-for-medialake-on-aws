"""``GET``/``PUT /entities/settings/faces`` — the tenant face switch (person-faces).

``persistent`` is refused by name without enrollment, anything above ``off`` without
``faces.enabled``; ``effective`` narrows by the flags; leaving ``persistent`` publishes
``FacePurgeRequested`` BEFORE the switch is stored, and a failed publish stores nothing.
"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — triggers route registration
import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("RESOURCE_PREFIX", "mlake")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("FACES_ENABLED", "true")
    monkeypatch.setenv("FACES_ENROLLMENT_ENABLED", "true")


def _event(method: str, path: str, *, body: dict | None = None) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": {},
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


def _ctx():
    return MagicMock(
        tenant_id="tenant-1", user_id="user-1", principal_type="user", is_service=False
    )


def _put(body: dict):
    return _call(_event("PUT", "/entities/settings/faces", body=body))


@patch("routes.face_settings._identity")
@patch("routes.face_settings.get_current_context")
class TestTheFaceSwitch:
    def test_unset_reads_as_persistent(self, mock_ctx, mock_identity):
        mock_ctx.return_value = _ctx()
        mock_identity.get_face_settings.return_value = None
        status, body = _call(_event("GET", "/entities/settings/faces"))
        assert status == 200
        assert body["faces"] == "persistent" and body["effective"] == "persistent"
        assert body["facesEnabled"] is True and body["enrollmentEnabled"] is True
        assert body["identityReviewTeamId"] is None

    def test_persistent_without_enrollment_is_refused_by_name(
        self, mock_ctx, mock_identity, monkeypatch
    ):
        monkeypatch.delenv("FACES_ENROLLMENT_ENABLED")
        mock_ctx.return_value = _ctx()
        status, body = _put({"faces": "persistent"})
        assert status == 400
        assert "FACES_PERSISTENT_UNAVAILABLE" in json.dumps(body)
        mock_identity.put_face_settings.assert_not_called()

    def test_above_off_without_faces_enabled_is_refused(self, mock_ctx, mock_identity, monkeypatch):
        monkeypatch.delenv("FACES_ENABLED")
        mock_ctx.return_value = _ctx()
        status, body = _put({"faces": "hour_only"})
        assert status == 400
        assert "FACES_DISABLED" in json.dumps(body)

    def test_effective_narrows_persistent_to_hour_only(self, mock_ctx, mock_identity, monkeypatch):
        mock_ctx.return_value = _ctx()
        mock_identity.get_face_settings.return_value = {"faces": "persistent"}
        monkeypatch.delenv("FACES_ENROLLMENT_ENABLED")
        status, body = _call(_event("GET", "/entities/settings/faces"))
        assert status == 200
        assert (body["faces"], body["effective"]) == ("persistent", "hour_only")

    @patch("routes.face_settings.publish_event")
    def test_persistent_is_stored_with_retention_and_team(
        self, mock_publish, mock_ctx, mock_identity
    ):
        mock_ctx.return_value = _ctx()
        mock_identity.get_face_settings.return_value = None
        mock_identity.put_face_settings.side_effect = lambda tenant_id, **kw: {
            "faces": kw["faces"],
            "face_retention_days": kw["retention_days"],
            "face_cluster_unbound_retention_days": kw["cluster_retention_days"],
            "identity_review_team_id": kw["identity_review_team_id"],
        }
        status, body = _put(
            {
                "faces": "persistent",
                "faceRetentionDays": 90,
                "faceClusterUnboundRetentionDays": 30,
                "identityReviewTeamId": "identity-reviewers",
            }
        )
        assert status == 200
        assert body["effective"] == "persistent"
        assert body["faceRetentionDays"] == 90
        assert body["faceClusterUnboundRetentionDays"] == 30
        assert body["identityReviewTeamId"] == "identity-reviewers"
        mock_publish.assert_not_called()

    @pytest.mark.parametrize(
        "body",
        [
            {"faces": "persistent", "faceRetentionDays": 0},
            {"faces": "persistent", "faceRetentionDays": "14"},
            {"faces": "persistent", "faceClusterUnboundRetentionDays": 366},
            {"faces": "persistent", "identityReviewTeamId": "has space"},
            {"faces": "sometimes"},
        ],
    )
    def test_invalid_values_are_400(self, mock_ctx, mock_identity, body):
        mock_ctx.return_value = _ctx()
        mock_identity.get_face_settings.return_value = None
        status, _ = _put(body)
        assert status == 400
        mock_identity.put_face_settings.assert_not_called()

    @patch("routes.face_settings.publish_event", return_value="ev-1")
    def test_off_then_persistent_round_trips(self, _publish, mock_ctx, mock_identity):
        mock_ctx.return_value = _ctx()
        stored: dict = {}
        mock_identity.get_face_settings.side_effect = lambda _t: dict(stored) or None

        def _store(_tenant, *, faces, **_kw):
            stored["faces"] = faces
            return dict(stored)

        mock_identity.put_face_settings.side_effect = _store
        status, body = _put({"faces": "off"})
        assert status == 200 and body["faces"] == "off" and body["effective"] == "off"
        status, body = _call(_event("GET", "/entities/settings/faces"))
        assert body["faces"] == "off"
        status, body = _put({"faces": "persistent"})
        assert status == 200 and body["effective"] == "persistent"
        status, body = _call(_event("GET", "/entities/settings/faces"))
        assert body["faces"] == "persistent"

    @patch("routes.face_settings.publish_event")
    def test_leaving_persistent_publishes_the_purge_first(
        self, mock_publish, mock_ctx, mock_identity
    ):
        mock_ctx.return_value = _ctx()
        order: list[str] = []
        mock_identity.get_face_settings.return_value = {"faces": "persistent"}
        mock_publish.side_effect = lambda event: order.append(event.detail_type) or "ev-1"
        mock_identity.put_face_settings.side_effect = lambda *a, **k: (
            order.append("stored") or {"faces": "off"}
        )
        status, body = _put({"faces": "off"})
        assert status == 200
        assert order == ["FacePurgeRequested", "stored"]
        assert body["faces"] == "off"

    @patch("routes.face_settings.publish_event", return_value=None)
    def test_a_failed_purge_publish_changes_nothing(self, _publish, mock_ctx, mock_identity):
        mock_ctx.return_value = _ctx()
        mock_identity.get_face_settings.return_value = {"faces": "persistent"}
        status, _ = _put({"faces": "hour_only"})
        assert status == 503
        mock_identity.put_face_settings.assert_not_called()

    @patch("routes.face_settings.publish_event")
    def test_moving_between_off_and_hour_only_never_purges(
        self, mock_publish, mock_ctx, mock_identity
    ):
        mock_ctx.return_value = _ctx()
        mock_identity.get_face_settings.return_value = {"faces": "hour_only"}
        mock_identity.put_face_settings.return_value = {"faces": "off"}
        status, _ = _put({"faces": "off"})
        assert status == 200
        mock_publish.assert_not_called()
