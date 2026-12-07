"""Tests for POST /assets/resolve — batch resolve endpoint.

HTTP 207 envelope; each item reports its OWN decision rather than collapsing every
non-resolution into one "pending" — an asset whose essence is cold, one that was never
given a proxy, and one the caller may not read need three different actions. Route must
NOT be shadowed by POST /assets/<asset_id>/resolve.
"""

import json
from unittest.mock import MagicMock, patch

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _batch_event(body: dict) -> dict:
    return {
        "httpMethod": "POST",
        "path": "/assets/resolve",
        "resource": "/assets/resolve",
        "pathParameters": None,
        "headers": {"Content-Type": "application/json"},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "t1", "sub": "u1"}},
            "requestId": "req-batch-1",
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


def _resolved_result(asset_id: str) -> dict:
    return {
        "decision": "resolved",
        "representation_id": f"rep-{asset_id}",
        "purpose": "proxy/viewing",
        "purpose_requested": ["proxy/viewing"],
        "structure": "single_file",
        "primary_component_id": f"comp-{asset_id}",
        "component_count": 1,
        "components": [
            {
                "component_id": f"comp-{asset_id}",
                "role": "primary",
                "availability": "immediate",
                "location": {
                    "signed_url": f"https://signed/{asset_id}",
                    "uri": f"s3://b/{asset_id}.mp4",
                },
            }
        ],
        "availability": "immediate",
    }


def _no_match_result() -> dict:
    return {"decision": "no_match", "reason": "absent"}


def _archived_result() -> dict:
    return {
        "decision": "archived",
        "representation_id": "rep-cold",
        "purpose": "master/preservation",
        "archived_component_ids": ["comp-cold"],
    }


# ---------------------------------------------------------------------------
# Test: mixed batch → 207 with one immediate + one pending item
# ---------------------------------------------------------------------------


@patch("api.routes.resolve_batch._repository")
@patch("api.routes.resolve_batch.get_current_context")
@patch("api.routes.resolve_batch.resolve")
def test_batch_207_mixed(mock_resolve, mock_ctx, mock_repo, lambda_context):
    """Mixed batch returns HTTP 207 with each item carrying its own decision."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(
        tenant_id="t1", user_id="u1", correlation_id="req-batch-1", is_admin=True
    )
    mock_resolve.side_effect = [
        _resolved_result("a1"),  # first request → resolved
        _no_match_result(),  # second request → no_match
    ]

    body = {
        "accepts": ["proxy/viewing"],
        "requests": [{"assetId": "a1"}, {"assetId": "a2"}],
    }
    resp = h.handler(_batch_event(body), lambda_context)

    assert resp["statusCode"] == 207, f"expected 207, got {resp['statusCode']}: {resp['body']}"

    payload = json.loads(resp["body"])
    results = payload["data"]["results"]
    assert len(results) == 2

    # First item: resolved, with the component list every consumer reads.
    r0 = results[0]
    assert r0["assetId"] == "a1"
    assert r0["decision"] == "resolved"
    assert r0["availability"] == "immediate"
    assert r0["representationId"] == "rep-a1"
    assert r0["components"][0]["location"]["signed_url"] == "https://signed/a1"

    # Second item: its own decision, NOT a blanket "pending".
    r1 = results[1]
    assert r1["assetId"] == "a2"
    assert r1["decision"] == "no_match"
    assert r1["availability"] == "unavailable"
    assert r1["error"]["code"] == "REPRESENTATION_UNAVAILABLE"
    assert r1["error"]["reason"] == "absent"

    # Meta block present
    assert "meta" in payload


# ---------------------------------------------------------------------------
# Test: route not shadowed — POST /assets/resolve reaches the batch handler
# ---------------------------------------------------------------------------


@patch("api.routes.resolve_batch._repository")
@patch("api.routes.resolve_batch.get_current_context")
@patch("api.routes.resolve_batch.resolve")
def test_batch_route_not_shadowed(mock_resolve, mock_ctx, mock_repo, lambda_context):
    """POST /assets/resolve must reach the batch handler, not the per-asset route.

    We confirm this by asserting: (a) status 207 (not the per-asset 200/404),
    and (b) the results list length equals the number of requests (only the
    batch handler produces a results list).
    """
    import api.handler as h

    mock_ctx.return_value = MagicMock(
        tenant_id="t1", user_id="u1", correlation_id="req-batch-2", is_admin=True
    )
    mock_resolve.side_effect = [
        _resolved_result("x1"),
        _resolved_result("x2"),
        _resolved_result("x3"),
    ]

    body = {
        "accepts": ["proxy/viewing"],
        "requests": [{"assetId": "x1"}, {"assetId": "x2"}, {"assetId": "x3"}],
    }
    resp = h.handler(_batch_event(body), lambda_context)

    assert resp["statusCode"] == 207
    payload = json.loads(resp["body"])
    results = payload["data"]["results"]
    # If route was shadowed, we'd get per-asset JSON (no 'results' key, no 207)
    assert len(results) == 3, "batch handler did not run — route was shadowed"


# ---------------------------------------------------------------------------
# Test: tenant_id is passed to resolve() for each item
# ---------------------------------------------------------------------------


@patch("api.routes.resolve_batch._repository")
@patch("api.routes.resolve_batch.get_current_context")
@patch("api.routes.resolve_batch.resolve")
def test_batch_passes_tenant_id(mock_resolve, mock_ctx, mock_repo, lambda_context):
    """resolve() must be called with tenant_id from the authenticated context."""
    import api.handler as h

    tenant = "tenant-xyz"
    mock_ctx.return_value = MagicMock(
        tenant_id=tenant, user_id="u1", correlation_id="req-batch-3", is_admin=True
    )
    mock_resolve.side_effect = [_resolved_result("b1"), _no_match_result()]

    body = {
        "accepts": ["proxy/viewing"],
        "requests": [{"assetId": "b1"}, {"assetId": "b2"}],
    }
    h.handler(_batch_event(body), lambda_context)

    # Both calls must carry tenant_id=tenant
    for c in mock_resolve.call_args_list:
        assert c.kwargs.get("tenant_id") == tenant, (
            f"tenant_id not passed correctly; got kwargs={c.kwargs}"
        )


# ---------------------------------------------------------------------------
# Test: malformed batch body → 400 (whole-batch validation)
# ---------------------------------------------------------------------------


@patch("api.routes.resolve_batch._repository")
@patch("api.routes.resolve_batch.get_current_context")
@patch("api.routes.resolve_batch.resolve")
def test_batch_missing_requests_field(mock_resolve, mock_ctx, mock_repo, lambda_context):
    """A body missing 'requests' yields a 400 validation error."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(
        tenant_id="t1", user_id="u1", correlation_id="req-batch-4", is_admin=True
    )

    resp = h.handler(_batch_event({}), lambda_context)
    assert resp["statusCode"] == 400
    mock_resolve.assert_not_called()


