"""Tests for :meth:`AssetAccessor.update_metadata`,
:meth:`AssetAccessor.find_representation` and
:meth:`AssetAccessor.get_duration_seconds`.

Wire contracts verified against:
- ``backend/src/assets/api/routes/manage_metadata.py``
  PATCH /v1/assets/{id}/metadata body: {<namespace>: {…}}
  200 response: {"data": {"assetId", "complianceStatus", "validationErrors"?}}
  422 response: {"data": null, "error": {"code": "ASSET_VALIDATION_FAILED",
                                         "message": ..., "validationErrors": [...]}}

- ``backend/src/assets/api/routes/get_asset.py``
  GET /v1/assets/{id} response: {"data": {"representations": [
      {"representationId": "...", "purposes": ["..."], ...}
  ], ...}}  (camelCase, by_alias=True)
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from node_middleware.assets import AssetAccessor, MetadataValidationError

# ---------------------------------------------------------------------------
# Helpers (mirror reclassify/resolver test helpers exactly)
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


# ---------------------------------------------------------------------------
# Wire shapes
# ---------------------------------------------------------------------------

_WIRE_UPDATE_200 = {
    "data": {
        "assetId": "a1",
        "complianceStatus": "compliant",
        "validationErrors": [],
    },
    "meta": {"correlationId": "corr-abc"},
}

_WIRE_UPDATE_200_NO_VALIDATION_ERRORS = {
    "data": {
        "assetId": "a1",
        "complianceStatus": "pending",
    },
    "meta": {},
}

_WIRE_UPDATE_422 = {
    "data": None,
    "error": {
        "code": "ASSET_VALIDATION_FAILED",
        "message": "Metadata validation failed for namespace 'technical'",
        "validationErrors": [
            {"field": "codec", "message": "Codec value is not allowed"},
        ],
    },
}

_WIRE_GET_ASSET = {
    "data": {
        "assetId": "a1",
        "representations": [
            {
                "representationId": "rep-source",
                "purposes": ["source_original"],
                "structure": "single_file",
            },
            {
                "representationId": "rep-proxy",
                "purposes": ["editing_proxy", "viewing_proxy"],
                "structure": "single_file",
            },
        ],
    },
    "meta": {},
}

_WIRE_GET_ASSET_NO_REPS = {
    "data": {
        "assetId": "a1",
        "representations": [],
    },
    "meta": {},
}


# ===========================================================================
# update_metadata — happy path (200)
# ===========================================================================


def test_update_metadata_patches_correct_endpoint() -> None:
    """PATCH goes to /v1/assets/{asset_id}/metadata."""
    fake_http = MagicMock()
    fake_http.patch.return_value = _make_response(200, _WIRE_UPDATE_200)

    _accessor(fake_http).update_metadata("a1", namespace="technical", metadata={"codec": "h264"})

    call_args = fake_http.patch.call_args
    assert call_args[0][0] == "https://asset-service.internal/v1/assets/a1/metadata"


def test_update_metadata_sends_namespace_scoped_body() -> None:
    """Body is {namespace: metadata} — top-level key is the namespace id."""
    fake_http = MagicMock()
    fake_http.patch.return_value = _make_response(200, _WIRE_UPDATE_200)

    _accessor(fake_http).update_metadata(
        "a1", namespace="technical", metadata={"codec": "h264", "bitrate": 5000}
    )

    _, kwargs = fake_http.patch.call_args
    body = kwargs["json"]
    assert body == {"technical": {"codec": "h264", "bitrate": 5000}}


def test_update_metadata_returns_snake_case_dict_on_200() -> None:
    """On 200, unwraps data envelope and returns snake_case keys."""
    fake_http = MagicMock()
    fake_http.patch.return_value = _make_response(200, _WIRE_UPDATE_200)

    result = _accessor(fake_http).update_metadata(
        "a1", namespace="technical", metadata={"codec": "h264"}
    )

    assert result["asset_id"] == "a1"
    assert result["compliance_status"] == "compliant"
    assert result["validation_errors"] == []


def test_update_metadata_returns_empty_validation_errors_when_absent() -> None:
    """validationErrors defaults to [] when not present in response data."""
    fake_http = MagicMock()
    fake_http.patch.return_value = _make_response(200, _WIRE_UPDATE_200_NO_VALIDATION_ERRORS)

    result = _accessor(fake_http).update_metadata(
        "a1", namespace="technical", metadata={"codec": "h264"}
    )

    assert result["validation_errors"] == []


def test_update_metadata_falls_back_to_input_asset_id_when_absent() -> None:
    """If response data lacks assetId, the input asset_id is used."""
    fake_http = MagicMock()
    wire = {"data": {"complianceStatus": "ok"}, "meta": {}}
    fake_http.patch.return_value = _make_response(200, wire)

    result = _accessor(fake_http).update_metadata(
        "my-asset", namespace="rights", metadata={"owner": "studio"}
    )

    assert result["asset_id"] == "my-asset"


# ===========================================================================
# update_metadata — 422 → MetadataValidationError
# ===========================================================================


def test_update_metadata_raises_metadata_validation_error_on_422() -> None:
    """HTTP 422 with ASSET_VALIDATION_FAILED → raises MetadataValidationError."""
    fake_http = MagicMock()
    fake_http.patch.return_value = _make_response(422, _WIRE_UPDATE_422)

    with pytest.raises(MetadataValidationError, match="validation failed"):
        _accessor(fake_http).update_metadata("a1", namespace="technical", metadata={"codec": "bad"})


def test_update_metadata_validation_error_carries_validation_errors() -> None:
    """MetadataValidationError.validation_errors contains the list from 422 body."""
    fake_http = MagicMock()
    fake_http.patch.return_value = _make_response(422, _WIRE_UPDATE_422)

    with pytest.raises(MetadataValidationError) as exc_info:
        _accessor(fake_http).update_metadata("a1", namespace="technical", metadata={"codec": "bad"})

    err = exc_info.value
    assert len(err.validation_errors) == 1
    assert err.validation_errors[0]["field"] == "codec"


def test_update_metadata_validation_error_carries_message() -> None:
    """MetadataValidationError message comes from error.message in 422 body."""
    fake_http = MagicMock()
    fake_http.patch.return_value = _make_response(422, _WIRE_UPDATE_422)

    with pytest.raises(MetadataValidationError) as exc_info:
        _accessor(fake_http).update_metadata("a1", namespace="technical", metadata={"codec": "bad"})

    assert "technical" in str(exc_info.value)


# ===========================================================================
# update_metadata — guard rails
# ===========================================================================


def test_update_metadata_without_http_client_raises() -> None:
    """Missing http_client → RuntimeError with 'http_client' in message."""
    accessor = AssetAccessor(
        content_bucket="content-bucket",
        tenant_id="tenant-1",
    )
    with pytest.raises(RuntimeError, match="http_client"):
        accessor.update_metadata("a1", namespace="technical", metadata={})


def test_update_metadata_without_asset_service_url_raises() -> None:
    """Missing asset_service_url → RuntimeError with 'asset_service_url' in message."""
    fake_http = MagicMock()
    accessor = AssetAccessor(
        content_bucket="content-bucket",
        tenant_id="tenant-1",
        http_client=fake_http,
        # no asset_service_url
    )
    with pytest.raises(RuntimeError, match="asset_service_url"):
        accessor.update_metadata("a1", namespace="technical", metadata={})


# ===========================================================================
# reclassify_asset — error statuses must not be parsed as a result
# ===========================================================================


def test_reclassify_asset_success_returns_result() -> None:
    """A 200 is unwrapped into the snake_case result dict."""
    fake_http = MagicMock()
    fake_http.patch.return_value = _make_response(
        200,
        {
            "data": {
                "assetId": "a1",
                "mediaType": "image",
                "previousMediaType": "other",
                "changed": True,
            },
            "meta": {},
        },
    )

    result = _accessor(fake_http).reclassify_asset(asset_id="a1", media_type="image")

    assert result["changed"] is True
    assert result["previous_media_type"] == "other"


def test_reclassify_asset_404_raises_asset_not_found() -> None:
    """404 keeps its dedicated AssetNotFoundError."""
    from node_middleware.assets import AssetNotFoundError

    fake_http = MagicMock()
    fake_http.patch.return_value = _make_response(404, {"data": None, "error": {}})

    with pytest.raises(AssetNotFoundError):
        _accessor(fake_http).reclassify_asset(asset_id="a1", media_type="image")


@pytest.mark.parametrize("status", [409, 422, 500, 503])
def test_reclassify_asset_other_error_statuses_raise(status: int) -> None:
    """409/422/5xx must propagate, not be parsed into a fabricated result.

    An error body has no ``data``, so the old code returned
    ``{"changed": False, "skipped": False}`` — indistinguishable from a
    legitimate guarded no-op, and the caller reported success."""
    fake_http = MagicMock()
    fake_http.patch.return_value = _make_response(
        status, {"data": None, "error": {"message": "nope"}}
    )

    with pytest.raises(RuntimeError, match=str(status)):
        _accessor(fake_http).reclassify_asset(asset_id="a1", media_type="image")


# ===========================================================================
# find_representation — happy path
# ===========================================================================


def test_find_representation_gets_correct_endpoint() -> None:
    """GET goes to /v1/assets/{asset_id}."""
    fake_http = MagicMock()
    fake_http.get.return_value = _make_response(200, _WIRE_GET_ASSET)

    _accessor(fake_http).find_representation("a1", purpose="source_original")

    call_args = fake_http.get.call_args
    assert call_args[0][0] == "https://asset-service.internal/v1/assets/a1"


def test_find_representation_returns_rep_id_when_purpose_matches() -> None:
    """Returns representationId of first rep whose purposes list contains the purpose."""
    fake_http = MagicMock()
    fake_http.get.return_value = _make_response(200, _WIRE_GET_ASSET)

    result = _accessor(fake_http).find_representation("a1", purpose="source_original")

    assert result == "rep-source"


def test_find_representation_matches_multi_purpose_rep() -> None:
    """Returns rep id when the purpose is among multiple purposes on the rep."""
    fake_http = MagicMock()
    fake_http.get.return_value = _make_response(200, _WIRE_GET_ASSET)

    result = _accessor(fake_http).find_representation("a1", purpose="viewing_proxy")

    assert result == "rep-proxy"


def test_find_representation_returns_first_match() -> None:
    """When multiple reps match, returns the first one encountered."""
    fake_http = MagicMock()
    wire = {
        "data": {
            "assetId": "a1",
            "representations": [
                {"representationId": "rep-1", "purposes": ["editing_proxy"]},
                {"representationId": "rep-2", "purposes": ["editing_proxy"]},
            ],
        },
        "meta": {},
    }
    fake_http.get.return_value = _make_response(200, wire)

    result = _accessor(fake_http).find_representation("a1", purpose="editing_proxy")

    assert result == "rep-1"


def test_find_representation_returns_none_when_no_match() -> None:
    """Returns None when no representation's purposes contain the requested purpose."""
    fake_http = MagicMock()
    fake_http.get.return_value = _make_response(200, _WIRE_GET_ASSET)

    result = _accessor(fake_http).find_representation("a1", purpose="nonexistent_purpose")

    assert result is None


