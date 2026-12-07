"""Route-level tests for stored voiceprints.

* ``GET``/``PUT /entities/settings/voiceprints`` — the tenant switch: ``persistent``
  is refused by name without voice enrollment, ``effective`` narrows by the flag, and
  leaving ``persistent`` publishes the purge BEFORE the switch is stored;
* ``DELETE /entities/{id}/evidence/voice`` — "Remove voice data";
* a voice attach applies the 20-per-person cap;
* a merge re-points the loser's voice evidence to the survivor.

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
    monkeypatch.delenv("VOICES_ENROLLMENT_ENABLED", raising=False)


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


class TestTheSwitch:
    @patch("routes.voice_settings._identity")
    @patch("routes.voice_settings.get_current_context")
    def test_unset_reads_as_off(self, mock_ctx, mock_identity):
        mock_ctx.return_value = _ctx()
        mock_identity.get_voice_settings.return_value = None
        status, body = _call(_event("GET", "/entities/settings/voiceprints"))
        assert status == 200
        assert (body["voiceprints"], body["effective"], body["enrollmentEnabled"]) == (
            "off",
            "off",
            False,
        )

    @patch("routes.voice_settings._identity")
    @patch("routes.voice_settings.get_current_context")
    def test_persistent_is_refused_without_voice_enrollment(self, mock_ctx, mock_identity):
        mock_ctx.return_value = _ctx()
        status, body = _call(
            _event("PUT", "/entities/settings/voiceprints", body={"voiceprints": "persistent"})
        )
        assert status == 400
        assert "EVIDENCE_VOICE_GATED" in json.dumps(body)
        mock_identity.put_voice_settings.assert_not_called()

    @patch("routes.voice_settings.publish_event")
    @patch("routes.voice_settings._identity")
    @patch("routes.voice_settings.get_current_context")
    def test_persistent_with_enrollment_is_stored_without_a_purge(
        self, mock_ctx, mock_identity, mock_publish, monkeypatch
    ):
        monkeypatch.setenv("VOICES_ENROLLMENT_ENABLED", "true")
        mock_ctx.return_value = _ctx()
        mock_identity.get_voice_settings.return_value = None
        mock_identity.put_voice_settings.return_value = {
            "voiceprints": "persistent",
            "voiceprint_retention_days": 90,
        }
        status, body = _call(
            _event(
                "PUT",
                "/entities/settings/voiceprints",
                body={"voiceprints": "persistent", "voiceprintRetentionDays": 90},
            )
        )
        assert status == 200
        assert body["effective"] == "persistent"
        assert body["voiceprintRetentionDays"] == 90
        mock_publish.assert_not_called()

    @patch("routes.voice_settings.publish_event")
    @patch("routes.voice_settings._identity")
    @patch("routes.voice_settings.get_current_context")
    def test_leaving_persistent_publishes_the_purge_first(
        self, mock_ctx, mock_identity, mock_publish
    ):
        mock_ctx.return_value = _ctx()
        order: list[str] = []
        mock_identity.get_voice_settings.return_value = {"voiceprints": "persistent"}
        mock_publish.side_effect = lambda event: order.append(event.detail_type) or "ev-1"
        mock_identity.put_voice_settings.side_effect = lambda *a, **k: (
            order.append("stored") or {"voiceprints": "off"}
        )
        status, _ = _call(
            _event("PUT", "/entities/settings/voiceprints", body={"voiceprints": "off"})
        )
        assert status == 200
        assert order == ["VoiceprintPurgeRequested", "stored"]

    @patch("routes.voice_settings.publish_event", return_value=None)
    @patch("routes.voice_settings._identity")
    @patch("routes.voice_settings.get_current_context")
    def test_a_failed_purge_publish_changes_nothing(self, mock_ctx, mock_identity, _publish):
        mock_ctx.return_value = _ctx()
        mock_identity.get_voice_settings.return_value = {"voiceprints": "persistent"}
        status, _ = _call(
            _event("PUT", "/entities/settings/voiceprints", body={"voiceprints": "off"})
        )
        assert status == 503
        mock_identity.put_voice_settings.assert_not_called()


class TestClusterRetentionSetting:
    @patch("routes.voice_settings.publish_event")
    @patch("routes.voice_settings._identity")
    @patch("routes.voice_settings.get_current_context")
    def test_the_unbound_cluster_retention_is_stored_and_shown(
        self, mock_ctx, mock_identity, _publish, monkeypatch
    ):
        monkeypatch.setenv("VOICES_ENROLLMENT_ENABLED", "true")
        mock_ctx.return_value = _ctx()
        mock_identity.get_voice_settings.return_value = None
        mock_identity.put_voice_settings.return_value = {
            "voiceprints": "persistent",
            "voice_cluster_unbound_retention_days": 14,
        }
        status, body = _call(
            _event(
                "PUT",
                "/entities/settings/voiceprints",
                body={"voiceprints": "persistent", "voiceClusterUnboundRetentionDays": 14},
            )
        )
        assert status == 200 and body["voiceClusterUnboundRetentionDays"] == 14
        assert mock_identity.put_voice_settings.call_args.kwargs["cluster_retention_days"] == 14

    @pytest.mark.parametrize("days", [0, 366, True])
    @patch("routes.voice_settings._identity")
    @patch("routes.voice_settings.get_current_context")
    def test_an_out_of_range_cluster_retention_is_refused(self, mock_ctx, mock_identity, days):
        mock_ctx.return_value = _ctx()
        status, _body = _call(
            _event(
                "PUT",
                "/entities/settings/voiceprints",
                body={"voiceprints": "off", "voiceClusterUnboundRetentionDays": days},
            )
        )
        assert status in (400, 422)
        mock_identity.put_voice_settings.assert_not_called()


class TestRemoveVoiceData:
    @patch("routes.evidence.voice_lifecycle")
    @patch("routes.evidence._identity")
    @patch("routes.evidence._entities")
    @patch("routes.evidence.get_current_context")
    def test_every_voice_binding_is_detached(
        self, mock_ctx, mock_entities, mock_identity, mock_lifecycle
    ):
        mock_ctx.return_value = _ctx()
        mock_entities.get.return_value = {"entity_id": "e-1", "entity_type_id": "person"}
        mock_lifecycle.detach_all.return_value = 3
        status, body = _call(_event("DELETE", "/entities/e-1/evidence/voice"))
        assert status == 200
        assert body["removed"] == 3
        mock_lifecycle.detach_all.assert_called_once()
        assert mock_lifecycle.detach_all.call_args.args == (mock_identity, "tenant-1", "e-1")
        # The request's Activity context, so the removal is recorded under its caller.
        assert mock_lifecycle.detach_all.call_args.kwargs["ctx"] is not None


class TestTheCapOnAttach:
    @patch("routes.evidence.voice_lifecycle")
    @patch("routes.evidence._identity")
    @patch("routes.evidence._entities")
    @patch("routes.evidence.get_current_context")
    def test_a_voice_attach_applies_the_cap(
        self, mock_ctx, mock_entities, mock_identity, mock_lifecycle, monkeypatch
    ):
        monkeypatch.setenv("VOICES_ENROLLMENT_ENABLED", "true")
        mock_ctx.return_value = _ctx()
        mock_entities.get.return_value = {"entity_id": "e-1", "entity_type_id": "person"}
        mock_identity.get_voice_settings.return_value = {"voiceprints": "persistent"}
        mock_identity.attach_evidence.return_value = {
            "entity_id": "e-1",
            "modality": "voice",
            "evidence_key": "vec-s3-0010/hour-1%23seg:H2:0",
            "pointer": {"vector_index_id": "vec-s3-0010", "vector_key": "hour-1#seg:H2:0"},
            "status": "active",
            "attached_at": "2026-11-20T00:00:00+00:00",
        }
        status, _ = _call(
            _event(
                "POST",
                "/entities/e-1/evidence",
                body={
                    "modality": "voice",
                    "pointer": {"vector_index_id": "vec-s3-0010", "vector_key": "hour-1#seg:H2:0"},
                    "sourceAssetId": "hour-1",
                    "authorization": {"reviewId": "rev-1"},
                },
            )
        )
        assert status == 201
        assert (
            mock_identity.attach_evidence.call_args.kwargs["evidence_key"]
            == "vec-s3-0010/hour-1%23seg:H2:0"
        )
        mock_lifecycle.enforce_cap.assert_called_once()
        assert mock_lifecycle.enforce_cap.call_args.args == (mock_identity, "tenant-1", "e-1")
        # The request's Activity context, so the removal is recorded under its caller.
        assert mock_lifecycle.enforce_cap.call_args.kwargs["ctx"] is not None
