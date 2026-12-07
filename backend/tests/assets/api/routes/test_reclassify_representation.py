"""Tests for PATCH /assets/<asset_id>/representations/<rep_id> reclassify route."""

import json
from unittest.mock import MagicMock, patch

from domain.events import RepresentationReclassified


def _event(asset_id, rep_id, body):
    return {
        "httpMethod": "PATCH",
        "path": f"/assets/{asset_id}/representations/{rep_id}",
        "resource": "/assets/{asset_id}/representations/{repId}",
        "pathParameters": {"asset_id": asset_id, "rep_id": rep_id},
        "headers": {"Content-Type": "application/json"},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "t1", "sub": "u1"}},
            "requestId": "req-1",
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


@patch("api.routes.reclassify_representation.publish_event")
@patch("api.routes.reclassify_representation._repository")
@patch("api.routes.reclassify_representation.get_current_context")
def test_reclassify_200_happy_path(mock_ctx, mock_repo, mock_publish, lambda_context):
    """200 response: purposes updated, event emitted once with correct fields."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="corr-1")
    mock_repo.get_representation.return_value = {
        "representation_id": "rep-1",
        "asset_id": "a1",
        "purposes": ["source/original"],
        "technical": {},
        "status": "active",
        "current_version_id": "ver-3",
    }

    body = {"addPurposes": ["proxy/viewing"]}
    resp = h.handler(_event("a1", "rep-1", body), lambda_context)

    assert resp["statusCode"] == 200, resp["body"]
    data = json.loads(resp["body"])["data"]
    assert data["assetId"] == "a1"
    assert data["representationId"] == "rep-1"
    assert "proxy/viewing" in data["purposes"]
    assert "source/original" in data["purposes"]
    assert data["versionId"] == "ver-3"
    assert data["technicalChanged"] is False

    meta = json.loads(resp["body"])["meta"]
    assert meta["correlationId"] == "corr-1"

    # Event emitted exactly once with correct type and fields.
    mock_publish.assert_called_once()
    ev = mock_publish.call_args[0][0]
    assert isinstance(ev, RepresentationReclassified)
    assert ev.asset_id == "a1"
    assert ev.tenant_id == "t1"
    assert ev.representation_id == "rep-1"
    assert ev.added_purposes == ["proxy/viewing"]
    assert ev.removed_purposes == []
    assert "proxy/viewing" in ev.purposes
    assert ev.technical_changed is False
    assert ev.version_id == "ver-3"

    # Verify tenant_id was passed to the service call (via mock_repo).
    mock_repo.get_representation.assert_called_once_with("t1", "a1", "rep-1")


@patch("api.routes.reclassify_representation.publish_event")
@patch("api.routes.reclassify_representation._repository")
@patch("api.routes.reclassify_representation.get_current_context")
def test_reclassify_422_purpose_forbidden(mock_ctx, mock_repo, mock_publish, lambda_context):
    """Adding master to a source_original rep raises PurposeForbiddenError → 422."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="corr-1")
    mock_repo.get_representation.return_value = {
        "representation_id": "rep-1",
        "asset_id": "a1",
        "purposes": ["source/original"],
        "technical": {},
        "status": "active",
        "current_version_id": "ver-1",
    }

    # master is a delivery-only purpose forbidden on source_original reps.
    body = {"addPurposes": ["master/preservation"]}
    resp = h.handler(_event("a1", "rep-1", body), lambda_context)

    assert resp["statusCode"] == 422, resp["body"]
    payload = json.loads(resp["body"])
    assert payload["error"]["code"] == "REPRESENTATION_PURPOSE_FORBIDDEN"
    mock_publish.assert_not_called()


@patch("api.routes.reclassify_representation.publish_event")
@patch("api.routes.reclassify_representation._repository")
@patch("api.routes.reclassify_representation.get_current_context")
def test_reclassify_404_rep_not_found(mock_ctx, mock_repo, mock_publish, lambda_context):
    """Representation not found → 404."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="corr-1")
    mock_repo.get_representation.return_value = None

    body = {"addPurposes": ["proxy/viewing"]}
    resp = h.handler(_event("a1", "missing-rep", body), lambda_context)

    assert resp["statusCode"] == 404, resp["body"]
    mock_publish.assert_not_called()


@patch("api.routes.reclassify_representation.publish_event")
@patch("api.routes.reclassify_representation._repository")
@patch("api.routes.reclassify_representation.get_current_context")
def test_reclassify_400_empty_body(mock_ctx, mock_repo, mock_publish, lambda_context):
    """Empty body (no change fields) → 400 Bad Request."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="corr-1")

    resp = h.handler(_event("a1", "rep-1", {}), lambda_context)

    assert resp["statusCode"] == 400, resp["body"]
    mock_publish.assert_not_called()