def test_find_representation_returns_none_when_no_representations() -> None:
    """Returns None when representations list is empty."""
    fake_http = MagicMock()
    fake_http.get.return_value = _make_response(200, _WIRE_GET_ASSET_NO_REPS)

    result = _accessor(fake_http).find_representation("a1", purpose="source_original")

    assert result is None


def test_find_representation_returns_none_when_representations_key_absent() -> None:
    """Returns None when 'representations' key is absent from data."""
    fake_http = MagicMock()
    wire = {"data": {"assetId": "a1"}, "meta": {}}
    fake_http.get.return_value = _make_response(200, wire)

    result = _accessor(fake_http).find_representation("a1", purpose="source_original")

    assert result is None


# ===========================================================================
# find_representation — guard rails
# ===========================================================================


def test_find_representation_without_http_client_raises() -> None:
    """Missing http_client → RuntimeError with 'http_client' in message."""
    accessor = AssetAccessor(
        content_bucket="content-bucket",
        tenant_id="tenant-1",
    )
    with pytest.raises(RuntimeError, match="http_client"):
        accessor.find_representation("a1", purpose="source_original")


def test_find_representation_without_asset_service_url_raises() -> None:
    """Missing asset_service_url → RuntimeError with 'asset_service_url' in message."""
    fake_http = MagicMock()
    accessor = AssetAccessor(
        content_bucket="content-bucket",
        tenant_id="tenant-1",
        http_client=fake_http,
        # no asset_service_url
    )
    with pytest.raises(RuntimeError, match="asset_service_url"):
        accessor.find_representation("a1", purpose="source_original")


