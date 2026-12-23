"""GET /assets/{id}/representations/{repId}/metadata and the global overlay on GET /assets/{id}/metadata."""

import json
from decimal import Decimal
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401
import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", "test-assets-table")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")


def _event(path, path_params, query=None):
    return {
        "httpMethod": "GET",
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": path_params,
        "queryStringParameters": query or {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "t1", "sub": "u1"}},
            "requestId": "req-1",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def _ctx():
    return MagicMock(tenant_id="t1", user_id="u1", correlation_id="req-1", is_admin=True)


def _repo(*, core=None, rep=None, metas=()):
    repo = MagicMock()
    repo.find_meta_core.return_value = core
    repo.get_representation.return_value = rep
    repo.list_embedded_block_metas.return_value = list(metas)
    return repo


_META = {
    "standard": "mediainfo",
    "field_count": 212,
    "named": {"technical.video": {"width": Decimal(1920), "frameRate": Decimal("29.97")}},
    "block_versions": {"technical.video": "1.2.0"},
}


@patch("api.routes.manage_representation_metadata.get_current_context")
def test_the_shape(mock_ctx, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    repo = _repo(
        core={"asset_id": "a1", "source_representation_id": "rep-1"},
        rep={"representation_id": "rep-1", "current_version_id": "v3"},
        metas=[_META],
    )
    with patch("api.routes.manage_representation_metadata._repository", repo):
        resp = handler(
            _event(
                "/assets/a1/representations/rep-1/metadata",
                {"asset_id": "a1", "rep_id": "rep-1"},
            ),
            lambda_context,
        )

    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["assetId"] == "a1" and data["representationId"] == "rep-1"
    assert data["versionId"] == "v3" and data["isSourceFile"] is True
    (ns,) = data["namespaces"]
    assert ns["namespace"] == "technical.video" and ns["standard"] == "mediainfo"
    assert ns["blockVersion"] == "1.2.0" and ns["readOnly"] is True
    # Field names are the block's own (camelCase) and numbers stay numbers.
    assert ns["value"] == {"width": 1920, "frameRate": 29.97}
    assert data["tags"] == [{"standard": "mediainfo", "fieldCount": 212}]
    repo.list_embedded_block_metas.assert_called_once_with("t1", "a1", "rep-1", "v3")


@patch("api.routes.manage_representation_metadata.get_current_context")
def test_a_version_id_selects_a_historical_version(mock_ctx, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    repo = _repo(
        core={"asset_id": "a1"},
        rep={"representation_id": "rep-1", "current_version_id": "v3"},
    )
    with patch("api.routes.manage_representation_metadata._repository", repo):
        resp = handler(
            _event(
                "/assets/a1/representations/rep-1/metadata",
                {"asset_id": "a1", "rep_id": "rep-1"},
                {"versionId": "v1"},
            ),
            lambda_context,
        )

    data = json.loads(resp["body"])["data"]
    assert data["versionId"] == "v1" and data["namespaces"] == []
    repo.list_embedded_block_metas.assert_called_once_with("t1", "a1", "rep-1", "v1")


@patch("api.routes.manage_representation_metadata.get_current_context")
def test_an_asset_with_no_pointer_still_answers_for_a_file(mock_ctx, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    repo = _repo(
        core={"asset_id": "a1"}, rep={"representation_id": "rep-1", "current_version_id": "v3"}
    )
    with patch("api.routes.manage_representation_metadata._repository", repo):
        resp = handler(
            _event(
                "/assets/a1/representations/rep-1/metadata",
                {"asset_id": "a1", "rep_id": "rep-1"},
            ),
            lambda_context,
        )

    data = json.loads(resp["body"])["data"]
    assert resp["statusCode"] == 200
    assert data["isSourceFile"] is False and data["namespaces"] == [] and data["tags"] == []


@pytest.mark.parametrize(
    ("core", "rep"),
    [(None, None), ({"asset_id": "a1"}, None)],
    ids=["unknown asset (or another tenant's)", "unknown file"],
)
@patch("api.routes.manage_representation_metadata.get_current_context")
def test_an_unknown_asset_and_an_unknown_file_are_the_same_404(mock_ctx, core, rep, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    with patch("api.routes.manage_representation_metadata._repository", _repo(core=core, rep=rep)):
        resp = handler(
            _event(
                "/assets/a1/representations/rep-1/metadata",
                {"asset_id": "a1", "rep_id": "rep-1"},
            ),
            lambda_context,
        )

    assert resp["statusCode"] == 404


@patch("api.routes.manage_representation_metadata.get_current_context")
def test_the_read_is_tenant_scoped(mock_ctx, lambda_context):
    """Every repository call carries the caller's tenant: another tenant's asset is a miss."""
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    repo = _repo(core=None)
    with patch("api.routes.manage_representation_metadata._repository", repo):
        handler(
            _event(
                "/assets/a1/representations/rep-1/metadata",
                {"asset_id": "a1", "rep_id": "rep-1"},
            ),
            lambda_context,
        )

    repo.find_meta_core.assert_called_once_with("t1", "a1")


def test_no_method_but_get_is_routed(lambda_context):
    from api.handler import handler

    event = _event(
        "/assets/a1/representations/rep-1/metadata", {"asset_id": "a1", "rep_id": "rep-1"}
    )
    for method in ("PUT", "PATCH", "POST", "DELETE"):
        resp = handler({**event, "httpMethod": method}, lambda_context)
        assert resp["statusCode"] in (403, 404, 405), method


@patch("api.routes.manage_metadata.get_current_context")
def test_the_asset_metadata_read_carries_the_global_namespaces(mock_ctx, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    repo = MagicMock()
    repo.find_meta_core.return_value = {
        "asset_id": "a1",
        "source_representation_id": "rep-1",
        "metadata": {},
    }
    repo.list_meta_aliases.return_value = []
    repo.get_representation.return_value = {
        "representation_id": "rep-1",
        "current_version_id": "v3",
    }
    repo.list_embedded_block_metas.return_value = [_META]
    with patch("api.routes.manage_metadata._repository", repo):
        resp = handler(_event("/assets/a1/metadata", {"asset_id": "a1"}), lambda_context)

    data = json.loads(resp["body"])["data"]
    assert data["metadata"]["technical.video"] == {"width": 1920, "frameRate": 29.97}
    (entry,) = data["namespaces"]
    assert entry["namespace"] == "technical.video"
    assert entry["readOnly"] is True and entry["versioned"] is False
    assert entry["blockVersion"] == "1.2.0"
    assert entry["source"] == {"representationId": "rep-1", "versionId": "v3"}
