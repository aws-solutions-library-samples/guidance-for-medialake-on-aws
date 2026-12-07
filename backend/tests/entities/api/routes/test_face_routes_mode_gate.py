"""The tenant face switch gates every face route that recognises or stores a face., the mode table. ``POST /entities/identify``,
``POST /entities/faces/resolve`` and ``POST /entities/{id}/faces`` need the effective mode
``persistent``: 409 ``FACES_OFF`` when the tenant is ``off``, 409 ``FACES_NOT_PERSISTENT``
when it is ``hour_only`` (or ``persistent`` narrowed by the enrollment flag). The
deployment-flag checks run first and keep their own 404 answers. Reads and deletions are
not gated.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — triggers route registration
import pytest

TENANT = "tenant-1"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("RESOURCE_PREFIX", "mlake")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("DERIVED_BUCKET", "mlake-dev-derived")
    monkeypatch.setenv("FACES_ENABLED", "true")
    monkeypatch.setenv("FACES_ENROLLMENT_ENABLED", "true")
    monkeypatch.setenv("FACES_UNATTENDED_IDENTITIES", "true")


def _event(method: str, path: str, body: dict | None = None) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": TENANT, "sub": "pipeline-node"}},
            "requestId": "req-1",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _call(event):
    from api.handler import handler

    response = handler(event, MagicMock())
    raw = json.loads(response["body"]) if response.get("body") else {}
    return response["statusCode"], raw


def _service_ctx():
    ctx = MagicMock(tenant_id=TENANT, user_id="pipeline-node", principal_type="service")
    ctx.has_permission.return_value = True
    return ctx


_IDENTIFY = {"modality": "face", "probeKey": "tenants/tenant-1/faces/p.jpg"}
_ATTACH = {
    "cropKey": "tenants/tenant-1/faces/c.jpg",
    "sourceAssetId": "asset-1",
    "authorization": {"policyRef": "faces/unattended-resolve@v1", "runId": "run-1"},
}
_RESOLVE = {
    **_ATTACH,
    "mint": {
        "entityTypeId": "person",
        "name": "Unknown person",
        "identityKind": "unknown_recurring_identity",
        "mintKey": "mint-1",
    },
}

_ROUTES = [
    ("routes.identify.get_current_context", "/entities/identify", _IDENTIFY),
    ("routes.face_mint.get_current_context", "/entities/faces/resolve", _RESOLVE),
    ("routes.faces.get_current_context", "/entities/e-1/faces", _ATTACH),
]


def _with_mode(stored: str | None):
    """``None`` is a tenant with no settings row (the default); pass "off" for an explicit off."""
    return patch(
        "routes.face_settings._identity.get_face_settings",
        return_value=({"faces": stored} if stored else None),
    )


@pytest.mark.parametrize(("ctx_target", "path", "body"), _ROUTES)
class TestRecognitionNeedsPersistent:
    def test_off_answers_409_faces_off(self, ctx_target, path, body):
        with patch(ctx_target, return_value=_service_ctx()), _with_mode("off"):
            status, raw = _call(_event("POST", path, body))
        assert status == 409
        assert raw["error"]["code"] == "FACES_OFF"

    def test_unset_is_not_refused_by_the_tenant_switch(self, ctx_target, path, body):
        with patch(ctx_target, return_value=_service_ctx()), _with_mode(None):
            _status, raw = _call(_event("POST", path, body))
        assert (raw.get("error") or {}).get("code") not in ("FACES_OFF", "FACES_NOT_PERSISTENT")

    def test_hour_only_answers_409_not_persistent(self, ctx_target, path, body):
        with patch(ctx_target, return_value=_service_ctx()), _with_mode("hour_only"):
            status, raw = _call(_event("POST", path, body))
        assert status == 409
        assert raw["error"]["code"] == "FACES_NOT_PERSISTENT"

    def test_persistent_narrowed_by_the_enrollment_flag_is_not_persistent(
        self, ctx_target, path, body, monkeypatch
    ):
        """identify checks only faces.enabled, so it reaches the gate with enrollment
        off and is refused there; the enrollment routes keep their 404 first."""
        monkeypatch.delenv("FACES_ENROLLMENT_ENABLED")
        with patch(ctx_target, return_value=_service_ctx()), _with_mode("persistent"):
            status, raw = _call(_event("POST", path, body))
        if path == "/entities/identify":
            assert status == 409
            assert raw["error"]["code"] == "FACES_NOT_PERSISTENT"
        else:
            assert status == 404

    def test_the_deployment_flag_still_answers_first(self, ctx_target, path, body, monkeypatch):
        monkeypatch.delenv("FACES_ENABLED")
        monkeypatch.delenv("FACES_ENROLLMENT_ENABLED")
        with patch(ctx_target, return_value=_service_ctx()), _with_mode("persistent"):
            status, _ = _call(_event("POST", path, body))
        assert status == 404


class TestTheHelper:
    def test_persistent_passes(self):
        from routes.face_settings import require_face_mode

        with _with_mode("persistent"):
            assert require_face_mode(_service_ctx(), "persistent") == "persistent"

    def test_hour_only_passes_an_hour_only_minimum(self):
        from routes.face_settings import require_face_mode

        with _with_mode("hour_only"):
            assert require_face_mode(_service_ctx(), "hour_only") == "hour_only"

    def test_off_refuses_an_hour_only_minimum_as_faces_off(self):
        from routes.face_settings import FaceModeRefusedError, require_face_mode

        with _with_mode("off"), pytest.raises(FaceModeRefusedError) as exc:
            require_face_mode(_service_ctx(), "hour_only")
        assert exc.value.error_code == "FACES_OFF"
        assert exc.value.status_code == 409