# ===========================================================================
# MetadataValidationError importable from top-level package
# ===========================================================================


def test_metadata_validation_error_importable_from_node_middleware() -> None:
    """MetadataValidationError must be importable from the top-level package."""
    from node_middleware import MetadataValidationError as ExportedError

    assert issubclass(ExportedError, Exception)


# ===========================================================================
# Regression: existing helpers unaffected
# ===========================================================================


def test_existing_asset_uri_unaffected() -> None:
    """Adding new methods must not break the existing asset_uri helper."""
    accessor = AssetAccessor(
        content_bucket="my-bucket",
        tenant_id="t1",
    )
    assert accessor.asset_uri("a1") == "s3://my-bucket/tenants/t1/assets/a1"


# ===========================================================================
# get_duration_seconds — the bound segment producers clamp against
# ===========================================================================
#
# Wire contract: GET /v1/assets/{id} → {"data": {"metadata": {"technical":
# {"general": {"duration_seconds": <float>}}}}}. Namespace payloads are
# free-form dicts, so unlike the model's own fields they are NOT run through
# the Asset Service's camelCase alias generator — the stored key is snake_case
# (see backend/src/assets/domain/segment_service.py::apply_segment_batch, which
# reads exactly this path to validate a batch).


def _wire_asset_with_duration(value) -> dict:
    return {
        "data": {
            "assetId": "a1",
            "metadata": {"technical": {"general": {"duration_seconds": value}}},
        },
        "meta": {},
    }


