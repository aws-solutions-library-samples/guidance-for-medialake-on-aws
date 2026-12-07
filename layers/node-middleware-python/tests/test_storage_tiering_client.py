"""AssetAccessor storage-tiering helpers.

Wire contracts verified against ``backend/src/assets/api/routes/storage_tiering.py``:

- GET  /v1/assets/{id}/storage                      → {"data": {"representations": [...]}}
- POST /v1/assets/{id}/tier, …/representations/{rep}/tier, /v1/assets/bulk/tier
       202 (200 for dryRun): {"data": {"items": [...], "summary": {...}}}
- POST /v1/assets/{id}/representations/{rep}/retrieve
       202 {"data": {"status": "requested", "requestId", "estimatedWaitMinutes"}}
       200 {"data": {"status": "already_readable"}}
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from medialake_node_core.errors import NodePermanentError, classify_error
from node_middleware.assets import AssetAccessor, StorageTierRefusedError


def _response(status_code: int, body: dict) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = body
    return resp


def _accessor(http: MagicMock) -> AssetAccessor:
    return AssetAccessor(
        content_bucket="content-bucket",
        tenant_id="tenant-1",
        http_client=http,
        asset_service_url="https://asset-service.internal",
    )


def test_request_tier_posts_one_selector_and_returns_the_items():
    http = MagicMock()
    http.post.return_value = _response(
        202, {"data": {"items": [{"outcome": "queued"}], "summary": {"queued": 1}}}
    )
    out = _accessor(http).request_tier("a-1", tier="offline", include_derived=True)
    assert out["summary"] == {"queued": 1}
    url, kwargs = http.post.call_args.args[0], http.post.call_args.kwargs
    assert url == "https://asset-service.internal/v1/assets/a-1/tier"
    assert kwargs["json"] == {"includeDerived": True, "dryRun": False, "tier": "offline"}

    _accessor(http).request_tier("a-1", representation_id="rep-1", storage_class="GLACIER")
    assert http.post.call_args.args[0].endswith("/v1/assets/a-1/representations/rep-1/tier")
    assert http.post.call_args.kwargs["json"]["storageClass"] == "GLACIER"

    with pytest.raises(ValueError):
        _accessor(http).request_tier("a-1", tier="offline", storage_class="GLACIER")


def test_bulk_tier_is_keyed_on_the_request_id():
    http = MagicMock()
    http.post.return_value = _response(202, {"data": {"bulkId": "tb-1"}})
    out = _accessor(http).request_bulk_tier(
        request_id="exec-9", items=[{"assetId": "a-1"}], storage_class="DEEP_ARCHIVE"
    )
    assert out["bulkId"] == "tb-1"
    body = http.post.call_args.kwargs["json"]
    assert body["requestId"] == "exec-9" and body["items"] == [{"assetId": "a-1"}]
    http.get.return_value = _response(200, {"data": {"bulkId": "tb-1", "status": "completed"}})
    assert _accessor(http).get_bulk_tier("tb-1")["status"] == "completed"
    assert http.get.call_args.args[0].endswith("/v1/assets/bulk/tier/tb-1")


def test_request_retrieval_returns_the_request():
    http = MagicMock()
    http.post.return_value = _response(
        202,
        {
            "data": {
                "status": "requested",
                "requestId": "tr-1",
                "estimatedWaitMinutes": {"low": 60, "high": 720},
            }
        },
    )
    out = _accessor(http).request_retrieval("a-1", "rep-1", retrieval_tier="Bulk", days=3)
    assert out["requestId"] == "tr-1"
    assert http.post.call_args.kwargs["json"] == {"retrievalTier": "Bulk", "days": 3}


def test_a_refusal_is_a_permanent_typed_error_naming_the_code():
    http = MagicMock()
    http.post.return_value = _response(
        422,
        {
            "error": {
                "code": "TIERING_NOT_ENABLED",
                "message": "enable tiering",
                "details": {"connectorId": "c"},
            }
        },
    )
    with pytest.raises(StorageTierRefusedError) as info:
        _accessor(http).request_retrieval("a-1", "rep-1")
    assert info.value.code == "TIERING_NOT_ENABLED"
    assert info.value.details == {"connectorId": "c"}
    assert classify_error(info.value) == (NodePermanentError, True)


def test_a_service_failure_stays_retryable():
    http = MagicMock()
    http.post.return_value = _response(503, {})
    with pytest.raises(RuntimeError) as info:
        _accessor(http).request_tier("a-1", tier="offline")
    assert not isinstance(info.value, StorageTierRefusedError)


def test_ensure_readable_passes_through_when_readable_and_retrieves_when_not():
    http = MagicMock()
    http.get.return_value = _response(
        200,
        {
            "data": {
                "representations": [
                    {"representationId": "rep-1", "readability": "retrieved"},
                    {"representationId": "rep-2", "readability": "offline"},
                ]
            }
        },
    )
    http.post.return_value = _response(202, {"data": {"status": "requested", "requestId": "tr-7"}})
    accessor = _accessor(http)

    readable = accessor.ensure_readable("a-1", "rep-1")
    assert readable["readable"] is True
    http.post.assert_not_called()

    offline = accessor.ensure_readable("a-1", "rep-2", retrieval_tier="Expedited")
    assert offline["readable"] is False and offline["request"]["requestId"] == "tr-7"
    assert http.post.call_args.args[0].endswith("/v1/assets/a-1/representations/rep-2/retrieve")
    assert http.post.call_args.kwargs["json"] == {"retrievalTier": "Expedited"}


def test_ensure_readable_of_an_unknown_representation_is_not_found():
    from node_middleware.assets import AssetNotFoundError

    http = MagicMock()
    http.get.return_value = _response(200, {"data": {"representations": []}})
    with pytest.raises(AssetNotFoundError):
        _accessor(http).ensure_readable("a-1", "rep-x")
