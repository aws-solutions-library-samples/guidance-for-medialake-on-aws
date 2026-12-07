"""Tests for PATCH /assets/{assetId}/classification.

The point of this route is that ``asset_type`` used to be immutable after
registration, so an asset the connector could only classify as ``other`` (an
extensionless object, an octet-stream upload, a mislabelled file) matched no
pipeline and could never be corrected. It also has to emit an event, because
``asset_type`` is an OpenSearch filter/facet and a DynamoDB-only write would leave
search stale.
"""

import json
from unittest.mock import MagicMock, patch

from domain.events import AssetReclassified


def _event(asset_id, body):
    return {
        "httpMethod": "PATCH",
        "path": f"/assets/{asset_id}/classification",
        "resource": "/assets/{asset_id}/classification",
        "pathParameters": {"asset_id": asset_id},
        "headers": {"Content-Type": "application/json"},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "t1", "sub": "u1"}},
            "requestId": "req-1",
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


@patch("api.routes.reclassify_asset.publish_event")
@patch("api.routes.reclassify_asset._repository")
@patch("api.routes.reclassify_asset.get_current_context")
def test_reclassify_other_to_image(mock_ctx, mock_repo, mock_publish, lambda_context):
    """The headline case: an unknown asset corrected into a real media type."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="corr-1")
    mock_repo.find_meta_core.return_value = {
        "asset_id": "a1",
        "asset_type": "other",
        "updated_at": "2026-01-01T00:00:00Z",
    }
    mock_repo.update_meta_core.return_value = {"asset_type": "image"}

    resp = h.handler(
        _event("a1", {"mediaType": "image", "reason": "rendered and judged"}),
        lambda_context,
    )

    assert resp["statusCode"] == 200, resp["body"]
    data = json.loads(resp["body"])["data"]
    assert data["assetId"] == "a1"
    assert data["mediaType"] == "image"
    assert data["previousMediaType"] == "other"
    assert data["changed"] is True

    # The write must be tenant-scoped and conditional on updated_at.
    mock_repo.find_meta_core.assert_called_once_with("t1", "a1")
    args, kwargs = mock_repo.update_meta_core.call_args
    assert args[0] == "t1"
    assert args[1] == "a1"
    assert args[2]["asset_type"] == "image"
    assert args[2]["updated_by"] == "u1"
    assert kwargs["expected_updated_at"] == "2026-01-01T00:00:00Z"

    # The event is what makes OpenSearch reproject.
    mock_publish.assert_called_once()
    event = mock_publish.call_args[0][0]
    assert isinstance(event, AssetReclassified)
    assert event.asset_id == "a1"
    assert event.tenant_id == "t1"
    assert event.before == "other"
    assert event.after == "image"
    assert event.reason == "rendered and judged"
    assert event.reclassified_by == "u1"
    assert event.detail_type == "AssetReclassified"
    assert event.source == "media-lake.assets"


@patch("api.routes.reclassify_asset.publish_event")
@patch("api.routes.reclassify_asset._repository")
@patch("api.routes.reclassify_asset.get_current_context")
def test_no_op_when_unchanged_emits_nothing(mock_ctx, mock_repo, mock_publish, lambda_context):
    """Idempotent: a pipeline re-run must not trigger a pointless reindex."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="c")
    mock_repo.find_meta_core.return_value = {"asset_type": "image", "updated_at": "x"}

    resp = h.handler(_event("a1", {"mediaType": "image"}), lambda_context)

    assert resp["statusCode"] == 200, resp["body"]
    data = json.loads(resp["body"])["data"]
    assert data["changed"] is False
    assert data["mediaType"] == "image"
    mock_publish.assert_not_called()
    mock_repo.update_meta_core.assert_not_called()


@patch("api.routes.reclassify_asset.publish_event")
@patch("api.routes.reclassify_asset._repository")
@patch("api.routes.reclassify_asset.get_current_context")
def test_missing_asset_404(mock_ctx, mock_repo, mock_publish, lambda_context):
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="c")
    mock_repo.find_meta_core.return_value = None

    resp = h.handler(_event("nope", {"mediaType": "image"}), lambda_context)

    assert resp["statusCode"] == 404, resp["body"]
    mock_publish.assert_not_called()