def test_get_duration_seconds_reads_the_probed_duration() -> None:
    fake_http = MagicMock()
    fake_http.get.return_value = _make_response(200, _wire_asset_with_duration(21.6))

    assert _accessor(fake_http).get_duration_seconds("a1") == 21.6
    assert fake_http.get.call_args[0][0] == "https://asset-service.internal/v1/assets/a1"


def test_get_duration_seconds_accepts_a_camel_case_spelling() -> None:
    """Tolerance for a producer that wrote the other spelling of the key."""
    fake_http = MagicMock()
    fake_http.get.return_value = _make_response(
        200,
        {
            "data": {"metadata": {"technical": {"general": {"durationSeconds": 12.5}}}},
            "meta": {},
        },
    )

    assert _accessor(fake_http).get_duration_seconds("a1") == 12.5


def test_get_duration_seconds_coerces_a_string() -> None:
    """DynamoDB numerics arrive as Decimal and some producers store strings."""
    fake_http = MagicMock()
    fake_http.get.return_value = _make_response(200, _wire_asset_with_duration("6.02"))

    assert _accessor(fake_http).get_duration_seconds("a1") == 6.02


@pytest.mark.parametrize(
    "payload",
    [
        {"data": {}, "meta": {}},  # never probed
        {"data": {"metadata": {}}, "meta": {}},
        {"data": {"metadata": {"technical": {}}}, "meta": {}},
        {"data": {"metadata": {"technical": {"general": {}}}}, "meta": {}},
        {"data": None, "meta": {}},
    ],
)
def test_get_duration_seconds_returns_none_when_unprobed(payload: dict) -> None:
    """No duration is a legitimate answer — the Asset Service also skips its
    upper-bound check in that case, so there is nothing to clamp against."""
    fake_http = MagicMock()
    fake_http.get.return_value = _make_response(200, payload)

    assert _accessor(fake_http).get_duration_seconds("a1") is None


@pytest.mark.parametrize("value", [0, 0.0, -3, "nonsense", "", None, [], {}])
def test_get_duration_seconds_rejects_unusable_values(value) -> None:
    """A zero/negative/unparseable duration is not a bound — clamping to it
    would delete every cue."""
    fake_http = MagicMock()
    fake_http.get.return_value = _make_response(200, _wire_asset_with_duration(value))

    assert _accessor(fake_http).get_duration_seconds("a1") is None


