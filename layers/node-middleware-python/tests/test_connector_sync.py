"""Connector sync client: start only, ``mode`` required, a busy lock is a typed error."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from medialake_node_core import service_urls
from medialake_node_core.connector_sync import (
    SYNC_RUNNING_CODE,
    SyncAlreadyRunning,
    start_connector_sync,
)
from medialake_node_core.errors import NodePermanentError, NodeTransientError
from medialake_node_core.service_errors import (
    ServiceDeniedError,
    ServiceFailedError,
    ServiceRefusedError,
)

BASE = "https://api.example.com/v1"


@pytest.fixture(autouse=True)
def _base_url(monkeypatch):
    monkeypatch.setenv("PLATFORM_API_BASE_URL", BASE)
    service_urls.reset_cache()
    yield
    service_urls.reset_cache()


def _http(status: int, body=None) -> MagicMock:
    http = MagicMock()
    http.post.return_value = MagicMock(status_code=status, json=MagicMock(return_value=body))
    return http


_STARTED = {
    "data": {
        "connectorId": "c-1",
        "syncId": "s-1",
        "status": "syncing",
        "type": "full",
        "mode": "copy",
        "startedAt": "2026-12-22T00:00:00Z",
    }
}


def test_a_connector_sync_posts_the_mode_and_returns_the_sync():
    http = _http(200, _STARTED)
    sync = start_connector_sync(http, "c-1", mode="copy")
    assert sync["syncId"] == "s-1"
    http.post.assert_called_once_with(f"{BASE}/connectors/c-1/sync", json={"mode": "copy"})


def test_a_source_sync_uses_the_source_route_with_a_quoted_ref():
    http = _http(200, {"data": {**_STARTED["data"], "sourceRef": "a/b"}})
    start_connector_sync(http, "c-1", mode="count", source_ref="a/b")
    http.post.assert_called_once_with(
        f"{BASE}/connectors/c-1/sources/a%2Fb/sync", json={"mode": "count"}
    )


@pytest.mark.parametrize("mode", [None, "", "full", "COPY"])
def test_mode_is_required_and_has_no_default(mode):
    http = _http(200, _STARTED)
    with pytest.raises(NodePermanentError):
        start_connector_sync(http, "c-1", mode=mode)  # type: ignore[arg-type]
    http.post.assert_not_called()


def test_a_connector_id_is_required():
    with pytest.raises(NodePermanentError):
        start_connector_sync(_http(200, _STARTED), "", mode="copy")


def test_a_busy_lock_is_sync_already_running():
    body = {
        "error": {
            "code": SYNC_RUNNING_CODE,
            "message": "Connector is already syncing (active job: j-9)",
        }
    }
    with pytest.raises(SyncAlreadyRunning) as excinfo:
        start_connector_sync(_http(409, body), "c-1", mode="copy")
    err = excinfo.value
    assert SYNC_RUNNING_CODE == "CONNECTOR_SYNC_RUNNING"
    assert (err.status_code, err.code) == (409, "CONNECTOR_SYNC_RUNNING")
    assert "already syncing" in err.message
    # Not retried if a node lets it through: it fails the step once.
    assert isinstance(err, ServiceRefusedError)
    assert isinstance(err, NodePermanentError)


def test_another_409_is_a_plain_refusal_not_already_running():
    body = {"error": {"code": "CONNECTOR_AWAITING_SETUP", "message": "waiting"}}
    with pytest.raises(ServiceRefusedError) as excinfo:
        start_connector_sync(_http(409, body), "c-1", mode="copy")
    assert not isinstance(excinfo.value, SyncAlreadyRunning)
    assert excinfo.value.code == "CONNECTOR_AWAITING_SETUP"


def test_a_count_refused_by_a_batch_connector_is_a_400_refusal():
    body = {"error": {"code": "BAD_REQUEST", "message": "count is not supported"}}
    with pytest.raises(ServiceRefusedError) as excinfo:
        start_connector_sync(_http(400, body), "c-1", mode="count")
    assert excinfo.value.status_code == 400


def test_denied_and_failed_keep_their_classes():
    with pytest.raises(ServiceDeniedError):
        start_connector_sync(_http(403, {}), "c-1", mode="copy")
    with pytest.raises(ServiceFailedError) as excinfo:
        start_connector_sync(_http(503, {}), "c-1", mode="copy")
    assert isinstance(excinfo.value, NodeTransientError)