@patch("api.routes.reclassify_asset.publish_event")
@patch("api.routes.reclassify_asset._repository")
@patch("api.routes.reclassify_asset.get_current_context")
def test_concurrent_modification_409(mock_ctx, mock_repo, mock_publish, lambda_context):
    """Optimistic concurrency: two reclassifications must not clobber each other."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="c")
    mock_repo.find_meta_core.return_value = {"asset_type": "other", "updated_at": "t0"}
    mock_repo.update_meta_core.side_effect = ValueError("condition failed")

    resp = h.handler(_event("a1", {"mediaType": "document"}), lambda_context)

    assert resp["statusCode"] == 409, resp["body"]
    mock_publish.assert_not_called()


@patch("api.routes.reclassify_asset.publish_event")
@patch("api.routes.reclassify_asset._repository")
@patch("api.routes.reclassify_asset.get_current_context")
def test_invalid_media_type_rejected(mock_ctx, mock_repo, mock_publish, lambda_context):
    """mediaType is a CLOSED enum — arbitrary strings must not be writable."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="c")
    mock_repo.find_meta_core.return_value = {"asset_type": "other", "updated_at": "t0"}

    resp = h.handler(_event("a1", {"mediaType": "hologram"}), lambda_context)

    assert resp["statusCode"] in (400, 422), resp["body"]
    mock_publish.assert_not_called()
    mock_repo.update_meta_core.assert_not_called()


@patch("api.routes.reclassify_asset.publish_event")
@patch("api.routes.reclassify_asset._repository")
@patch("api.routes.reclassify_asset.get_current_context")
def test_confidence_out_of_range_rejected(mock_ctx, mock_repo, mock_publish, lambda_context):
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="c")
    mock_repo.find_meta_core.return_value = {"asset_type": "other", "updated_at": "t0"}

    resp = h.handler(_event("a1", {"mediaType": "image", "confidence": 1.5}), lambda_context)

    assert resp["statusCode"] in (400, 422), resp["body"]
    mock_publish.assert_not_called()


@patch("api.routes.reclassify_asset.publish_event")
@patch("api.routes.reclassify_asset._repository")
@patch("api.routes.reclassify_asset.get_current_context")
def test_confidence_is_carried_into_the_event(mock_ctx, mock_repo, mock_publish, lambda_context):
    """A model-sourced verdict must stay auditable."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="c")
    mock_repo.find_meta_core.return_value = {"asset_type": "other", "updated_at": "t0"}
    mock_repo.update_meta_core.return_value = {"asset_type": "document"}

    resp = h.handler(
        _event(
            "a1",
            {"mediaType": "document", "reason": "single artboard, dense text", "confidence": 0.82},
        ),
        lambda_context,
    )

    assert resp["statusCode"] == 200, resp["body"]
    event = mock_publish.call_args[0][0]
    assert event.confidence == 0.82
    assert event.reason == "single artboard, dense text"
    assert event.after == "document"


@patch("api.routes.reclassify_asset.publish_event")
@patch("api.routes.reclassify_asset._repository")
@patch("api.routes.reclassify_asset.get_current_context")
def test_every_closed_media_type_is_settable(mock_ctx, mock_repo, mock_publish, lambda_context):
    import api.handler as h

    for media_type in (
        "video",
        "audio",
        "image",
        "timed_text",
        "document",
        "project",
        "model",
        "data",
        "archive",
        "other",
    ):
        mock_publish.reset_mock()
        mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="c")
        # Start from a different type so every case is a real change.
        start = "image" if media_type != "image" else "other"
        mock_repo.find_meta_core.return_value = {"asset_type": start, "updated_at": "t0"}
        mock_repo.update_meta_core.return_value = {"asset_type": media_type}

        resp = h.handler(_event("a1", {"mediaType": media_type}), lambda_context)
        assert resp["statusCode"] == 200, (media_type, resp["body"])
        assert json.loads(resp["body"])["data"]["mediaType"] == media_type
        mock_publish.assert_called_once()


@patch("api.routes.reclassify_asset.publish_event")
@patch("api.routes.reclassify_asset._repository")
@patch("api.routes.reclassify_asset.get_current_context")
def test_only_if_guard_skips_already_classified_asset(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    """A library-wide triage pass must not retype confidently-classified assets."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="c")
    mock_repo.find_meta_core.return_value = {"asset_type": "video", "updated_at": "t0"}

    resp = h.handler(_event("a1", {"mediaType": "image", "onlyIf": ["other"]}), lambda_context)

    assert resp["statusCode"] == 200, resp["body"]
    data = json.loads(resp["body"])["data"]
    assert data["changed"] is False
    assert data["skipped"] is True
    assert "video" in data["skippedReason"]
    # Crucially: the asset keeps its existing type, and nothing is written.
    assert data["mediaType"] == "video"
    mock_repo.update_meta_core.assert_not_called()
    mock_publish.assert_not_called()


