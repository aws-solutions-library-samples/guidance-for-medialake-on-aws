"""Tests for:meth:`AssetAccessor.reclassify_representation` —.

Verifies that ``AssetAccessor.reclassify_representation(...)`` calls
``PATCH /v1/assets/{asset_id}/representations/{rep_id}`` with a camelCase
request body, returns a snake_case dict on HTTP 200, and raises
``PurposeForbidden`` on HTTP 422.

Wire contract confirmed from:
  ``backend/src/assets/api/routes/reclassify_representation.py``

Response body on success (status 200)::

    {
        "data": {
            "assetId": "<asset_id>",
            "representationId": "<rep_id>",
            "purposes": [...],
            "versionId": "v1",
            "technicalChanged": true,
            "updatedAt": null,
        },
        "meta": {"correlationId": "<id>"}
    }

Error body on 422::

    {
        "data": null,
        "error": {
            "code": "REPRESENTATION_PURPOSE_FORBIDDEN",
            "message": "<reason>"
        }
    }
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from node_middleware.assets import AssetAccessor, PurposeForbidden

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_response(status_code: int, json_body: dict) -> MagicMock:
    """Return a minimal fake ``requests.Response``."""
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_body
    resp.raise_for_status.return_value = None
    return resp


def _accessor(fake_http: MagicMock) -> AssetAccessor:
    return AssetAccessor(
        content_bucket="content-bucket",
        tenant_id="tenant-1",
        http_client=fake_http,
        asset_service_url="https://asset-service.internal",
    )


# Real wire shape returned by the Asset Service on success (status 200).
_WIRE_200 = {
    "data": {
        "assetId": "a1",
        "representationId": "rep-1",
        "purposes": ["source_original", "original"],
        "versionId": "v1",
        "technicalChanged": True,
        "updatedAt": None,
    },
    "meta": {"correlationId": "corr-xyz"},
}

# Real wire shape returned on 422 (purpose forbidden guard).
_WIRE_422 = {
    "data": None,
    "error": {
        "code": "REPRESENTATION_PURPOSE_FORBIDDEN",
        "message": "Cannot add purpose 'master' to a source_original representation",
    },
}


# ---------------------------------------------------------------------------
# Happy path — 200 success
# ---------------------------------------------------------------------------


def test_reclassify_returns_snake_case_dict_on_200() -> None:
    """On 200, reclassify_representation unwraps data envelope, returns snake_case keys."""
    fake_http = MagicMock()
    fake_http.patch.return_value = _make_response(200, _WIRE_200)

    result = _accessor(fake_http).reclassify_representation(
        asset_id="a1",
        representation_id="rep-1",
        add_purposes=["original"],
    )

    assert result["asset_id"] == "a1"
    assert result["representation_id"] == "rep-1"
    assert result["purposes"] == ["source_original", "original"]
    assert result["version_id"] == "v1"
    assert result["technical_changed"] is True


def test_reclassify_patches_correct_endpoint() -> None:
    """PATCH goes to /v1/assets/{asset_id}/representations/{rep_id}."""
    fake_http = MagicMock()
    fake_http.patch.return_value = _make_response(200, _WIRE_200)

    _accessor(fake_http).reclassify_representation(
        asset_id="a1",
        representation_id="rep-1",
        add_purposes=["original"],
    )

    call_args = fake_http.patch.call_args
    assert call_args[0][0] == ("https://asset-service.internal/v1/assets/a1/representations/rep-1")


def test_reclassify_sends_camel_case_body_with_add_purposes() -> None:
    """Request body uses camelCase; addPurposes is always present."""
    fake_http = MagicMock()
    fake_http.patch.return_value = _make_response(200, _WIRE_200)

    _accessor(fake_http).reclassify_representation(
        asset_id="a1",
        representation_id="rep-1",
        add_purposes=["original"],
    )

    _, kwargs = fake_http.patch.call_args
    body = kwargs["json"]
    assert body["addPurposes"] == ["original"]
    # optional fields omitted when not supplied
    assert "removePurposes" not in body
    assert "technical" not in body
    assert "status" not in body


def test_reclassify_includes_optional_fields_when_provided() -> None:
    """remove_purposes, technical, and status are included only when given."""
    fake_http = MagicMock()
    fake_http.patch.return_value = _make_response(200, _WIRE_200)

    _accessor(fake_http).reclassify_representation(
        asset_id="a1",
        representation_id="rep-1",
        add_purposes=["original"],
        remove_purposes=["editing_proxy"],
        technical={"codec": "h265"},
        status="ready",
    )

    _, kwargs = fake_http.patch.call_args
    body = kwargs["json"]
    assert body["addPurposes"] == ["original"]
    assert body["removePurposes"] == ["editing_proxy"]
    assert body["technical"] == {"codec": "h265"}
    assert body["status"] == "ready"


# ---------------------------------------------------------------------------
# 422 → PurposeForbidden
# ---------------------------------------------------------------------------


def test_reclassify_raises_purpose_forbidden_on_422() -> None:
    """HTTP 422 with REPRESENTATION_PURPOSE_FORBIDDEN → raises PurposeForbidden."""
    fake_http = MagicMock()
    fake_http.patch.return_value = _make_response(422, _WIRE_422)

    with pytest.raises(PurposeForbidden, match="master"):
        _accessor(fake_http).reclassify_representation(
            asset_id="a1",
            representation_id="rep-1",
            add_purposes=["master"],
        )


def test_reclassify_purpose_forbidden_carries_message() -> None:
    """PurposeForbidden str contains the full message from the 422 body."""
    fake_http = MagicMock()
    fake_http.patch.return_value = _make_response(422, _WIRE_422)

    with pytest.raises(PurposeForbidden) as exc_info:
        _accessor(fake_http).reclassify_representation(
            asset_id="a1",
            representation_id="rep-1",
            add_purposes=["master"],
        )

    assert "source_original" in str(exc_info.value)


# ---------------------------------------------------------------------------
# Non-2xx → hard failure, never a fabricated "version: None" success
# ---------------------------------------------------------------------------


def test_reclassify_raises_transient_on_502_instead_of_returning_no_version() -> None:
    """API Gateway's 502 body must not parse into ``version: None``.

    Regression: the deployed Assets API crashed on every fenced PATCH and API
    Gateway answered 502 ``{"message": "Internal server error"}``. The accessor
    returned ``version: None``, so update-asset-metadata failed with the
    misleading "the Asset Service response omitted 'version'".
    """
    from node_middleware.errors import NodeTransientError

    fake_http = MagicMock()
    fake_http.patch.return_value = _make_response(502, {"message": "Internal server error"})

    with pytest.raises(NodeTransientError, match="502") as exc_info:
        _accessor(fake_http).reclassify_representation(
            asset_id="a1",
            representation_id="rep-1",
            add_purposes=[],
            technical={"format": "mxf"},
        )

    assert "Internal server error" in str(exc_info.value)


def test_reclassify_raises_asset_not_found_on_404() -> None:
    from node_middleware.assets import AssetNotFoundError

    fake_http = MagicMock()
    fake_http.patch.return_value = _make_response(
        404, {"data": None, "error": {"code": "NOT_FOUND", "message": "no rep"}}
    )

    with pytest.raises(AssetNotFoundError):
        _accessor(fake_http).reclassify_representation(
            asset_id="a1",
            representation_id="rep-missing",
            add_purposes=[],
        )


def test_reclassify_raises_on_other_4xx() -> None:
    fake_http = MagicMock()
    fake_http.patch.return_value = _make_response(
        409, {"data": None, "error": {"code": "INVALID_STATE", "message": "asset is archived"}}
    )

    with pytest.raises(RuntimeError, match=r"409.*asset is archived"):
        _accessor(fake_http).reclassify_representation(
            asset_id="a1",
            representation_id="rep-1",
            add_purposes=[],
            technical={"format": "mxf"},
        )


# ---------------------------------------------------------------------------
# PurposeForbidden importable from the public package
# ---------------------------------------------------------------------------


def test_purpose_forbidden_importable_from_node_middleware() -> None:
    """PurposeForbidden must be importable from the top-level package."""
    from node_middleware import PurposeForbidden

    assert issubclass(PurposeForbidden, Exception)


# ---------------------------------------------------------------------------
# Guard rails: no http_client / no asset_service_url
# ---------------------------------------------------------------------------


def test_reclassify_without_http_client_raises() -> None:
    """Missing http_client → RuntimeError with 'http_client' in message."""
    accessor = AssetAccessor(
        content_bucket="content-bucket",
        tenant_id="tenant-1",
    )
    with pytest.raises(RuntimeError, match="http_client"):
        accessor.reclassify_representation(
            asset_id="a1",
            representation_id="rep-1",
            add_purposes=["original"],
        )


def test_reclassify_without_asset_service_url_raises() -> None:
    """Missing asset_service_url → RuntimeError with 'asset_service_url' in message."""
    fake_http = MagicMock()
    accessor = AssetAccessor(
        content_bucket="content-bucket",
        tenant_id="tenant-1",
        http_client=fake_http,
        # no asset_service_url
    )
    with pytest.raises(RuntimeError, match="asset_service_url"):
        accessor.reclassify_representation(
            asset_id="a1",
            representation_id="rep-1",
            add_purposes=["original"],
        )


# ---------------------------------------------------------------------------
# Regression: existing helpers unaffected
# ---------------------------------------------------------------------------


def test_existing_asset_uri_unaffected_by_reclassify() -> None:
    """Adding reclassify_representation must not break existing asset_uri helper."""
    accessor = AssetAccessor(
        content_bucket="my-bucket",
        tenant_id="t1",
    )
    assert accessor.asset_uri("a1") == "s3://my-bucket/tenants/t1/assets/a1"