# --- representation fallback -------------------------------------------------
#
# Wire contract: GET /v1/assets/{id} → {"data": {"representations": [{"purposes":
# [...], "technical": {...}}]}}. Verified against the dev environment response for
# 0a1b2c3d4e5f_0123456789ab, an asset ingested through the default video
# pipeline: metadata == {} while proxy/viewing carries a flat durationSeconds
# and source/original carries technical.video[0].durationSeconds. Reading only
# the metadata namespace called that asset unprobed, which is what made
# frame-extract-plan refuse to plan for it.


def _wire_asset_with_representations(*reps: dict) -> dict:
    return {"data": {"assetId": "a1", "representations": list(reps)}, "meta": {}}


def test_get_duration_seconds_falls_back_to_a_flat_representation_duration() -> None:
    """How the proxy registrar writes it."""
    fake_http = MagicMock()
    fake_http.get.return_value = _make_response(
        200,
        _wire_asset_with_representations(
            {"purposes": ["proxy/viewing"], "technical": {"durationSeconds": "10"}}
        ),
    )

    assert _accessor(fake_http).get_duration_seconds("a1") == 10.0


def test_get_duration_seconds_falls_back_to_a_video_track_duration() -> None:
    """How MediaInfo reports it, stored verbatim on source/original."""
    fake_http = MagicMock()
    fake_http.get.return_value = _make_response(
        200,
        _wire_asset_with_representations(
            {
                "purposes": ["source/original"],
                "technical": {"video": [{"durationSeconds": "10", "width": "1280"}]},
            }
        ),
    )

    assert _accessor(fake_http).get_duration_seconds("a1") == 10.0


def test_get_duration_seconds_reads_the_video_object() -> None:
    """The shared technical shape: ``video`` is one object (source-media-info 2.0.0)."""
    fake_http = MagicMock()
    fake_http.get.return_value = _make_response(
        200,
        _wire_asset_with_representations(
            {
                "purposes": ["source/original"],
                "technical": {"video": {"durationSeconds": "12", "width": 1920}},
            }
        ),
    )

    assert _accessor(fake_http).get_duration_seconds("a1") == 12.0


def test_get_duration_seconds_skips_source_renditions() -> None:
    """A rendition's duration is one store run of a live source, never the asset's."""
    fake_http = MagicMock()
    fake_http.get.return_value = _make_response(
        200,
        _wire_asset_with_representations(
            {
                "purposes": ["source/original"],
                "technical": {"general": {"durationSeconds": 649149}},
                "sourceRendition": {"externalId": "f", "state": "stopped"},
            }
        ),
    )

    assert _accessor(fake_http).get_duration_seconds("a1") is None


def test_get_duration_seconds_prefers_the_original_over_a_transcode() -> None:
    """The asset's duration is the original's. A transcode's rounding is a
    property of the transcode, and the response order must not decide."""
    fake_http = MagicMock()
    fake_http.get.return_value = _make_response(
        200,
        _wire_asset_with_representations(
            {"purposes": ["proxy/viewing"], "technical": {"durationSeconds": "9.5"}},
            {"purposes": ["source/original"], "technical": {"video": [{"durationSeconds": "10"}]}},
        ),
    )

    assert _accessor(fake_http).get_duration_seconds("a1") == 10.0


def test_get_duration_seconds_prefers_a_proxy_over_an_unranked_purpose() -> None:
    fake_http = MagicMock()
    fake_http.get.return_value = _make_response(
        200,
        _wire_asset_with_representations(
            {"purposes": ["still/filmstrip"], "technical": {"durationSeconds": "3"}},
            {"purposes": ["proxy/viewing"], "technical": {"durationSeconds": "10"}},
        ),
    )

    assert _accessor(fake_http).get_duration_seconds("a1") == 10.0


def test_get_duration_seconds_namespace_still_wins_over_representations() -> None:
    """The fallback is strictly additive: it may only fire where this method
    previously returned None, or a caller's clamp bound changes under it."""
    fake_http = MagicMock()
    fake_http.get.return_value = _make_response(
        200,
        {
            "data": {
                "metadata": {"technical": {"general": {"duration_seconds": 21.6}}},
                "representations": [
                    {"purposes": ["source/original"], "technical": {"durationSeconds": "10"}}
                ],
            },
            "meta": {},
        },
    )

    assert _accessor(fake_http).get_duration_seconds("a1") == 21.6