@patch("api.routes.reclassify_representation.publish_event")
@patch("api.routes.reclassify_representation._repository")
@patch("api.routes.reclassify_representation.get_current_context")
def test_reclassify_400_empty_add_purposes_list(mock_ctx, mock_repo, mock_publish, lambda_context):
    """Empty addPurposes list alone (no other change fields) → 400 (Fix #4 minor).

    An empty list is semantically a no-op and must count as "not a change field present",
    so the route should reject it with 400 rather than proceeding.
    """
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="corr-1")

    resp = h.handler(_event("a1", "rep-1", {"addPurposes": []}), lambda_context)

    assert resp["statusCode"] == 400, resp["body"]
    mock_publish.assert_not_called()


@patch("api.routes.reclassify_representation.publish_event")
@patch("api.routes.reclassify_representation._repository")
@patch("api.routes.reclassify_representation.get_current_context")
def test_reclassify_200_updatedAt_is_non_null_string(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    """updatedAt in the response body must be a non-null ISO timestamp string (Fix #4)."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="corr-1")
    mock_repo.get_representation.return_value = {
        "representation_id": "rep-1",
        "asset_id": "a1",
        "purposes": ["source/original"],
        "technical": {},
        "status": "active",
        "current_version_id": "ver-1",
    }

    resp = h.handler(_event("a1", "rep-1", {"addPurposes": ["proxy/viewing"]}), lambda_context)

    assert resp["statusCode"] == 200, resp["body"]
    data = json.loads(resp["body"])["data"]
    assert data["updatedAt"] is not None, "updatedAt must not be None"
    assert isinstance(data["updatedAt"], str), "updatedAt must be a string"
    assert len(data["updatedAt"]) > 0, "updatedAt must be non-empty"
    # Spot-check it looks ISO-8601-ish (contains T and Z or +)
    assert "T" in data["updatedAt"], (
        f"updatedAt does not look like ISO timestamp: {data['updatedAt']}"
    )


@patch("api.routes.reclassify_representation.publish_event")
@patch("api.routes.reclassify_representation._repository")
@patch("api.routes.reclassify_representation.get_current_context")
def test_reclassify_400_on_a_bad_technical_entry(mock_ctx, mock_repo, mock_publish, lambda_context):
    """A video list is refused: video is one object."""
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="corr-1")
    mock_repo.get_representation.return_value = {
        "representation_id": "rep-1",
        "purposes": ["source/original"],
        "technical": {},
        "status": "active",
        "version": 1,
    }
    resp = h.handler(
        _event("a1", "rep-1", {"technical": {"video": [{"width": 1}]}}), lambda_context
    )
    assert resp["statusCode"] == 400
    assert json.loads(resp["body"])["error"]["code"] == "VALIDATION_ERROR"
    mock_repo.update_representation.assert_not_called()
    mock_publish.assert_not_called()


@patch("api.routes.reclassify_representation.publish_event")
@patch("api.routes.reclassify_representation._repository")
@patch("api.routes.reclassify_representation.get_current_context")
def test_reclassify_keeps_an_unknown_technical_key_untouched(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="corr-1")
    mock_repo.get_representation.return_value = {
        "representation_id": "rep-1",
        "purposes": ["source/original"],
        "technical": {"format": "mp4"},
        "status": "active",
        "version": 1,
    }
    technical = {"x_unknown": {"nested": [1, 2]}, "video": {"width": 1920, "codec_id": "avc1"}}
    resp = h.handler(_event("a1", "rep-1", {"technical": technical}), lambda_context)
    assert resp["statusCode"] == 200, resp["body"]
    update = mock_repo.update_representation.call_args[0][3]
    assert update["technical"] == {"format": "mp4", **technical}
    # No entry names a component, so the stored components are not read.
    mock_repo.get_components.assert_not_called()


@patch("api.routes.reclassify_representation.publish_event")
@patch("api.routes.reclassify_representation._repository")
@patch("api.routes.reclassify_representation.get_current_context")
def test_reclassify_checks_a_named_component_against_the_stored_ones(
    mock_ctx, mock_repo, mock_publish, lambda_context
):
    import api.handler as h

    mock_ctx.return_value = MagicMock(tenant_id="t1", user_id="u1", correlation_id="corr-1")
    mock_repo.get_representation.return_value = {
        "representation_id": "rep-1",
        "purposes": ["source/original"],
        "technical": {},
        "status": "active",
        "version": 1,
    }
    mock_repo.get_components.return_value = [{"component_id": "comp-aaaaaaaa"}]
    ok = {"video": {"component_id": "comp-aaaaaaaa"}}
    assert h.handler(_event("a1", "rep-1", {"technical": ok}), lambda_context)["statusCode"] == 200
    bad = {"video": {"component_id": "comp-bbbbbbbb"}}
    resp = h.handler(_event("a1", "rep-1", {"technical": bad}), lambda_context)
    assert resp["statusCode"] == 400
