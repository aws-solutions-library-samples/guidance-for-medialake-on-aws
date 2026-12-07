"""Debug Console trace route — assembles a single-object ingestion trace."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

_BACKEND_SRC = Path(__file__).resolve().parents[3] / "src"
_CONNECTORS_ROOT = _BACKEND_SRC / "connectors"
_CONNECTORS_API = _CONNECTORS_ROOT / "api"

for _p in (str(_CONNECTORS_API), str(_CONNECTORS_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


class _FakeNotFoundError(Exception):
    status_code = 404


_su_stub = MagicMock()
_su_stub.get_current_context = MagicMock()
_su_stub.json_response = lambda data: data
_su_exc_stub = MagicMock()
_su_exc_stub.NotFoundError = _FakeNotFoundError
_su_stub.exceptions = _su_exc_stub

sys.modules.setdefault("shared_utilities", _su_stub)
sys.modules.setdefault("shared_utilities.exceptions", _su_exc_stub)
sys.modules.setdefault("shared_utilities.models", MagicMock())

import connectors.api.models as _c_models  # noqa: E402
import connectors.domain as _c_domain  # noqa: E402
import connectors.domain.keys as _c_keys  # noqa: E402
import connectors.domain.prefix_scope as _c_prefix  # noqa: E402
import connectors.domain.trace as _c_trace  # noqa: E402

sys.modules.setdefault("models", _c_models)
sys.modules.setdefault("domain", _c_domain)
sys.modules.setdefault("domain.keys", _c_keys)
sys.modules.setdefault("domain.prefix_scope", _c_prefix)
sys.modules.setdefault("domain.trace", _c_trace)
_c_domain.keys = _c_keys
_c_domain.prefix_scope = _c_prefix
_c_domain.trace = _c_trace

_mock_handler = MagicMock()
_mock_handler.app = MagicMock()
_mock_handler.app.get = lambda path: lambda fn: fn
_mock_handler.tracer = MagicMock()
_mock_handler.tracer.capture_method = lambda f: f
_mock_handler.metrics = MagicMock()
_mock_handler.repository = MagicMock()
sys.modules["handler"] = _mock_handler

import connectors.api.routes.debug_console as debug_console  # noqa: E402

TENANT = "tenant-1"
CONNECTOR = "conn-1"
URI = "s3://bucket/videos/clip.mp4"


def _ctx() -> SimpleNamespace:
    return SimpleNamespace(tenant_id=TENANT, user_id="u", correlation_id="r")


@pytest.fixture(autouse=True)
def _reset():
    debug_console.repository = MagicMock()
    debug_console.get_current_context = _ctx
    debug_console.json_response = lambda data: data
    debug_console._invocations_gateway = MagicMock()
    debug_console.app.current_event.get_query_string_value = lambda name, default=None: (
        URI if name == "storageUri" else default
    )
    yield


class TestInvocationStream:
    def test_returns_invocations_from_gateway(self):
        debug_console.repository.get_connector.return_value = {"connector_id": CONNECTOR}
        debug_console._invocations_gateway.get_recent_invocations.return_value = [
            {"objectKey": "bad.mp4", "outcome": "failed", "errorClass": "delivery"},
            {"objectKey": "ok.mp4", "outcome": "ingested"},
        ]

        def _qs(name, default=None):
            return {"window": "6h", "limit": "50", "outcome": "failed"}.get(name, default)

        debug_console.app.current_event.get_query_string_value = _qs

        result = debug_console.get_invocation_stream(CONNECTOR)
        assert result["count"] == 2
        assert result["window"] == "6h"
        # Filters forwarded to the gateway.
        kwargs = debug_console._invocations_gateway.get_recent_invocations.call_args.kwargs
        assert kwargs["outcome"] == "failed"
        assert kwargs["limit"] == 50

    def test_missing_connector_is_404(self):
        debug_console.repository.get_connector.return_value = None
        debug_console.app.current_event.get_query_string_value = lambda name, default=None: default
        with pytest.raises(debug_console.NotFoundError):
            debug_console.get_invocation_stream(CONNECTOR)

    def test_invalid_limit_falls_back_to_default(self):
        debug_console.repository.get_connector.return_value = {"connector_id": CONNECTOR}
        debug_console._invocations_gateway.get_recent_invocations.return_value = []
        debug_console.app.current_event.get_query_string_value = lambda name, default=None: (
            "notanumber" if name == "limit" else default
        )
        debug_console.get_invocation_stream(CONNECTOR)
        assert (
            debug_console._invocations_gateway.get_recent_invocations.call_args.kwargs["limit"]
            == 200
        )


class TestTraceRoute:
    def test_failure_trace_from_human_review_item(self):
        debug_console.repository.get_connector.return_value = {
            "connector_id": CONNECTOR,
            "config": {},
        }
        debug_console.repository.list_human_review_events.return_value = [
            {
                "storage_uri": URI,
                "error_code": "ASSET_SERVICE_ERROR",
                "failure_class": "processing",
                "origin": "realtime",
            }
        ]

        result = debug_console.get_object_trace(CONNECTOR)
        assert result["outcome"] == "failed"
        assert result["noSecrets"] is True
        # The failed decision step is anchored, with taxonomy error text.
        anchor = next(s for s in result["steps"] if s["isAnchor"])
        assert anchor["stage"] == "asset_decision"
        assert anchor["errorCode"] == "ASSET_SERVICE_ERROR"

    def test_registered_object_trace_shows_real_outcome_not_pending(self, monkeypatch):
        """Regression: a successfully-registered object's trace must show its
        real decision + asset link via the best-effort by-location lookup — not 'pending'."""
        import connectors.api.routes.manage_explorer as manage_explorer

        debug_console.repository.get_connector.return_value = {
            "connector_id": CONNECTOR,
            "config": {},
        }
        debug_console.repository.list_human_review_events.return_value = []
        monkeypatch.setattr(
            manage_explorer,
            "_lookup_asset_by_location",
            lambda connector, uri: {"decision": "new_asset", "assetId": "asset-123"},
        )

        result = debug_console.get_object_trace(CONNECTOR)
        assert result["outcome"] == "became_an_asset"
        assert result["resultingAssetId"] == "asset-123"
        outcome_step = next(s for s in result["steps"] if s["stage"] == "outcome")
        assert "asset-123" in outcome_step["detail"]

    def test_prefix_rejected_trace_is_not_an_asset_by_design(self):
        debug_console.repository.get_connector.return_value = {
            "connector_id": CONNECTOR,
            "config": {"prefixFilter": {"include": ["images/"], "exclude": []}},
        }
        debug_console.repository.list_human_review_events.return_value = []

        result = debug_console.get_object_trace(CONNECTOR)
        # videos/clip.mp4 is outside the images/ include scope.
        assert result["outcome"] == "not_an_asset_by_design"
        prefix_step = next(s for s in result["steps"] if s["stage"] == "prefix_check")
        assert prefix_step["status"] == "skipped"

    def test_missing_connector_is_404(self):
        debug_console.repository.get_connector.return_value = None
        with pytest.raises(debug_console.NotFoundError):
            debug_console.get_object_trace(CONNECTOR)

    def test_missing_storage_uri_is_400(self):
        debug_console.repository.get_connector.return_value = {"connector_id": CONNECTOR}
        debug_console.app.current_event.get_query_string_value = lambda name, default=None: default
        with pytest.raises(debug_console.BadRequestError):
            debug_console.get_object_trace(CONNECTOR)


class TestAssetLookupNamesTheConnectorsRoot:
    """The by-location lookup addresses the connector's own root and key."""

    def _capture(self, monkeypatch):
        from connectors.api.routes import manage_explorer as mx

        seen = {}

        class _Resp:
            def read(self):
                return b'{"data": {"decision": "no_op", "id": "a-1"}}'

        def fake_urlopen(req, timeout):
            seen["url"] = req.full_url
            return _Resp()

        monkeypatch.setattr(mx, "base_url_configured", lambda: True)
        monkeypatch.setattr(mx, "service_url", lambda *_a: "https://api/v1/assets/by-location")
        monkeypatch.setattr(mx.urllib.request, "urlopen", fake_urlopen)
        monkeypatch.setattr(
            "botocore.session.Session.get_credentials",
            lambda _self: type(
                "C",
                (),
                {
                    "get_frozen_credentials": lambda _s: type(
                        "F", (), {"access_key": "A", "secret_key": "S", "token": None}
                    )()
                },
            )(),
        )
        return mx, seen

    def test_an_object_in_the_connectors_bucket_is_looked_up_by_root_and_key(self, monkeypatch):
        mx, seen = self._capture(monkeypatch)
        # The record keeps the bucket in its declared settings.
        connector = {"connector_id": "c-1", "config": {"bucketName": "acme"}}
        hit = mx._lookup_asset_by_location(connector, "s3://acme/in/a b?.mov", tenant_id="t1")
        assert hit == {"decision": "no_op", "assetId": "a-1"}
        assert seen["url"].endswith("?rootId=c-1&key=in%2Fa%20b%3F.mov")

    def test_an_object_in_another_bucket_is_never_looked_up(self, monkeypatch):
        mx, seen = self._capture(monkeypatch)
        # The record keeps the bucket in its declared settings.
        connector = {"connector_id": "c-1", "config": {"bucketName": "acme"}}
        assert (
            mx._lookup_asset_by_location(connector, "s3://other/in/a.mov", tenant_id="t1") is None
        )
        assert "url" not in seen