# ---------------------------------------------------------------------------
# Test: empty requests list → 207 with empty results
# ---------------------------------------------------------------------------


@patch("api.routes.resolve_batch._repository")
@patch("api.routes.resolve_batch.get_current_context")
@patch("api.routes.resolve_batch.resolve")
def test_batch_empty_requests(mock_resolve, mock_ctx, mock_repo, lambda_context):
    """An empty requests list returns 207 with an empty results array."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(
        tenant_id="t1", user_id="u1", correlation_id="req-batch-5", is_admin=True
    )

    resp = h.handler(_batch_event({"accepts": ["proxy/viewing"], "requests": []}), lambda_context)
    assert resp["statusCode"] == 207
    payload = json.loads(resp["body"])
    assert payload["data"]["results"] == []
    mock_resolve.assert_not_called()


# ---------------------------------------------------------------------------
# Test: a cold item is distinguishable from a missing one
# ---------------------------------------------------------------------------


@patch("api.routes.resolve_batch._repository")
@patch("api.routes.resolve_batch.get_current_context")
@patch("api.routes.resolve_batch.resolve")
def test_archived_item_is_distinguishable_from_a_missing_one(
    mock_resolve, mock_ctx, mock_repo, lambda_context
):
    """Cold essence and absent essence must not share a result shape.

    The fix for one is a restore and the fix for the other is a re-ingest, so a caller
    handed the same answer for both cannot choose. This is the case the previous
    blanket "pending" erased.
    """
    import api.handler as h

    mock_ctx.return_value = MagicMock(
        tenant_id="t1", user_id="u1", correlation_id="req-batch-6", is_admin=True
    )
    mock_resolve.side_effect = [_archived_result(), _no_match_result()]

    body = {
        "accepts": ["master/preservation"],
        "requests": [{"assetId": "cold"}, {"assetId": "gone"}],
    }
    resp = h.handler(_batch_event(body), lambda_context)

    assert resp["statusCode"] == 207
    results = json.loads(resp["body"])["data"]["results"]
    assert results[0]["decision"] == "archived"
    assert results[0]["error"]["code"] == "ASSET_RESOLVE_ARCHIVED"
    assert results[0]["error"]["archivedComponentIds"] == ["comp-cold"]
    assert results[1]["decision"] == "no_match"
    assert results[1]["error"]["code"] == "REPRESENTATION_UNAVAILABLE"


# ---------------------------------------------------------------------------
# Test: accepts is required and validated for the whole batch
# ---------------------------------------------------------------------------


@patch("api.routes.resolve_batch._repository")
@patch("api.routes.resolve_batch.get_current_context")
@patch("api.routes.resolve_batch.resolve")
def test_batch_requires_accepts(mock_resolve, mock_ctx, mock_repo, lambda_context):
    import api.handler as h

    mock_ctx.return_value = MagicMock(
        tenant_id="t1", user_id="u1", correlation_id="req-batch-7", is_admin=True
    )

    resp = h.handler(_batch_event({"requests": [{"assetId": "a1"}]}), lambda_context)
    assert resp["statusCode"] == 400
    mock_resolve.assert_not_called()


@patch("api.routes.resolve_batch._repository")
@patch("api.routes.resolve_batch.get_current_context")
@patch("api.routes.resolve_batch.resolve")
def test_batch_rejects_an_unregistered_purpose_before_resolving_anything(
    mock_resolve, mock_ctx, mock_repo, lambda_context
):
    """One bad purpose fails the whole call rather than every item individually."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(
        tenant_id="t1", user_id="u1", correlation_id="req-batch-8", is_admin=True
    )

    body = {"accepts": ["viewing_proxy"], "requests": [{"assetId": "a1"}]}
    resp = h.handler(_batch_event(body), lambda_context)

    assert resp["statusCode"] == 400
    mock_resolve.assert_not_called()