def test_get_duration_seconds_ignores_an_audio_only_duration() -> None:
    """A container whose audio outruns its video is common, and for frame
    extraction the video track is what bounds the plan."""
    fake_http = MagicMock()
    fake_http.get.return_value = _make_response(
        200,
        _wire_asset_with_representations(
            {"purposes": ["source/original"], "technical": {"audio": [{"durationSeconds": "12"}]}}
        ),
    )

    assert _accessor(fake_http).get_duration_seconds("a1") is None


@pytest.mark.parametrize(
    "representations",
    [
        None,
        [],
        "not-a-list",
        [None, "junk"],
        [{"purposes": ["source/original"]}],  # no technical block
        [{"purposes": ["source/original"], "technical": {}}],
        [{"purposes": ["source/original"], "technical": {"video": []}}],
        [{"purposes": ["source/original"], "technical": {"durationSeconds": "0"}}],
        [{"purposes": ["source/original"], "technical": {"durationSeconds": "nonsense"}}],
    ],
)
def test_get_duration_seconds_returns_none_for_unusable_representations(
    representations,
) -> None:
    fake_http = MagicMock()
    fake_http.get.return_value = _make_response(
        200, {"data": {"representations": representations}, "meta": {}}
    )

    assert _accessor(fake_http).get_duration_seconds("a1") is None


@pytest.mark.parametrize("status", [404, 403, 500, 503])
def test_get_duration_seconds_raises_on_lookup_failure(status: int) -> None:
    """A failed lookup must not be masked as "no duration": the caller would
    silently skip a clamp it needed and lose the whole batch downstream."""
    fake_http = MagicMock()
    fake_http.get.return_value = _make_response(status, {"data": None, "error": {}})

    with pytest.raises(RuntimeError, match=str(status)):
        _accessor(fake_http).get_duration_seconds("a1")


def test_get_duration_seconds_requires_an_http_client() -> None:
    accessor = AssetAccessor(content_bucket="b", tenant_id="t1")
    with pytest.raises(RuntimeError, match="requires an http_client"):
        accessor.get_duration_seconds("a1")


def test_get_duration_seconds_requires_a_service_url(monkeypatch) -> None:
    monkeypatch.delenv("ASSET_SERVICE_URL", raising=False)
    accessor = AssetAccessor(
        content_bucket="b", tenant_id="t1", http_client=MagicMock(), asset_service_url=None
    )
    with pytest.raises(RuntimeError, match="requires an asset_service_url"):
        accessor.get_duration_seconds("a1")


# ---------------------------------------------------------------------------
# get_metadata
# ---------------------------------------------------------------------------

_WIRE_ASSET_WITH_METADATA = {
    "data": {
        "assetId": "a1",
        "metadata": {
            "technical": {"general": {"duration_seconds": 718.9}},
            "diarization": {
                "diarization_output_bucket": "diarization-output-1",
                "diarization_transcript_key": "micro-workflow/.../final_transcript.json",
            },
        },
    },
    "meta": {},
}


def test_get_metadata_returns_full_map_when_no_namespace() -> None:
    fake = MagicMock()
    fake.get.return_value = _make_response(200, _WIRE_ASSET_WITH_METADATA)
    result = _accessor(fake).get_metadata("a1")
    assert set(result.keys()) == {"technical", "diarization"}
    fake.get.assert_called_once_with("https://asset-service.internal/v1/assets/a1")


def test_get_metadata_returns_namespace_subset() -> None:
    fake = MagicMock()
    fake.get.return_value = _make_response(200, _WIRE_ASSET_WITH_METADATA)
    result = _accessor(fake).get_metadata("a1", "diarization")
    assert result["diarization_output_bucket"] == "diarization-output-1"
    assert result["diarization_transcript_key"].endswith("final_transcript.json")


def test_get_metadata_missing_namespace_returns_empty_dict() -> None:
    fake = MagicMock()
    fake.get.return_value = _make_response(200, _WIRE_ASSET_WITH_METADATA)
    assert _accessor(fake).get_metadata("a1", "does_not_exist") == {}