@patch("api.routes.reclassify_asset.publish_event")
@patch("api.routes.reclassify_asset._repository")
@patch("api.routes.reclassify_asset.get_current_context")
def test_only_if_guard_allows_matching_asset(mock_ctx, mock_repo, mock_publish, lambda_context):
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="c")
    mock_repo.find_meta_core.return_value = {"asset_type": "other", "updated_at": "t0"}
    mock_repo.update_meta_core.return_value = {"asset_type": "image"}

    resp = h.handler(_event("a1", {"mediaType": "image", "onlyIf": ["other"]}), lambda_context)

    assert resp["statusCode"] == 200, resp["body"]
    data = json.loads(resp["body"])["data"]
    assert data["changed"] is True
    assert data.get("skipped") is None
    mock_publish.assert_called_once()


@patch("api.routes.reclassify_asset.publish_event")
@patch("api.routes.reclassify_asset._repository")
@patch("api.routes.reclassify_asset.get_current_context")
def test_only_if_accepts_multiple_types(mock_ctx, mock_repo, mock_publish, lambda_context):
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="c")
    mock_repo.find_meta_core.return_value = {"asset_type": "project", "updated_at": "t0"}
    mock_repo.update_meta_core.return_value = {"asset_type": "document"}

    resp = h.handler(
        _event("a1", {"mediaType": "document", "onlyIf": ["other", "project"]}),
        lambda_context,
    )

    assert resp["statusCode"] == 200, resp["body"]
    assert json.loads(resp["body"])["data"]["changed"] is True


@patch("api.routes.reclassify_asset.publish_event")
@patch("api.routes.reclassify_asset._repository")
@patch("api.routes.reclassify_asset.get_current_context")
def test_omitting_only_if_allows_any_current_type(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    """Without the guard an operator-driven correction can change any type."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="c")
    mock_repo.find_meta_core.return_value = {"asset_type": "video", "updated_at": "t0"}
    mock_repo.update_meta_core.return_value = {"asset_type": "image"}

    resp = h.handler(_event("a1", {"mediaType": "image"}), lambda_context)

    assert resp["statusCode"] == 200, resp["body"]
    assert json.loads(resp["body"])["data"]["changed"] is True
    mock_publish.assert_called_once()


@patch("api.routes.reclassify_asset.publish_event")
@patch("api.routes.reclassify_asset._repository")
@patch("api.routes.reclassify_asset.get_current_context")
def test_only_if_rejects_unknown_media_type(mock_ctx, mock_repo, mock_publish, lambda_context):
    """onlyIf is the same closed enum, so typos are rejected not silently ignored."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="c")
    mock_repo.find_meta_core.return_value = {"asset_type": "other", "updated_at": "t0"}

    resp = h.handler(_event("a1", {"mediaType": "image", "onlyIf": ["unknown"]}), lambda_context)

    assert resp["statusCode"] in (400, 422), resp["body"]
    mock_repo.update_meta_core.assert_not_called()
    mock_publish.assert_not_called()