# ---------------------------------------------------------------------------
# Test: one raising item must not take the batch down with it
# ---------------------------------------------------------------------------


@patch("api.routes.resolve_batch._repository")
@patch("api.routes.resolve_batch.get_current_context")
@patch("api.routes.resolve_batch.resolve")
def test_one_raising_item_does_not_abort_the_batch(
    mock_resolve, mock_ctx, mock_repo, lambda_context
):
    """A malformed asset is reported as its own item; the rest still answer.

    ``_resolve_item`` had no exception boundary, so anything raised out of
    ``resolve()`` — a malformed stored tree, a per-item ``constraints`` validation
    failure — escaped the list comprehension and turned the whole request into a 500.
    Every asset that DID resolve was discarded with it, and the caller could not tell
    which asset was at fault or retry the remainder.
    """
    import api.handler as h

    mock_ctx.return_value = MagicMock(
        tenant_id="t1", user_id="u1", correlation_id="req-batch-err", is_admin=True
    )
    mock_resolve.side_effect = [
        _resolved_result("a1"),
        KeyError("representation row is missing 'components'"),
        _no_match_result(),
    ]

    body = {
        "accepts": ["proxy/viewing"],
        "requests": [{"assetId": "a1"}, {"assetId": "a-bad"}, {"assetId": "a3"}],
    }
    resp = h.handler(_batch_event(body), lambda_context)

    assert resp["statusCode"] == 207, (
        f"one bad item must not change the status; got {resp['statusCode']}: {resp['body']}"
    )
    results = json.loads(resp["body"])["data"]["results"]
    assert len(results) == 3, "every requested asset must get an item"

    assert results[0]["decision"] == "resolved"
    assert results[0]["assetId"] == "a1"

    bad = results[1]
    assert bad["assetId"] == "a-bad"
    # NOT folded into no_match: "no representation matched" would send the caller to
    # produce one, which is the wrong action for a failure to evaluate.
    assert bad["decision"] == "error"
    assert bad["availability"] == "unavailable"
    assert bad["error"]["code"] == "INTERNAL_ERROR"

    # The item AFTER the failure is still evaluated.
    assert results[2]["assetId"] == "a3"
    assert results[2]["decision"] == "no_match"


@patch("api.routes.resolve_batch._repository")
@patch("api.routes.resolve_batch.get_current_context")
@patch("api.routes.resolve_batch.resolve")
def test_an_error_item_does_not_leak_internal_detail(
    mock_resolve, mock_ctx, mock_repo, lambda_context
):
    """The exception message stays in the log, not in the response body."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(
        tenant_id="t1", user_id="u1", correlation_id="req-batch-leak", is_admin=True
    )
    secret_ish = "table mlake-prod-assets row TENANT#t9 exploded"
    mock_resolve.side_effect = [RuntimeError(secret_ish)]

    body = {"accepts": ["proxy/viewing"], "requests": [{"assetId": "a-bad"}]}
    resp = h.handler(_batch_event(body), lambda_context)

    assert resp["statusCode"] == 207
    assert secret_ish not in resp["body"]
    assert "mlake-prod-assets" not in resp["body"]


@patch("api.routes.resolve_batch._repository")
@patch("api.routes.resolve_batch.get_current_context")
@patch("api.routes.resolve_batch.resolve")
def test_every_item_raising_still_returns_207_with_all_items(
    mock_resolve, mock_ctx, mock_repo, lambda_context
):
    """A total failure is still per-item, so the caller learns the scope of it."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(
        tenant_id="t1", user_id="u1", correlation_id="req-batch-all", is_admin=True
    )
    mock_resolve.side_effect = RuntimeError("service down")

    body = {
        "accepts": ["proxy/viewing"],
        "requests": [{"assetId": "a1"}, {"assetId": "a2"}],
    }
    resp = h.handler(_batch_event(body), lambda_context)

    assert resp["statusCode"] == 207
    results = json.loads(resp["body"])["data"]["results"]
    assert [r["assetId"] for r in results] == ["a1", "a2"]
    assert all(r["decision"] == "error" for r in results)
