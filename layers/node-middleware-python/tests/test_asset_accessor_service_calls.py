"""AssetAccessor service calls: state changes, reads, lookups and comments.

Every method is tested for a 2xx (URL, body, returned data), a refusal that carries its
status and error code, and, for lookups, a 404 that answers ``None``. A refusal must be an
error the runtime does not blindly retry: see ``service_errors``.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from medialake_node_core.errors import NodePermanentError, NodeTransientError, classify_error
from medialake_node_core.service_errors import (
    ServiceCallError,
    ServiceFailedError,
    ServiceRefusedError,
)
from node_middleware.assets import AssetAccessor

BASE = "https://asset-service.internal/v1"


def _response(status: int, body=None) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status
    resp.json.return_value = body if body is not None else {}
    return resp


def _error(status: int, code: str, details=None) -> MagicMock:
    error = {"code": code, "message": f"{code} happened"}
    if details:
        error["details"] = details
    return _response(status, {"error": error})


def _accessor(http: MagicMock) -> AssetAccessor:
    return AssetAccessor(
        content_bucket="content-bucket",
        tenant_id="tenant-1",
        http_client=http,
        asset_service_url="https://asset-service.internal/",
    )


def _http(method: str, response: MagicMock) -> MagicMock:
    http = MagicMock()
    getattr(http, method).return_value = response
    return http


# (method name, call, http verb, expected URL, expected kwargs)
WRITES = [
    (
        "archive_asset",
        lambda a: a.archive_asset("a1", expected_rev=4, reason="old"),
        "post",
        f"{BASE}/assets/a1/archive",
        {"json": {"expectedRev": 4, "reason": "old"}},
    ),
    (
        "unarchive_asset",
        lambda a: a.unarchive_asset("a1", expected_rev=4),
        "post",
        f"{BASE}/assets/a1/unarchive",
        {"json": {"expectedRev": 4}},
    ),
    (
        "restore_asset",
        lambda a: a.restore_asset("a1", expected_rev=9),
        "post",
        f"{BASE}/assets/a1/restore",
        {"json": {"expectedRev": 9}},
    ),
    (
        "bulk_trash",
        lambda a: a.bulk_trash([{"assetId": "a1", "expectedRev": 2}], reason="dup"),
        "post",
        f"{BASE}/assets/bulk/trash",
        {"json": {"items": [{"assetId": "a1", "expectedRev": 2}], "reason": "dup"}},
    ),
    (
        "remove_representation",
        lambda a: a.remove_representation("a1", "r1", expected_rev=3, reason="stale"),
        "post",
        f"{BASE}/assets/a1/representations/r1/remove",
        {"json": {"expectedRev": 3, "reason": "stale"}},
    ),
    (
        "create_comment",
        lambda a: a.create_comment(
            "a1",
            body="hello",
            subject={"kind": "asset"},
            parent_comment_id="c0",
            mentions=[{"kind": "user", "id": "u1"}],
            idempotency_key="k1",
            author_label="Pipeline: P",
        ),
        "post",
        f"{BASE}/assets/a1/comments",
        {
            "json": {
                "body": "hello",
                "subject": {"kind": "asset"},
                "parentCommentId": "c0",
                "mentions": [{"kind": "user", "id": "u1"}],
                "idempotencyKey": "k1",
                "authorLabel": "Pipeline: P",
            }
        },
    ),
]

READS = [
    ("read_asset", lambda a: a.read_asset("a1"), f"{BASE}/assets/a1", {}),
    (
        "read_asset_metadata",
        lambda a: a.read_asset_metadata("a1"),
        f"{BASE}/assets/a1/metadata",
        {},
    ),
]

LOOKUPS = [
    (
        "find_by_checksum",
        lambda a: a.find_by_checksum("abc"),
        "get",
        f"{BASE}/assets/by-checksum",
        {"params": {"algorithm": "CRC64NVME", "value": "abc"}},
        {"data": {"assetId": "a1", "representationId": "r1", "componentId": "c1"}},
        {"assetId": "a1", "representationId": "r1", "componentId": "c1"},
    ),
    (
        "find_by_location",
        lambda a: a.find_by_location("root-1", "a/b.mov"),
        "get",
        f"{BASE}/assets/by-location",
        {"params": {"rootId": "root-1", "key": "a/b.mov"}},
        {"data": {"assetId": "a1", "locationId": "l1"}},
        {"assetId": "a1", "locationId": "l1"},
    ),
    (
        "find_by_identifier",
        lambda a: a.find_by_identifier("clip-name", "A001"),
        "post",
        f"{BASE}/assets/identifiers/lookup",
        {"json": {"scope": "clip-name", "values": ["A001"]}},
        {"data": {"results": [{"value": "A001", "assetIds": ["a1", "a2"]}]}},
        ["a1", "a2"],
    ),
]


@pytest.mark.parametrize(
    ("name", "call", "verb", "url", "kwargs"), WRITES, ids=[w[0] for w in WRITES]
)
def test_a_write_posts_its_body_and_returns_the_data(name, call, verb, url, kwargs):
    http = _http(verb, _response(200, {"data": {"assetId": "a1", "rev": 5}}))
    assert call(_accessor(http)) == {"assetId": "a1", "rev": 5}
    http.post.assert_called_once_with(url, **kwargs)


@pytest.mark.parametrize(
    ("name", "call", "verb", "url", "kwargs"), WRITES, ids=[w[0] for w in WRITES]
)
def test_a_write_refusal_carries_status_code_and_details_and_is_not_retried(
    name, call, verb, url, kwargs
):
    http = _http(verb, _error(409, "REVISION_CONFLICT", {"reason": "asset_state", "currentRev": 6}))
    with pytest.raises(ServiceRefusedError) as excinfo:
        call(_accessor(http))
    error = excinfo.value
    assert (error.status_code, error.code) == (409, "REVISION_CONFLICT")
    assert error.details["currentRev"] == 6
    assert classify_error(error) == (NodePermanentError, True)


@pytest.mark.parametrize(
    ("name", "call", "verb", "url", "kwargs"), WRITES, ids=[w[0] for w in WRITES]
)
def test_a_server_failure_is_retryable(name, call, verb, url, kwargs):
    http = _http(verb, _error(503, "UNAVAILABLE"))
    with pytest.raises(ServiceFailedError) as excinfo:
        call(_accessor(http))
    assert classify_error(excinfo.value) == (NodeTransientError, True)


@pytest.mark.parametrize(("name", "call", "url", "kwargs"), READS, ids=[r[0] for r in READS])
def test_a_read_gets_the_route_and_returns_the_data(name, call, url, kwargs):
    http = _http("get", _response(200, {"data": {"assetId": "a1", "metadata": {"x": 1}}}))
    assert call(_accessor(http))["assetId"] == "a1"
    http.get.assert_called_once_with(url)


@pytest.mark.parametrize(("name", "call", "url", "kwargs"), READS, ids=[r[0] for r in READS])
def test_a_read_that_is_refused_carries_status_and_code_even_for_404(name, call, url, kwargs):
    http = _http("get", _error(404, "NOT_FOUND"))
    with pytest.raises(ServiceRefusedError) as excinfo:
        call(_accessor(http))
    assert (excinfo.value.status_code, excinfo.value.code) == (404, "NOT_FOUND")


@pytest.mark.parametrize(
    ("name", "call", "verb", "url", "kwargs", "body", "expected"),
    LOOKUPS,
    ids=[x[0] for x in LOOKUPS],
)
def test_a_lookup_returns_what_the_route_answers(name, call, verb, url, kwargs, body, expected):
    http = _http(verb, _response(200, body))
    assert call(_accessor(http)) == expected
    getattr(http, verb).assert_called_once_with(url, **kwargs)


@pytest.mark.parametrize(
    ("name", "call", "verb", "url", "kwargs", "body", "expected"),
    LOOKUPS,
    ids=[x[0] for x in LOOKUPS],
)
def test_a_lookup_answers_none_on_404(name, call, verb, url, kwargs, body, expected):
    http = _http(verb, _error(404, "NOT_FOUND"))
    assert call(_accessor(http)) is None


@pytest.mark.parametrize(
    ("name", "call", "verb", "url", "kwargs", "body", "expected"),
    LOOKUPS,
    ids=[x[0] for x in LOOKUPS],
)
def test_a_lookup_refusal_other_than_404_carries_status_and_code(
    name, call, verb, url, kwargs, body, expected
):
    http = _http(verb, _error(422, "UNKNOWN_ROOT"))
    with pytest.raises(ServiceRefusedError) as excinfo:
        call(_accessor(http))
    assert (excinfo.value.status_code, excinfo.value.code) == (422, "UNKNOWN_ROOT")


def test_find_by_identifier_says_empty_when_nothing_carries_the_value():
    http = _http("post", _response(200, {"data": {"results": [{"value": "A", "assetIds": []}]}}))
    assert _accessor(http).find_by_identifier("clip-name", "A") == []


def test_find_by_location_passes_a_pending_review_answer_through():
    body = {"data": {"assetId": None, "pendingReview": True, "candidateId": "cand-1"}}
    out = _accessor(_http("get", _response(200, body))).find_by_location("root", "k")
    assert out["pendingReview"] is True and out["assetId"] is None


def test_read_asset_is_the_full_read_not_the_core_read():
    """A trashed asset 404s on ``?fields=core``; restore needs its rev."""
    http = _http("get", _response(200, {"data": {"assetId": "a1", "rev": 12}}))
    _accessor(http).read_asset("a1")
    assert "fields" not in http.get.call_args.args[0]
    assert http.get.call_args.kwargs == {}


def test_optional_body_fields_are_left_out_when_not_given():
    http = _http("post", _response(200, {"data": {}}))
    accessor = _accessor(http)
    accessor.archive_asset("a1", expected_rev=1)
    accessor.create_comment("a1", body="x")
    assert http.post.call_args_list[0].kwargs["json"] == {"expectedRev": 1}
    assert http.post.call_args_list[1].kwargs["json"] == {"body": "x"}


def test_a_refusal_error_is_a_service_call_error():
    http = _http("post", _error(409, "REPRESENTATION_NOT_REMOVABLE", {"reason": "source_original"}))
    with pytest.raises(ServiceCallError) as excinfo:
        _accessor(http).remove_representation("a1", "r1", expected_rev=1)
    assert excinfo.value.details == {"reason": "source_original"}


def test_a_call_without_an_http_client_is_a_setup_error():
    accessor = AssetAccessor(
        content_bucket="b", tenant_id="t", asset_service_url="https://asset-service.internal"
    )
    with pytest.raises(RuntimeError, match="requires an http_client"):
        accessor.read_asset("a1")


def test_list_representations_is_reused_and_raises_typed_errors():
    http = _http("get", _error(500, "INTERNAL"))
    with pytest.raises(ServiceFailedError):
        _accessor(http).list_representations("a1")