def test_get_metadata_non_200_raises() -> None:
    fake = MagicMock()
    fake.get.return_value = _make_response(404, {"data": None})
    with pytest.raises(RuntimeError, match="Asset lookup failed"):
        _accessor(fake).get_metadata("a1", "diarization")


def test_get_metadata_without_http_client_raises() -> None:
    accessor = AssetAccessor(
        content_bucket="content-bucket",
        tenant_id="tenant-1",
        asset_service_url="https://asset-service.internal",
    )
    with pytest.raises(RuntimeError, match="requires an http_client"):
        accessor.get_metadata("a1", "diarization")


# ---------------------------------------------------------------------------
# get_metadata_version — pinned reads (load-output@1.3.0)
# ---------------------------------------------------------------------------

_VERSIONS_URL = "https://asset-service.internal/v1/assets/a1/metadata/diarization/versions"


def _versions_page(rows: list[dict], next_cursor: str | None = None) -> dict:
    return {
        "data": {
            "items": rows,
            "pagination": {"nextCursor": next_cursor, "hasMore": next_cursor is not None},
        },
        "meta": {},
    }


class TestGetMetadataVersion:
    def test_returns_the_stored_value_of_the_exact_version(self) -> None:
        fake_http = MagicMock()
        fake_http.get.return_value = _make_response(
            200,
            _versions_page(
                [
                    {"version": 4, "value": {"diarization_transcript_key": "v4"}},
                    {"version": 3, "value": {"diarization_transcript_key": "v3"}},
                ]
            ),
        )

        value = _accessor(fake_http).get_metadata_version("a1", "diarization", 3)

        assert value == {"diarization_transcript_key": "v3"}
        fake_http.get.assert_called_once_with(f"{_VERSIONS_URL}?limit=100")

    def test_pages_until_the_version_is_found(self) -> None:
        fake_http = MagicMock()
        fake_http.get.side_effect = [
            _make_response(200, _versions_page([{"version": 9, "value": {}}], "c2")),
            _make_response(200, _versions_page([{"version": 2, "value": {"k": "v2"}}])),
        ]

        value = _accessor(fake_http).get_metadata_version("a1", "diarization", 2)

        assert value == {"k": "v2"}
        assert fake_http.get.call_args_list[1].args[0] == f"{_VERSIONS_URL}?limit=100&cursor=c2"

    def test_absent_version_is_none_not_current(self) -> None:
        fake_http = MagicMock()
        fake_http.get.return_value = _make_response(
            200, _versions_page([{"version": 1, "value": {}}])
        )
        assert _accessor(fake_http).get_metadata_version("a1", "diarization", 5) is None

    def test_unknown_namespace_404_is_none(self) -> None:
        fake_http = MagicMock()
        fake_http.get.return_value = _make_response(404, {"data": None})
        assert _accessor(fake_http).get_metadata_version("a1", "nope", 1) is None

    def test_server_error_is_surfaced(self) -> None:
        fake_http = MagicMock()
        fake_http.get.return_value = _make_response(500, {"data": None})
        with pytest.raises(RuntimeError, match="status 500"):
            _accessor(fake_http).get_metadata_version("a1", "diarization", 1)


def test_snake_to_camel_keys_is_shallow_and_idempotent() -> None:
    from node_middleware.assets import snake_to_camel_keys

    assert snake_to_camel_keys(
        {"diarization_output_bucket": "b", "alreadyCamel": 1, "nested": {"keep_me": 2}}
    ) == {"diarizationOutputBucket": "b", "alreadyCamel": 1, "nested": {"keep_me": 2}}
    assert snake_to_camel_keys("not a dict") == "not a dict"


# ---------------------------------------------------------------------------
# list_segments
# ---------------------------------------------------------------------------


def _lane_page(items: list[dict], next_cursor: str | None) -> dict:
    return {
        "data": {
            "groups": [],
            "segments": {
                "namespace": "audio.transcript",
                "items": items,
                "pagination": {"nextCursor": next_cursor},
            },
        }
    }


