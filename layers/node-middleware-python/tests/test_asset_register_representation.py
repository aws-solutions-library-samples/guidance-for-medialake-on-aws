"""Tests for:meth:`AssetAccessor.register_representation` —.

Verifies that ``AssetAccessor.register_representation(asset_id, ...)``
calls ``POST /v1/assets/{asset_id}/representations`` on the Asset Service
with a camelCase request body and returns a snake_case dict unpacked from
the ``data`` envelope.

Wire contract confirmed from:
  - ``backend/src/assets/api/routes/register_representation.py``
  - ``backend/src/assets/domain/representation_request.py``
    (``RegisterRepresentationRequest`` extends ``BaseRequest`` with
    ``alias_generator=to_camel``, so ``derived_from`` → ``derivedFrom``,
    ``produced_by`` → ``producedBy``)

Response body from the route (status 201)::

    {
        "data": {
            "assetId": "<asset_id>",
            "representationId": "<rep_id>",
            "components": [{"componentId": "<comp_id>", "kind": "video", "format": "mp4"}],
        },
        "meta": {"requestId": "<correlation_id>"}
    }
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from node_middleware.assets import AssetAccessor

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


# Real wire shape returned by the Asset Service (status 201).
_WIRE_RESPONSE = {
    "data": {
        "assetId": "a1",
        "representationId": "rep-proxy",
        "components": [{"componentId": "comp-1", "kind": "video", "format": "mp4"}],
    },
    "meta": {"requestId": "req-xyz"},
}


# ---------------------------------------------------------------------------
# Happy path — the main contract
# ---------------------------------------------------------------------------


def test_register_representation_returns_snake_case_dict() -> None:
    """register_representation unwraps the data envelope and returns snake_case keys."""
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(201, _WIRE_RESPONSE)

    result = _accessor(fake_http).register_representation(
        "a1",
        purposes=["editing_proxy"],
        structure="single_file",
        technical={"codec": "h264"},
        derived_from={"representationId": "rep-original"},
        components=[],
    )

    assert result["asset_id"] == "a1"
    assert result["representation_id"] == "rep-proxy"
    assert "purposes" in result


def test_register_representation_posts_to_correct_endpoint() -> None:
    """Verifies POST goes to /v1/assets/{asset_id}/representations."""
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(201, _WIRE_RESPONSE)

    _accessor(fake_http).register_representation(
        "a1",
        purposes=["editing_proxy"],
        structure="single_file",
        technical={},
        derived_from={"representationId": "rep-original"},
        components=[],
    )

    call_args = fake_http.post.call_args
    assert call_args[0][0] == "https://asset-service.internal/v1/assets/a1/representations"


def test_register_representation_sends_camel_case_body() -> None:
    """Request body uses camelCase keys (derivedFrom, producedBy)."""
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(201, _WIRE_RESPONSE)

    derived = {"representationId": "rep-original"}
    produced_by = {"kind": "node_run", "nodeRunId": "run-42"}

    _accessor(fake_http).register_representation(
        "a1",
        purposes=["editing_proxy"],
        structure="single_file",
        technical={"codec": "h264"},
        derived_from=derived,
        components=[{"kind": "video", "locations": []}],
        produced_by=produced_by,
    )

    _, kwargs = fake_http.post.call_args
    body = kwargs["json"]

    # camelCase keys required by the Asset Service
    assert "derivedFrom" in body
    assert body["derivedFrom"] == derived
    assert "producedBy" in body
    assert body["producedBy"] == produced_by
    # plain keys stay as-is
    assert body["purposes"] == ["editing_proxy"]
    assert body["structure"] == "single_file"
    assert body["technical"] == {"codec": "h264"}
    assert body["components"] == [{"kind": "video", "locations": []}]


def test_register_representation_sends_client_representation_id() -> None:
    """A supplied representation_id is sent as camelCase representationId; omitted → absent."""
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(201, _WIRE_RESPONSE)

    _accessor(fake_http).register_representation(
        "a1",
        purposes=["viewing_proxy"],
        structure="single_file",
        technical={},
        derived_from=None,
        components=[{"kind": "video", "locations": []}],
        representation_id="rep-fixed123",
    )
    body = fake_http.post.call_args.kwargs["json"]
    assert body["representationId"] == "rep-fixed123"

    fake_http.post.reset_mock()
    fake_http.post.return_value = _make_response(201, _WIRE_RESPONSE)
    _accessor(fake_http).register_representation(
        "a1",
        purposes=["viewing_proxy"],
        structure="single_file",
        technical={},
        derived_from=None,
        components=[{"kind": "video", "locations": []}],
    )
    assert "representationId" not in fake_http.post.call_args.kwargs["json"]


def test_register_representation_full_wire_shape() -> None:
    """End-to-end: real wire shape → correct snake_case dict."""
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(
        201,
        {
            "data": {
                "assetId": "asset-abc",
                "representationId": "rep-proxy",
                "components": [
                    {"componentId": "comp-a", "kind": "video", "format": "mp4"},
                    {"componentId": "comp-b", "kind": "audio", "format": "m4a"},
                ],
            },
            "meta": {"requestId": "req-1"},
        },
    )

    result = _accessor(fake_http).register_representation(
        "asset-abc",
        purposes=["editing_proxy"],
        structure="single_file",
        technical={},
        derived_from={"representationId": "rep-source"},
        components=[],
    )

    assert result["asset_id"] == "asset-abc"
    assert result["representation_id"] == "rep-proxy"
    assert result.get("purposes") is not None  # field is present


# ---------------------------------------------------------------------------
# produced_by auto-stamp — the observability attribution path
# ---------------------------------------------------------------------------


def _run_accessor(fake_http: MagicMock, run_id: str = "exec-77") -> AssetAccessor:
    """An accessor that knows its producing pipeline run (like the decorator wires)."""
    return AssetAccessor(
        content_bucket="content-bucket",
        tenant_id="tenant-1",
        http_client=fake_http,
        asset_service_url="https://asset-service.internal",
        pipeline_run_id=run_id,
    )


def test_register_auto_stamps_pipeline_run_id_when_produced_by_omitted() -> None:
    """With a known run and no explicit produced_by, a node_run provenance is synthesised."""
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(201, _WIRE_RESPONSE)

    _run_accessor(fake_http).register_representation(
        "a1",
        purposes=["editing_proxy"],
        structure="single_file",
        technical={},
        derived_from=None,
        components=[],
    )

    body = fake_http.post.call_args.kwargs["json"]
    # snake_case pipeline_run_id — matches the ProducedByIn field name and the
    # asdict() event wire the observability consumer reads.
    assert body["producedBy"] == {"kind": "node_run", "pipeline_run_id": "exec-77"}


def test_register_merges_run_id_into_explicit_produced_by() -> None:
    """An explicit produced_by is preserved and the run id is added if missing."""
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(201, _WIRE_RESPONSE)

    _run_accessor(fake_http).register_representation(
        "a1",
        purposes=["editing_proxy"],
        structure="single_file",
        technical={},
        derived_from=None,
        components=[],
        produced_by={"kind": "node_run", "node_run_id": "nr-9"},
    )

    body = fake_http.post.call_args.kwargs["json"]
    assert body["producedBy"]["pipeline_run_id"] == "exec-77"
    assert body["producedBy"]["node_run_id"] == "nr-9"


def test_register_no_run_id_leaves_produced_by_absent() -> None:
    """No accessor run id and no explicit produced_by → producedBy stays absent (back-compat)."""
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(201, _WIRE_RESPONSE)

    _accessor(fake_http).register_representation(
        "a1",
        purposes=["master"],
        structure="single_file",
        technical={},
        derived_from=None,
        components=[],
    )

    assert "producedBy" not in fake_http.post.call_args.kwargs["json"]


# ---------------------------------------------------------------------------
# derived_from=None is omitted from body
# ---------------------------------------------------------------------------


def test_register_representation_omits_derived_from_when_none() -> None:
    """When derived_from is None, derivedFrom is not sent in the body."""
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(201, _WIRE_RESPONSE)

    _accessor(fake_http).register_representation(
        "a1",
        purposes=["master"],
        structure="single_file",
        technical={},
        derived_from=None,
        components=[],
    )

    _, kwargs = fake_http.post.call_args
    body = kwargs["json"]
    assert "derivedFrom" not in body


# ---------------------------------------------------------------------------
# Guard rails: no http_client / no asset_service_url
# ---------------------------------------------------------------------------


def test_register_representation_without_http_client_raises() -> None:
    """Missing http_client → RuntimeError with 'http_client' in message."""
    accessor = AssetAccessor(
        content_bucket="content-bucket",
        tenant_id="tenant-1",
    )
    with pytest.raises(RuntimeError, match="http_client"):
        accessor.register_representation(
            "a1",
            purposes=["editing_proxy"],
            structure="single_file",
            technical={},
            derived_from=None,
            components=[],
        )


def test_register_representation_without_asset_service_url_raises() -> None:
    """Missing asset_service_url → RuntimeError with 'asset_service_url' in message."""
    fake_http = MagicMock()
    accessor = AssetAccessor(
        content_bucket="content-bucket",
        tenant_id="tenant-1",
        http_client=fake_http,
        # no asset_service_url
    )
    with pytest.raises(RuntimeError, match="asset_service_url"):
        accessor.register_representation(
            "a1",
            purposes=["editing_proxy"],
            structure="single_file",
            technical={},
            derived_from=None,
            components=[],
        )


# ---------------------------------------------------------------------------
# Regression: existing S3 helpers still work
# ---------------------------------------------------------------------------


def test_existing_asset_uri_unaffected_by_register_representation() -> None:
    """Adding register_representation must not break existing asset_uri helper."""
    accessor = AssetAccessor(
        content_bucket="my-bucket",
        tenant_id="t1",
    )
    assert accessor.asset_uri("a1") == "s3://my-bucket/tenants/t1/assets/a1"


def test_register_representation_sends_size_bytes() -> None:
    """``size_bytes`` reaches the Asset Service as ``sizeBytes``.

    Regression: this accessor had no size parameter and never put ``sizeBytes``
    in the body, so every pipeline-produced representation was written with
    ``size_bytes = None`` — the Asset Service field is optional and nothing
    computes it. The encoders already HeadObject their output and knew the
    number; it had nowhere to go. Only ``source_original`` had a size, because
    the connector-ingest path builds its own body and always sent one.
    """
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(201, _WIRE_RESPONSE)

    _accessor(fake_http).register_representation(
        "a1",
        purposes=["viewing_proxy"],
        structure="single_file",
        technical={"file_size_bytes": 368798894},
        derived_from=None,
        components=[{"kind": "video", "locations": []}],
        size_bytes=368798894,
    )

    body = fake_http.post.call_args.kwargs["json"]
    # camelCase: RegisterRepresentationRequest extends BaseRequest, whose
    # alias_generator=to_camel maps sizeBytes -> size_bytes.
    assert body["sizeBytes"] == 368798894


def test_register_representation_omits_size_bytes_when_none() -> None:
    """No size known means the key is absent, not a zero.

    ``extra="forbid"`` on the request model makes a stray key a 422, and a zero
    would be a lie that gets summed into the asset's storage total.
    """
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(201, _WIRE_RESPONSE)

    _accessor(fake_http).register_representation(
        "a1",
        purposes=["viewing_proxy"],
        structure="single_file",
        technical={},
        derived_from=None,
        components=[{"kind": "video", "locations": []}],
    )

    body = fake_http.post.call_args.kwargs["json"]
    assert "sizeBytes" not in body


def test_register_representation_sends_zero_size_bytes() -> None:
    """A genuine zero-byte object is still a known size and must be sent."""
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(201, _WIRE_RESPONSE)

    _accessor(fake_http).register_representation(
        "a1",
        purposes=["viewing_proxy"],
        structure="single_file",
        technical={},
        derived_from=None,
        components=[{"kind": "video", "locations": []}],
        size_bytes=0,
    )

    body = fake_http.post.call_args.kwargs["json"]
    assert body["sizeBytes"] == 0


# ---------------------------------------------------------------------------
# A rejected registration must RAISE, not report success
# ---------------------------------------------------------------------------
#
# `HttpClient` does not raise on 4xx, and this method was the only one here
# without a status guard (update_metadata, reclassify_representation and get_asset
# all have one). On a 400 the envelope carries no `data`, so `representationId`
# came back None while `purposes` fell back to the REQUESTED list — a result
# indistinguishable from a registration that worked.
#
# `representation-register` then logged DERIVE_COMPLETED with the purposes it had
# asked for and the pipeline went green. Every thumbnail-ladder registration was
# rejected with 400 "'image_set' is not a valid RepresentationStructure" and
# reported as success: the image pipeline showed 8/8 steps succeeded while creating
# only `source/original` and `proxy/viewing`.


@pytest.mark.parametrize("status", [400, 403, 404, 409, 422, 500, 503])
def test_register_representation_raises_on_non_2xx(status: int) -> None:
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(
        status,
        {"success": False, "error": {"code": "BAD_REQUEST", "message": "boom"}},
    )

    with pytest.raises(RuntimeError, match="Representation registration failed"):
        _accessor(fake_http).register_representation(
            "a1",
            purposes=["still/thumbnail"],
            structure="image_set",
            technical={},
            derived_from=None,
            components=[{"role": "variant.400", "kind": "image"}],
        )


def test_the_rejection_message_names_what_was_attempted_and_why() -> None:
    """A failure that does not say which purposes/structure were refused, or what
    the service objected to, sends the reader back to the logs of two services."""
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(
        400,
        {
            "success": False,
            "error": {
                "code": "BAD_REQUEST",
                "message": "'image_set' is not a valid RepresentationStructure",
            },
        },
    )

    with pytest.raises(RuntimeError) as excinfo:
        _accessor(fake_http).register_representation(
            "a1",
            purposes=["still/thumbnail"],
            structure="image_set",
            technical={},
            derived_from=None,
            components=[{"role": "variant.400", "kind": "image"}],
        )

    message = str(excinfo.value)
    assert "400" in message
    assert "still/thumbnail" in message
    assert "image_set" in message
    assert "not a valid RepresentationStructure" in message


def test_register_representation_raises_when_2xx_carries_no_representation_id() -> None:
    """A 2xx with no id would otherwise flow a None id into lineage and output."""
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(201, {"data": {"assetId": "a1"}})

    with pytest.raises(RuntimeError, match="without a representationId"):
        _accessor(fake_http).register_representation(
            "a1",
            purposes=["proxy/viewing"],
            structure="single_file",
            technical={},
            derived_from=None,
            components=[{"kind": "image"}],
        )


def test_a_failed_registration_is_not_recorded_as_lineage() -> None:
    """`registered_representations` feeds NodeRunCompleted.generated[] — a rejected
    registration must not appear there as something this run produced."""
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(
        400, {"success": False, "error": {"message": "nope"}}
    )
    accessor = _accessor(fake_http)

    with pytest.raises(RuntimeError):
        accessor.register_representation(
            "a1",
            purposes=["still/thumbnail"],
            structure="image_set",
            technical={},
            derived_from=None,
            components=[{"role": "variant.400", "kind": "image"}],
        )

    assert accessor.registered_representations == []


# ---------------------------------------------------------------------------
# Pending tag is cleared on success (story B-8)
# ---------------------------------------------------------------------------


def _accessor_with_s3(fake_http: MagicMock, fake_s3: MagicMock) -> AssetAccessor:
    from medialake_node_core.locations import StorageRoots

    return AssetAccessor(
        content_bucket="content-bucket",
        tenant_id="tenant-1",
        http_client=fake_http,
        asset_service_url="https://asset-service.internal",
        s3_client=fake_s3,
        storage_roots=StorageRoots(
            buckets={"managed:derived": "derived", "managed:pipeline-data": "content-bucket"}
        ),
    )


def test_a_successful_registration_clears_the_pending_tag_on_each_managed_location() -> None:
    """The bytes are referenced now; the bucket lifecycle must not reap them."""
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(201, _WIRE_RESPONSE)
    fake_s3 = MagicMock()
    fake_s3.get_object_tagging.return_value = {
        "TagSet": [{"Key": "medialake:pending", "Value": "true"}]
    }

    _accessor_with_s3(fake_http, fake_s3).register_representation(
        "a1",
        purposes=["analysis/speech"],
        structure="single_file",
        technical={},
        derived_from=None,
        components=[
            {"kind": "audio", "locations": [{"rootId": "managed:derived", "key": "t/a/x.wav"}]},
            # A connector's root is not one the node knows the bucket of: nothing to clear.
            {"kind": "audio", "locations": [{"rootId": "conn-1", "key": "x.wav"}]},
        ],
    )

    fake_s3.get_object_tagging.assert_called_once_with(Bucket="derived", Key="t/a/x.wav")
    fake_s3.delete_object_tagging.assert_called_once_with(Bucket="derived", Key="t/a/x.wav")


def test_a_tagging_failure_never_fails_a_registration_that_succeeded() -> None:
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(201, _WIRE_RESPONSE)
    fake_s3 = MagicMock()
    fake_s3.get_object_tagging.side_effect = RuntimeError("AccessDenied")

    result = _accessor_with_s3(fake_http, fake_s3).register_representation(
        "a1",
        purposes=["analysis/speech"],
        structure="single_file",
        technical={},
        derived_from=None,
        components=[
            {"kind": "audio", "locations": [{"rootId": "managed:derived", "key": "t/a/x.wav"}]}
        ],
    )

    assert result["representation_id"] == "rep-proxy"


def test_a_failed_registration_leaves_the_pending_tag_alone() -> None:
    """Unregistered bytes MUST stay pending — that is what gets them swept."""
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(400, {"data": None, "error": {"message": "no"}})
    fake_s3 = MagicMock()

    with pytest.raises(RuntimeError):
        _accessor_with_s3(fake_http, fake_s3).register_representation(
            "a1",
            purposes=["analysis/speech"],
            structure="single_file",
            technical={},
            derived_from=None,
            components=[
                {"kind": "audio", "locations": [{"rootId": "managed:derived", "key": "t/a/x.wav"}]}
            ],
        )

    fake_s3.get_object_tagging.assert_not_called()
    fake_s3.delete_object_tagging.assert_not_called()


def test_a_folder_location_is_not_tagged(caplog) -> None:
    """s3-copy prefix mode registers a frame_sequence component at a prefix. A prefix is
    not an object: GetObjectTagging answers NoSuchKey, and strict clearing then failed a
    registration that had succeeded."""
    import logging

    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(201, _WIRE_RESPONSE)
    fake_s3 = MagicMock()
    fake_s3.get_object_tagging.side_effect = RuntimeError("NoSuchKey")

    with caplog.at_level(logging.WARNING):
        result = _accessor_with_s3(fake_http, fake_s3).register_representation(
            "a1",
            purposes=["analysis/frames"],
            structure="frame_sequence",
            technical={},
            derived_from=None,
            components=[
                {
                    "kind": "frame_sequence",
                    "locations": [{"rootId": "managed:derived", "key": "t/a/frames/"}],
                }
            ],
            require_pending_tag_clear=True,
        )

    assert result["representation_id"] == "rep-proxy"
    fake_s3.get_object_tagging.assert_not_called()
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_strict_pending_tag_clear_raises_retryable_after_success() -> None:
    """Managed outputs cannot report success while lifecycle can still delete them."""
    from medialake_node_core.errors import NodeTransientError

    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(
        200,
        {
            "data": {
                "assetId": "a1",
                "representationId": "rep-fixed",
                "versionId": "v3",
                "created": False,
            }
        },
    )
    fake_s3 = MagicMock()
    fake_s3.get_object_tagging.side_effect = RuntimeError("AccessDenied")
    accessor = _accessor_with_s3(fake_http, fake_s3)

    with pytest.raises(NodeTransientError, match="still lifecycle-pending"):
        accessor.register_representation(
            "a1",
            purposes=["text/transcript"],
            structure="single_file",
            technical={},
            derived_from={"representationId": "rep-speech", "versionId": "v2"},
            components=[
                {
                    "kind": "text",
                    "locations": [{"rootId": "managed:derived", "key": "t/a/transcript.json"}],
                }
            ],
            representation_id="rep-fixed",
            require_pending_tag_clear=True,
        )

    assert accessor.registered_representations == [
        {"kind": "representation", "id": "rep-fixed", "asset_id": "a1"}
    ]
    fake_http.post.assert_called_once()


def test_strict_pending_tag_clear_does_not_fail_connector_locations() -> None:
    """Strict durability applies only to managed copies owned by the node."""
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(201, _WIRE_RESPONSE)
    fake_s3 = MagicMock()
    fake_s3.get_object_tagging.side_effect = RuntimeError("AccessDenied")

    result = _accessor_with_s3(fake_http, fake_s3).register_representation(
        "a1",
        purposes=["source/original"],
        structure="single_file",
        technical={},
        derived_from=None,
        components=[
            {
                "kind": "video",
                "locations": [{"rootId": "conn-1", "key": "source/video.mp4"}],
            }
        ],
        require_pending_tag_clear=True,
    )

    assert result["representation_id"] == "rep-proxy"


def test_default_pending_tag_clear_remains_best_effort() -> None:
    """The strict durability contract is opt-in for backwards compatibility."""
    fake_http = MagicMock()
    fake_http.post.return_value = _make_response(201, _WIRE_RESPONSE)
    fake_s3 = MagicMock()
    fake_s3.get_object_tagging.side_effect = RuntimeError("AccessDenied")

    result = _accessor_with_s3(fake_http, fake_s3).register_representation(
        "a1",
        purposes=["analysis/speech"],
        structure="single_file",
        technical={},
        derived_from=None,
        components=[
            {"kind": "audio", "locations": [{"rootId": "managed:derived", "key": "t/a/x.wav"}]}
        ],
    )

    assert result["representation_id"] == "rep-proxy"


class TestSourceVersion:
    """A derivative records its source version."""

    def test_derived_from_the_pinned_rep_gets_its_version(self) -> None:
        fake_http = MagicMock()
        fake_http.post.return_value = _make_response(201, _WIRE_RESPONSE)
        accessor = _accessor(fake_http)
        accessor.source_pin = {"representationId": "rep-original", "versionId": "v3"}

        accessor.register_representation(
            "a1",
            purposes=["proxy/viewing"],
            structure="single_file",
            technical={},
            derived_from={"representationId": "rep-original"},
            components=[],
        )

        body = fake_http.post.call_args.kwargs["json"]
        assert body["derivedFrom"] == {"representationId": "rep-original", "versionId": "v3"}

    def test_another_source_or_an_explicit_version_is_left_alone(self) -> None:
        fake_http = MagicMock()
        fake_http.post.return_value = _make_response(201, _WIRE_RESPONSE)
        accessor = _accessor(fake_http)
        accessor.source_pin = {"representationId": "rep-original", "versionId": "v3"}

        for derived in (
            {"representationId": "rep-other"},
            {"representationId": "rep-original", "versionId": "v1"},
        ):
            accessor.register_representation(
                "a1",
                purposes=["proxy/viewing"],
                structure="single_file",
                technical={},
                derived_from=derived,
                components=[],
            )
            assert fake_http.post.call_args.kwargs["json"]["derivedFrom"] == derived

    def test_a_render_overtaken_by_a_newer_source_is_reported_not_raised(self) -> None:
        fake_http = MagicMock()
        fake_http.post.return_value = _make_response(
            409, {"error": {"code": "STALE_SOURCE_VERSION", "message": "newer"}}
        )
        result = _accessor(fake_http).register_representation(
            "a1",
            purposes=["proxy/viewing"],
            structure="single_file",
            technical={},
            derived_from={"representationId": "rep-original", "versionId": "v1"},
            components=[],
        )
        assert result["superseded_by_newer_source"] is True

    def test_any_other_conflict_still_raises(self) -> None:
        fake_http = MagicMock()
        fake_http.post.return_value = _make_response(409, {"error": {"code": "OTHER"}})
        with pytest.raises(RuntimeError):
            _accessor(fake_http).register_representation(
                "a1",
                purposes=["proxy/viewing"],
                structure="single_file",
                technical={},
                derived_from=None,
                components=[],
            )


def test_the_accessor_names_objects_by_managed_root_and_key() -> None:
    from medialake_node_core.locations import StorageRoots, UnknownStorageBucketError

    accessor = AssetAccessor(
        content_bucket="data",
        tenant_id="t1",
        storage_roots=StorageRoots(
            buckets={"managed:derived": "derived", "managed:pipeline-data": "data"}
        ),
    )
    assert accessor.location("s3://derived/tenant/t1/a/p.mp4") == {
        "rootId": "managed:derived",
        "key": "tenant/t1/a/p.mp4",
    }
    assert accessor.location("s3://data/executions/t1/p/e/f/", version_id="v1") == {
        "rootId": "managed:pipeline-data",
        "key": "executions/t1/p/e/f/",
        "versionId": "v1",
    }
    import pytest

    with pytest.raises(UnknownStorageBucketError):
        accessor.location("s3://somebody-elses-bucket/k.mp4")
    with pytest.raises(ValueError):
        accessor.location("https://cdn/x.mp4")


def test_roots_come_from_the_node_context_or_its_environment(monkeypatch) -> None:
    from medialake_node_core.locations import StorageRoots

    monkeypatch.setenv("DERIVED_BUCKET", "env-derived")
    monkeypatch.setenv("MEDIA_ASSETS_BUCKET", "env-media")
    monkeypatch.delenv("PIPELINE_DATA_BUCKET", raising=False)
    monkeypatch.delenv("DATA_BUCKET", raising=False)
    roots = StorageRoots.from_environment(data_bucket="ctx-data")
    assert roots.buckets == {
        "managed:derived": "env-derived",
        "managed:pipeline-data": "ctx-data",
        "managed:media-assets": "env-media",
    }
    assert (
        StorageRoots.from_environment(derived_bucket="ctx-derived").buckets["managed:derived"]
        == "ctx-derived"
    )
    assert roots.uri_of({"rootId": "managed:derived", "key": "a b/c"}) == "s3://env-derived/a b/c"
    assert roots.uri_of({"rootId": "conn-1", "key": "k"}) is None


def test_derived_location_names_the_derived_root() -> None:
    from medialake_node_core.locations import derived_location

    assert derived_location("s3://any-derived/tenant/t1/a/r/x.wav") == {
        "rootId": "managed:derived",
        "key": "tenant/t1/a/r/x.wav",
    }
    assert derived_location("s3://d/tenant/t1/x", bucket="d")["key"] == "tenant/t1/x"
    import pytest
    from medialake_node_core.locations import UnknownStorageBucketError

    with pytest.raises(UnknownStorageBucketError):
        derived_location("s3://other/tenant/t1/x", bucket="d")