def test_list_segments_follows_the_cursor() -> None:
    row = {"timeRange": {"start_time": {"value": 1, "rate": 1}}, "payload": {"label": "hi"}}
    fake = MagicMock()
    fake.get.side_effect = [
        _make_response(200, _lane_page([row], "c1")),
        _make_response(200, _lane_page([row, row], None)),
    ]
    rows = _accessor(fake).list_segments("a1", "audio.transcript", page_size=2)
    assert len(rows) == 3
    first, second = (call.args[0] for call in fake.get.call_args_list)
    assert first.startswith("https://asset-service.internal/v1/assets/a1/segments?")
    assert "namespace=audio.transcript" in first and "alias=production" in first
    assert "cursor=c1" in second


def test_list_segments_can_read_a_range_and_a_pending_version() -> None:
    """A live lane is read by range (live-source-read-efficiency); the parameters ride
    the query string in the server's names."""
    fake = MagicMock()
    fake.get.return_value = _make_response(200, _lane_page([], None))
    _accessor(fake).list_segments(
        "a1", "audio.transcript", from_ms=3_600_000, to_ms=3_660_000, pending=7
    )
    url = fake.get.call_args.args[0]
    assert "fromMs=3600000" in url and "toMs=3660000" in url and "pending=7" in url


def test_list_segments_absent_lane_is_empty() -> None:
    fake = MagicMock()
    fake.get.return_value = _make_response(404, {})
    assert _accessor(fake).list_segments("a1", "audio.transcript") == []


def test_list_segments_other_failures_raise() -> None:
    fake = MagicMock()
    fake.get.return_value = _make_response(500, {})
    with pytest.raises(RuntimeError, match="status 500"):
        _accessor(fake).list_segments("a1", "audio.transcript")


def test_list_segments_can_pin_a_version_instead_of_an_alias() -> None:
    fake = MagicMock()
    fake.get.return_value = _make_response(200, _lane_page([], None))
    _accessor(fake).list_segments("a1", "reframe.crop.9x16", version=4)
    url = fake.get.call_args.args[0]
    assert "version=4" in url and "alias=" not in url


def test_list_segments_refuses_a_non_positive_version() -> None:
    with pytest.raises(ValueError, match="positive"):
        _accessor(MagicMock()).list_segments("a1", "reframe.crop.9x16", version=0)


# ---------------------------------------------------------------------------
# list_segment_versions
# ---------------------------------------------------------------------------


def _history_page(items: list[dict], next_cursor: str | None) -> dict:
    return {
        "data": {
            "namespace": "audio.transcript",
            "items": items,
            "pagination": {"nextCursor": next_cursor},
        }
    }


def test_list_segment_versions_follows_the_cursor() -> None:
    item = {"version": 3, "kind": "append", "range": {"fromMs": 0, "toMs": 60_000}}
    fake = MagicMock()
    fake.get.side_effect = [
        _make_response(200, _history_page([item], "c1")),
        _make_response(200, _history_page([item, item], None)),
    ]
    items = _accessor(fake).list_segment_versions("a1", "audio.transcript", appends=True)
    assert len(items) == 3
    first, second = (call.args[0] for call in fake.get.call_args_list)
    assert first.startswith("https://asset-service.internal/v1/assets/a1/segments/versions?")
    assert "namespace=audio.transcript" in first and "appends=true" in first
    assert "cursor=c1" in second


def test_list_segment_versions_reads_the_edits_by_default() -> None:
    fake = MagicMock()
    fake.get.return_value = _make_response(200, _history_page([], None))
    _accessor(fake).list_segment_versions("a1", "audio.transcript")
    assert "appends=" not in fake.get.call_args.args[0]


def test_list_segment_versions_absent_lane_is_empty() -> None:
    fake = MagicMock()
    fake.get.return_value = _make_response(404, {})
    assert _accessor(fake).list_segment_versions("a1", "audio.transcript") == []


def test_list_segment_versions_other_failures_raise() -> None:
    fake = MagicMock()
    fake.get.return_value = _make_response(503, {})
    with pytest.raises(RuntimeError, match="status 503"):
        _accessor(fake).list_segment_versions("a1", "audio.transcript")


def test_list_segment_versions_bounds_a_runaway_cursor() -> None:
    fake = MagicMock()
    fake.get.return_value = _make_response(200, _history_page([], "again"))
    with pytest.raises(RuntimeError, match="exceeds 3 pages"):
        _accessor(fake).list_segment_versions("a1", "audio.transcript", max_pages=3)
