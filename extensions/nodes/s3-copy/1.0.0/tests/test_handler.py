"""Unit tests for the s3-copy node handler (1.1.0 — object + prefix modes).

The s3-copy node copies an upstream S3 object (the MediaConvert transcode
output that lands in the connector bucket) into the managed Derived bucket and
emits a ready-to-register managed component for the downstream
``representation-register`` (derive) node. 1.1.0 adds prefix mode: every
object under the source prefix is copied with relative keys preserved and the
synthesized components are VTT-first.

Covers:
- Derived key computation (tenant-first, identity-addressed).
- Server-side copy with the correct source / destination / ContentType.
- The ``copied`` output shape (uri/bucket/key/origin=managed + components).
- ``technical`` passthrough so the derive node can reference it.
- Generated representation id when ``representationId`` is absent.
- Missing ``sourceUri`` raises.
- Prefix mode: relative-key preservation, per-extension Content-Types,
  VTT-first component synthesis, empty-prefix failure.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest

# Load the handler under a node-version-unique module name: every node ships a
# top-level ``handler`` module and Python caches that name in ``sys.modules``,
# so a combined test session would otherwise bind this suite to whichever
# node's handler was imported first (generate-webvtt precedent).
_HANDLER_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "src", "handler.py")
)
_MODULE_NAME = "s3_copy_handler_1_1_0"
_spec = importlib.util.spec_from_file_location(_MODULE_NAME, _HANDLER_PATH)
assert _spec is not None and _spec.loader is not None
_handler_module = importlib.util.module_from_spec(_spec)
sys.modules[_MODULE_NAME] = _handler_module
_spec.loader.exec_module(_handler_module)

MissingSourceError = _handler_module.MissingSourceError
_derived_object_key = _handler_module._derived_object_key
_parse_s3_uri = _handler_module._parse_s3_uri
_parse_s3_prefix = _handler_module._parse_s3_prefix
_content_type_for_key = _handler_module._content_type_for_key
_prefix_components = _handler_module._prefix_components


# ---------------------------------------------------------------------------
# Test fixtures / fakes
# ---------------------------------------------------------------------------


@dataclass
class FakeS3Helpers:
    """Fake S3 helpers — exposes a Mock ``client`` recording copies."""

    client: Any = field(default_factory=MagicMock)


@dataclass
class FakeNodeContext:
    """Fake NodeContext for testing the s3-copy node."""

    pipeline_id: str = "pipe-def456"
    execution_id: str = "exec-ghi789"
    correlation_id: str = "corr-jkl012"
    tenant_id: str = "t-abc123"
    node_id: str = "aws/s3-copy"
    instance_id: str = "n_s3copy"
    version: str = "1.0.0"
    retry_attempt: int = 0
    parent_pipeline_id: str | None = None
    parent_execution_id: str | None = None
    config: dict = field(default_factory=dict)
    assets: Any = None
    s3: Any = None
    time: Any = None
    events: Any = None
    http: Any = None
    logger: Any = None
    data_bucket: str = "mlake-dev-pipeline-data"
    derived_bucket: str = "mlake-dev-derived"
    execution_prefix: str = "executions/t-abc123/pipe-def456/exec-ghi789/"


@dataclass
class FakeNodeInput:
    """Fake NodeInput for testing."""

    data: dict = field(default_factory=dict)
    source_instance_id: str = "n_finalize"
    source_handle: str = ""
    artifacts: dict = field(default_factory=dict)


def _call(ctx: FakeNodeContext, inputs: FakeNodeInput):
    """Invoke the decorated handler's inner function directly."""
    return _handler_module.handler.__wrapped__(ctx, inputs)


# ---------------------------------------------------------------------------
# Tests: helpers
# ---------------------------------------------------------------------------


class TestParseS3Uri:
    def test_parses_bucket_and_key(self):
        bucket, key = _parse_s3_uri("s3://my-bucket/path/to/proxy.mp4")
        assert bucket == "my-bucket"
        assert key == "path/to/proxy.mp4"

    def test_invalid_uri_raises(self):
        with pytest.raises(ValueError):
            _parse_s3_uri("not-an-s3-uri")


class TestDerivedObjectKey:
    """The Derived key is tenant-first + identity-addressed (mirrors KeyLayouts)."""

    def test_key_is_tenant_first_and_identity_addressed(self):
        key = _derived_object_key("t1", "asset-9", "rep-abc", version=1)
        assert key == "tenant/t1/assets/asset-9/representations/rep-abc/v1/proxy.mp4"
        assert key.startswith("tenant/t1/")

    def test_filename_is_configurable(self):
        key = _derived_object_key("t1", "asset-9", "rep-abc", filename="stem.mp4")
        assert key == "tenant/t1/assets/asset-9/representations/rep-abc/v1/stem.mp4"


# ---------------------------------------------------------------------------
# Tests: handler — copy + emit
# ---------------------------------------------------------------------------


class TestS3CopyHandler:
    def test_computes_derived_key_with_explicit_rep_id(self):
        """Derived key uses the provided representationId at v1."""
        ctx = FakeNodeContext(
            s3=FakeS3Helpers(),
            logger=MagicMock(),
            config={
                "assetId": "asset-xyz",
                "sourceUri": "s3://mlake-dev-pipeline-data/exec/out/proxy.mp4",
                "destinationPlane": "managed",
                "representationId": "rep-fixed",
                "contentType": "video/mp4",
            },
        )
        result = _call(ctx, FakeNodeInput())

        copied = result.data["copied"]
        assert copied["bucket"] == "mlake-dev-derived"
        assert (
            copied["key"]
            == "tenant/t-abc123/assets/asset-xyz/representations/rep-fixed/v1/proxy.mp4"
        )
        assert copied["uri"] == f"s3://mlake-dev-derived/{copied['key']}"

    def test_calls_client_copy_with_correct_args(self):
        """The boto3 managed copy is called src(bucket,key) → dst(derived,key)."""
        s3 = FakeS3Helpers()
        ctx = FakeNodeContext(
            s3=s3,
            logger=MagicMock(),
            config={
                "assetId": "asset-xyz",
                "sourceUri": "s3://connector-bkt/some/where/proxy.mp4",
                "representationId": "rep-fixed",
                "contentType": "video/mp4",
            },
        )
        result = _call(ctx, FakeNodeInput())
        dst_key = result.data["copied"]["key"]

        s3.client.copy.assert_called_once_with(
            {"Bucket": "connector-bkt", "Key": "some/where/proxy.mp4"},
            "mlake-dev-derived",
            dst_key,
            ExtraArgs={"ContentType": "video/mp4"},
        )

    def test_emits_managed_component(self):
        """The ``copied`` output carries a ready-to-register managed component."""
        ctx = FakeNodeContext(
            s3=FakeS3Helpers(),
            logger=MagicMock(),
            config={
                "assetId": "asset-xyz",
                "sourceUri": "s3://connector-bkt/proxy.mp4",
                "representationId": "rep-fixed",
            },
        )
        result = _call(ctx, FakeNodeInput())
        copied = result.data["copied"]

        assert copied["origin"] == "managed"
        components = copied["components"]
        assert len(components) == 1
        comp = components[0]
        assert comp["kind"] == "video"
        assert comp["format"] == "mp4"
        # Root-addressed (1.2.1): the Derived root and the copy's key.
        assert comp["locations"] == [{"rootId": "managed:derived", "key": copied["key"]}]

    def test_default_content_type_is_video_mp4(self):
        """When contentType is omitted, defaults to video/mp4."""
        s3 = FakeS3Helpers()
        ctx = FakeNodeContext(
            s3=s3,
            logger=MagicMock(),
            config={
                "assetId": "asset-xyz",
                "sourceUri": "s3://connector-bkt/proxy.mp4",
                "representationId": "rep-fixed",
            },
        )
        _call(ctx, FakeNodeInput())
        _, kwargs = s3.client.copy.call_args
        assert kwargs["ExtraArgs"] == {"ContentType": "video/mp4"}

    def test_generates_rep_id_when_absent(self):
        """When representationId is absent, a rep id is generated and used in the key."""
        ctx = FakeNodeContext(
            s3=FakeS3Helpers(),
            logger=MagicMock(),
            config={
                "assetId": "asset-xyz",
                "sourceUri": "s3://connector-bkt/proxy.mp4",
            },
        )
        result = _call(ctx, FakeNodeInput())
        key = result.data["copied"]["key"]
        # tenant/.../representations/<rep>/v1/proxy.mp4 — rep segment is non-empty
        rep_segment = key.split("/representations/")[1].split("/")[0]
        assert rep_segment
        assert rep_segment != "None"

    def test_passes_technical_through_for_derive_node(self):
        """Upstream ``technical`` is forwarded at the top level for the derive node."""
        ctx = FakeNodeContext(
            s3=FakeS3Helpers(),
            logger=MagicMock(),
            config={
                "assetId": "asset-xyz",
                "sourceUri": "s3://connector-bkt/proxy.mp4",
                "representationId": "rep-fixed",
            },
        )
        inputs = FakeNodeInput(
            data={
                "output_location": {
                    "uri": "s3://connector-bkt/proxy.mp4",
                    "bucket": "connector-bkt",
                    "key": "proxy.mp4",
                },
                "technical": {"codec": "H264", "duration_seconds": 12.0},
            }
        )
        result = _call(ctx, inputs)
        assert result.data["technical"] == {"codec": "H264", "duration_seconds": 12.0}

    def test_forwards_asset_id_for_derive_node(self):
        """The resolved asset_id is forwarded at the top level for the derive node."""
        ctx = FakeNodeContext(
            s3=FakeS3Helpers(),
            logger=MagicMock(),
            config={
                "assetId": "asset-xyz",
                "sourceUri": "s3://connector-bkt/proxy.mp4",
                "representationId": "rep-fixed",
            },
        )
        result = _call(ctx, FakeNodeInput())
        assert result.data["asset_id"] == "asset-xyz"

    def test_missing_source_uri_raises(self):
        """Missing sourceUri raises MissingSourceError (no copy attempted)."""
        s3 = FakeS3Helpers()
        ctx = FakeNodeContext(
            s3=s3,
            logger=MagicMock(),
            config={"assetId": "asset-xyz"},
        )
        with pytest.raises(MissingSourceError):
            _call(ctx, FakeNodeInput())
        s3.client.copy.assert_not_called()

    def test_missing_asset_id_raises(self):
        """Missing assetId raises (needed for the derived key)."""
        ctx = FakeNodeContext(
            s3=FakeS3Helpers(),
            logger=MagicMock(),
            config={"sourceUri": "s3://b/k.mp4"},
        )
        with pytest.raises(ValueError):
            _call(ctx, FakeNodeInput())

    def test_missing_derived_bucket_raises(self):
        """When the Derived bucket is not configured, raises a clear error."""
        ctx = FakeNodeContext(
            s3=FakeS3Helpers(),
            logger=MagicMock(),
            derived_bucket="",
            config={
                "assetId": "asset-xyz",
                "sourceUri": "s3://connector-bkt/proxy.mp4",
                "representationId": "rep-fixed",
            },
        )
        with pytest.raises(ValueError, match="DERIVED_BUCKET"):
            _call(ctx, FakeNodeInput())

    def test_resolves_source_uri_from_node_output_ref(self):
        """A {{nodes.*.output.*}} sourceUri resolves from the immediate upstream output."""
        s3 = FakeS3Helpers()
        ctx = FakeNodeContext(
            s3=s3,
            logger=MagicMock(),
            config={
                "assetId": "asset-xyz",
                "sourceUri": "{{nodes.n_finalize.output.output_location.uri}}",
                "representationId": "rep-fixed",
            },
        )
        inputs = FakeNodeInput(
            data={
                "output_location": {
                    "uri": "s3://connector-bkt/deep/proxy.mp4",
                    "bucket": "connector-bkt",
                    "key": "deep/proxy.mp4",
                }
            }
        )
        _call(ctx, inputs)
        s3.client.copy.assert_called_once()
        args, _ = s3.client.copy.call_args
        assert args[0] == {"Bucket": "connector-bkt", "Key": "deep/proxy.mp4"}


# ---------------------------------------------------------------------------
# Tests: 1.1.0 prefix mode
# ---------------------------------------------------------------------------

_SRC_PREFIX = "executions/t-abc123/pipe/exec/n_submit/outputs/01_frames/"


class _FakePaginator:
    """Fake ``list_objects_v2`` paginator yielding the configured listing."""

    def __init__(self, listing: list[str]) -> None:
        self._listing = listing

    def paginate(self, Bucket: str, Prefix: str):  # noqa: N803, ARG002
        # Two pages to exercise pagination handling.
        mid = len(self._listing) // 2
        for chunk in (self._listing[:mid], self._listing[mid:]):
            yield {"Contents": [{"Key": k, "Size": 1000} for k in chunk]}


class _RecordingS3Client:
    """Fake raw boto3 client recording ``copy`` calls + paginated listing."""

    def __init__(self, listing: list[str] | None = None) -> None:
        self.copies: list[dict] = []
        self.listing: list[str] = listing or []

    def get_paginator(self, operation: str):
        assert operation == "list_objects_v2"
        return _FakePaginator(self.listing)

    def copy(self, copy_source: dict, dst_bucket: str, dst_key: str, ExtraArgs=None):  # noqa: N803
        self.copies.append(
            {
                "src_bucket": copy_source["Bucket"],
                "src_key": copy_source["Key"],
                "dst_bucket": dst_bucket,
                "dst_key": dst_key,
                "content_type": (ExtraArgs or {}).get("ContentType"),
            }
        )


@dataclass
class _PrefixFakeS3:
    """Fake S3 helpers exposing only ``client`` — mirrors the real S3Helpers
    surface the handler uses (listing goes through the boto3 paginator)."""

    listing: list[str] = field(default_factory=list)
    client: _RecordingS3Client = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.client is None:
            self.client = _RecordingS3Client(listing=self.listing)


def _prefix_ctx(listing: list[str], config: dict | None = None) -> FakeNodeContext:
    base_config = {
        "assetId": "asset-scrub",
        "sourceUri": f"s3://work-bucket/{_SRC_PREFIX}",
        "copyMode": "prefix",
        "representationId": "rep-scrub01",
    }
    if config:
        base_config.update(config)
    return FakeNodeContext(
        config=base_config,
        s3=_PrefixFakeS3(listing=listing),
        logger=MagicMock(),
    )


class TestHelpers110:
    def test_parse_s3_prefix_normalizes_trailing_slash(self):
        assert _parse_s3_prefix("s3://b/some/prefix") == ("b", "some/prefix/")
        assert _parse_s3_prefix("s3://b/some/prefix/") == ("b", "some/prefix/")

    def test_content_type_inference(self):
        assert _content_type_for_key("a/f.jpg", "x") == "image/jpeg"
        assert _content_type_for_key("a/f.PNG", "x") == "image/png"
        assert _content_type_for_key("a/thumbnails.vtt", "x") == "text/vtt"
        assert _content_type_for_key("a/noext", "x") == "x"
        assert _content_type_for_key("a/f.bin", "x") == "x"


class TestPrefixCopy:
    def test_copies_every_object_preserving_relative_keys(self):
        listing = [
            f"{_SRC_PREFIX}clip_frame_.0000001.jpg",
            f"{_SRC_PREFIX}clip_frame_.0000002.jpg",
            f"{_SRC_PREFIX}thumbnails.vtt",
        ]
        ctx = _prefix_ctx(listing)
        result = _call(ctx, FakeNodeInput(data={"technical": {"durationSeconds": 2}}))

        copies = ctx.s3.client.copies
        assert len(copies) == 3
        dst_base = "tenant/t-abc123/assets/asset-scrub/representations/rep-scrub01/v1/"
        assert {c["dst_key"] for c in copies} == {
            f"{dst_base}clip_frame_.0000001.jpg",
            f"{dst_base}clip_frame_.0000002.jpg",
            f"{dst_base}thumbnails.vtt",
        }
        assert all(c["dst_bucket"] == "mlake-dev-derived" for c in copies)
        # Per-extension Content-Types.
        by_key = {c["dst_key"]: c["content_type"] for c in copies}
        assert by_key[f"{dst_base}thumbnails.vtt"] == "text/vtt"
        assert by_key[f"{dst_base}clip_frame_.0000001.jpg"] == "image/jpeg"

        copied = result.data["copied"]
        assert copied["origin"] == "managed"
        assert copied["key"] == dst_base
        assert copied["object_count"] == 3
        assert result.data["technical"] == {"durationSeconds": 2}
        assert result.data["asset_id"] == "asset-scrub"

    def test_components_are_vtt_first(self):
        listing = [
            f"{_SRC_PREFIX}f1.jpg",
            f"{_SRC_PREFIX}thumbnails.vtt",
        ]
        ctx = _prefix_ctx(listing)
        result = _call(ctx, FakeNodeInput())

        components = result.data["copied"]["components"]
        assert [c["kind"] for c in components] == ["webvtt", "frame_sequence"]
        vtt = components[0]
        assert vtt["format"] == "vtt"
        # ComponentSlot.INDEX, not the VTT track kind. "thumbnails" is not a slot, so
        # the Asset Service rejected every filmstrip registration with 400 — silently,
        # until register_representation started checking the status.
        assert vtt["role"] == "index"
        assert vtt["locations"][0]["key"].endswith("/v1/thumbnails.vtt")
        assert vtt["locations"][0]["rootId"] == "managed:derived"
        frames = components[1]
        assert frames["format"] == "jpeg"
        assert frames["locations"][0] == {
            "rootId": "managed:derived",
            "key": frames["locations"][0]["key"],
        }
        assert frames["locations"][0]["key"].endswith("/v1/")

    def test_components_without_vtt_are_frames_only(self):
        ctx = _prefix_ctx([f"{_SRC_PREFIX}f1.png", f"{_SRC_PREFIX}f2.png"])
        result = _call(ctx, FakeNodeInput())

        components = result.data["copied"]["components"]
        assert [c["kind"] for c in components] == ["frame_sequence"]
        assert components[0]["format"] == "png"

    def test_empty_prefix_raises(self):
        ctx = _prefix_ctx([])
        with pytest.raises(MissingSourceError, match="No objects found"):
            _call(ctx, FakeNodeInput())

    def test_nested_keys_preserved(self):
        """Keys nested below the source prefix keep their sub-paths, so a VTT
        with nested relative cue URLs stays resolvable at the destination."""
        listing = [f"{_SRC_PREFIX}scene1/f1.jpg", f"{_SRC_PREFIX}thumbnails.vtt"]
        ctx = _prefix_ctx(listing)
        _call(ctx, FakeNodeInput())
        dst_keys = {c["dst_key"] for c in ctx.s3.client.copies}
        assert any(k.endswith("/v1/scene1/f1.jpg") for k in dst_keys)

    def test_invalid_copy_mode_raises(self):
        ctx = _prefix_ctx([f"{_SRC_PREFIX}f1.jpg"], config={"copyMode": "bogus"})
        with pytest.raises(ValueError, match="Invalid copyMode"):
            _call(ctx, FakeNodeInput())


# ---------------------------------------------------------------------------
# Tests: 1.2.0 — object-mode shaping (audio stem support)
# ---------------------------------------------------------------------------


def _stem_config(**overrides) -> dict:
    """Config the Default Video Pipeline's stem-copy node uses."""
    cfg = {
        "assetId": "asset-xyz",
        "sourceUri": "s3://mlake-dev-pipeline-data/exec/out/show-101_stem.mp4",
        "destinationPlane": "managed",
        "representationId": "rep-stem",
        "contentType": "audio/mp4",
        "destFilename": "stem.mp4",
        "componentKind": "audio",
        "componentFormat": "mp4",
    }
    cfg.update(overrides)
    return cfg


class TestObjectModeShaping:
    """destFilename / componentKind / componentFormat / technicalRef (1.2.0)."""

    def test_stem_lands_under_its_own_filename(self):
        ctx = FakeNodeContext(s3=FakeS3Helpers(), logger=MagicMock(), config=_stem_config())
        result = _call(ctx, FakeNodeInput())
        copied = result.data["copied"]
        assert copied["key"] == (
            "tenant/t-abc123/assets/asset-xyz/representations/rep-stem/v1/stem.mp4"
        )

    def test_stem_component_is_audio(self):
        ctx = FakeNodeContext(s3=FakeS3Helpers(), logger=MagicMock(), config=_stem_config())
        result = _call(ctx, FakeNodeInput())
        component = result.data["copied"]["components"][0]
        assert component["kind"] == "audio"
        assert component["format"] == "mp4"
        assert component["locations"][0]["rootId"] == "managed:derived"

    def test_copy_sets_audio_content_type(self):
        s3 = FakeS3Helpers()
        ctx = FakeNodeContext(s3=s3, logger=MagicMock(), config=_stem_config())
        _call(ctx, FakeNodeInput())
        assert s3.client.copy.call_args.kwargs["ExtraArgs"] == {
            "ContentType": "audio/mp4"
        }

    def test_defaults_preserve_1_1_0_behavior(self):
        """No new config → proxy.mp4 filename, video/mp4 component. A deployed
        1.1.0-shaped configuration must behave identically on 1.2.0."""
        ctx = FakeNodeContext(
            s3=FakeS3Helpers(),
            logger=MagicMock(),
            config={
                "assetId": "asset-xyz",
                "sourceUri": "s3://mlake-dev-pipeline-data/exec/out/proxy.mp4",
                "representationId": "rep-fixed",
            },
        )
        result = _call(ctx, FakeNodeInput())
        copied = result.data["copied"]
        assert copied["key"].endswith("/v1/proxy.mp4")
        assert copied["components"][0] == {
            "kind": "video",
            "format": "mp4",
            "locations": [{"rootId": "managed:derived", "key": copied["key"]}],
        }

    def test_technical_ref_selects_upstream_field(self):
        """technicalRef forwards the AUDIO technical, not the proxy's — the
        default `technical` field describes the proxy and would misdescribe
        the stem as video at registration time."""
        audio_technical = {"mediaType": "audio", "codec": "AAC", "duration_seconds": 130.6}
        ctx = FakeNodeContext(
            s3=FakeS3Helpers(),
            logger=MagicMock(),
            config=_stem_config(
                technicalRef="{{nodes.proxy_finalize.output.audio_technical}}"
            ),
        )
        inputs = FakeNodeInput(
            data={
                "technical": {"codec": "H265", "resolution": {"width": 1920}},
                "audio_technical": audio_technical,
            }
        )
        result = _call(ctx, inputs)
        assert result.data["technical"] == audio_technical

    def test_technical_ref_absent_falls_back_to_upstream_technical(self):
        proxy_technical = {"codec": "H265"}
        ctx = FakeNodeContext(s3=FakeS3Helpers(), logger=MagicMock(), config=_stem_config())
        result = _call(ctx, FakeNodeInput(data={"technical": proxy_technical}))
        assert result.data["technical"] == proxy_technical

    def test_path_separators_in_dest_filename_rejected(self):
        """The filename must stay INSIDE the identity-addressed prefix — a
        separator would let a config escape the representation's key space."""
        for bad in ("../escape.mp4", "a/b.mp4", "/abs.mp4", ".hidden"):
            ctx = FakeNodeContext(
                s3=FakeS3Helpers(),
                logger=MagicMock(),
                config=_stem_config(destFilename=bad),
            )
            with pytest.raises(ValueError, match="destFilename"):
                _call(ctx, FakeNodeInput())

    def test_unknown_component_kind_rejected(self):
        ctx = FakeNodeContext(
            s3=FakeS3Helpers(),
            logger=MagicMock(),
            config=_stem_config(componentKind="caption"),
        )
        with pytest.raises(ValueError, match="componentKind"):
            _call(ctx, FakeNodeInput())



# ---------------------------------------------------------------------------
# Tests: registering an image accurately
#
# The Default Video Pipeline's poster frame is a JPEG. It was registered as
# ``kind=video, format=mp4`` at a key named ``proxy.mp4``, because the template
# declared ``contentType: image/jpeg`` and the node's other defaults were video-
# shaped constants. Content-Type was right, so it rendered; the srcset tier regex
# (``(\d+)\.webp$``) and everything else keying on extension or format did not.
#
# Two things are fixed here and both are tested: ``image`` exists as a kind at all,
# and the kind/format/filename now FOLLOW the declared Content-Type instead of
# defaulting to one caller's payload.
# ---------------------------------------------------------------------------


def _poster_config(**overrides) -> dict:
    """The Default Video Pipeline's poster_copy node, as the template declares it."""
    cfg = {
        "assetId": "asset-xyz",
        "sourceUri": "s3://mlake-dev-pipeline-data/exec/out/poster.jpg",
        "copyMode": "object",
        "destinationPlane": "managed",
        "representationId": "rep-poster",
        "contentType": "image/jpeg",
    }
    cfg.update(overrides)
    return cfg


def _run(config: dict):
    ctx = FakeNodeContext(s3=FakeS3Helpers(), logger=MagicMock(), config=config)
    return _call(ctx, FakeNodeInput()).data["copied"]


class TestImageComponentKind:
    def test_image_is_an_accepted_kind(self):
        """Widening the enum is the whole reason the fix needed a contract change."""
        assert "image" in _handler_module._COMPONENT_KINDS

    def test_explicit_image_config_registers_an_image(self):
        copied = _run(
            _poster_config(
                destFilename="poster.jpg", componentKind="image", componentFormat="jpeg"
            )
        )
        assert copied["key"].endswith("/v1/poster.jpg")
        assert copied["components"][0]["kind"] == "image"
        assert copied["components"][0]["format"] == "jpeg"


class TestIdentityFollowsContentType:
    """A caller that declares contentType and nothing else must register correctly.

    This is the part that makes the defect unrepeatable rather than merely repaired:
    the accurate registration is now what you get by DEFAULT, so a future template
    author who forgets the shaping knobs cannot reintroduce it.
    """

    def test_kind_and_format_inferred_from_content_type(self):
        copied = _run(_poster_config())
        assert copied["components"][0]["kind"] == "image"
        assert copied["components"][0]["format"] == "jpeg"

    def test_filename_extension_follows_content_type(self):
        """Without this, the inferred image would still land at a .mp4 key."""
        copied = _run(_poster_config())
        assert copied["key"].endswith("/v1/proxy.jpg")

    def test_the_exact_pre_fix_config_no_longer_mislabels(self):
        """Regression lock on the observed defect.

        This is verbatim the deployed poster_copy configuration. It previously
        produced kind=video/format=mp4 at proxy.mp4.
        """
        copied = _run(_poster_config())
        component = copied["components"][0]
        assert (component["kind"], component["format"]) == ("image", "jpeg")
        assert not copied["key"].endswith(".mp4")

    @pytest.mark.parametrize(
        "content_type,kind,fmt,ext",
        [
            ("image/png", "image", "png", "png"),
            ("image/webp", "image", "webp", "webp"),
            ("audio/mpeg", "audio", "mp3", "mp3"),
            ("video/quicktime", "video", "mov", "mov"),
        ],
    )
    def test_other_content_types(self, content_type, kind, fmt, ext):
        copied = _run(_poster_config(contentType=content_type))
        assert copied["components"][0]["kind"] == kind
        assert copied["components"][0]["format"] == fmt
        assert copied["key"].endswith(f"/v1/proxy.{ext}")

    def test_explicit_values_still_win_over_inference(self):
        copied = _run(
            _poster_config(contentType="image/jpeg", componentFormat="jpeg2000")
        )
        assert copied["components"][0]["format"] == "jpeg2000"


class TestSelfContradictionRejected:
    """A component may not claim to be something its own bytes and key deny.

    These raise rather than quietly correcting, because a contradiction means the
    template author believed two different things and only one can be true — and
    guessing which is how the original defect stayed invisible.
    """

    def test_image_bytes_at_an_mp4_key_raises(self):
        with pytest.raises(ValueError, match="contradicts destFilename"):
            _run(_poster_config(destFilename="proxy.mp4"))

    def test_video_kind_with_image_content_type_raises(self):
        with pytest.raises(ValueError, match="contradicts contentType"):
            _run(_poster_config(componentKind="video"))

    def test_audio_kind_with_image_content_type_raises(self):
        with pytest.raises(ValueError, match="contradicts contentType"):
            _run(_poster_config(componentKind="audio"))

    def test_error_names_the_field_to_change(self):
        """A pipeline author reads this in an execution failure, not in the source."""
        with pytest.raises(ValueError) as excinfo:
            _run(_poster_config(destFilename="proxy.mp4"))
        message = str(excinfo.value)
        assert "destFilename" in message and "proxy.mp4" in message

    def test_audio_stem_in_an_mp4_container_is_not_a_contradiction(self):
        """The guard must not reject the legitimate case that motivated 1.2.0.

        MP4 is a container: the full-length audio stem is genuinely an audio-only
        ``.mp4``. A stricter extension check would have broken it, which is why the
        table stores plausible KINDS per extension rather than one kind.
        """
        copied = _run(
            {
                "assetId": "asset-xyz",
                "sourceUri": "s3://b/exec/out/show_stem.mp4",
                "representationId": "rep-stem",
                "contentType": "audio/mp4",
                "destFilename": "stem.mp4",
                "componentKind": "audio",
                "componentFormat": "mp4",
            }
        )
        assert copied["components"][0]["kind"] == "audio"
        assert copied["key"].endswith("/v1/stem.mp4")

    def test_unknown_extension_is_not_treated_as_a_contradiction(self):
        """Absence of evidence is not evidence of a mismatch."""
        copied = _run(_poster_config(destFilename="poster.bin"))
        assert copied["components"][0]["kind"] == "image"

    def test_extensionless_filename_is_allowed(self):
        copied = _run(_poster_config(destFilename="poster"))
        assert copied["components"][0]["kind"] == "image"


class TestVideoProxyUnchanged:
    """The existing video proxy copy must be byte-identical after all of this.

    Inference is only safe because it reproduces the old constants exactly for
    every caller that was already correct.
    """

    def test_video_proxy_config_produces_identical_output(self):
        copied = _run(
            {
                "assetId": "asset-xyz",
                "sourceUri": "s3://b/exec/out/proxy.mp4",
                "destinationPlane": "managed",
                "representationId": "rep-fixed",
                "contentType": "video/mp4",
            }
        )
        assert copied["key"].endswith("/v1/proxy.mp4")
        assert copied["components"][0]["kind"] == "video"
        assert copied["components"][0]["format"] == "mp4"

    def test_config_with_no_content_type_at_all_is_unchanged(self):
        copied = _run(
            {
                "assetId": "asset-xyz",
                "sourceUri": "s3://b/exec/out/proxy.mp4",
                "representationId": "rep-fixed",
            }
        )
        assert copied["key"].endswith("/v1/proxy.mp4")
        assert copied["components"][0]["kind"] == "video"
        assert copied["components"][0]["format"] == "mp4"



class TestExtensionAndFormatCannotDisagree:
    """Extension and format come from ONE table, because they are different words
    for the same fact and a second derivation would eventually contradict the first.

    Caught in review: deriving the format from the Content-Type subtype gave
    ``audio/mpeg`` -> ``mpeg`` while the extension table said ``mp3``, and
    ``video/quicktime`` -> ``quicktime`` against ``mov``.
    """

    @pytest.mark.parametrize(
        "content_type,ext,fmt",
        [
            ("video/mp4", "mp4", "mp4"),
            ("image/jpeg", "jpg", "jpeg"),
            ("audio/mpeg", "mp3", "mp3"),
            ("video/quicktime", "mov", "mov"),
            ("image/tiff", "tif", "tiff"),
        ],
    )
    def test_curated_pairs(self, content_type, ext, fmt):
        assert _handler_module._default_dest_filename(content_type) == f"proxy.{ext}"
        assert _handler_module._format_from_content_type(content_type) == fmt

    def test_every_curated_extension_is_classifiable(self):
        """An extension this node will GENERATE must be one the contradiction check
        understands, or the guard has a blind spot on the node's own defaults."""
        for content_type, (ext, _fmt) in _handler_module._CONTENT_TYPE_IDENTITY.items():
            plausible = _handler_module._EXTENSION_PLAUSIBLE_KINDS.get(ext)
            assert plausible is not None, f"{content_type} -> .{ext} is unclassifiable"
            implied = _handler_module._kind_from_content_type(content_type)
            assert implied in plausible, f"{content_type}: {implied} not in {plausible}"

    def test_unknown_content_type_falls_back_without_crashing(self):
        assert _handler_module._default_dest_filename("application/octet-stream") == (
            "proxy.octet-stream"
        )
        assert _handler_module._default_dest_filename("nonsense") == "proxy.mp4"



class TestFilmstripComponentRoles:
    """The filmstrip's two components must use slots the Asset Service accepts.

    ``register_scrub`` failed on every video for months and reported success: the VTT
    was tagged ``role="thumbnails"`` and the frame set ``role="media"``, neither of
    which is a ``ComponentSlot``, so the Asset Service answered 400 and
    ``AssetAccessor.register_representation`` discarded the status. The still/filmstrip
    representation was never created. Fixing the swallowed status is what made this
    visible.
    """

    def _components(self):
        ctx = _prefix_ctx(
            [
                f"{_SRC_PREFIX}thumbnails.vtt",
                f"{_SRC_PREFIX}0001.jpg",
                f"{_SRC_PREFIX}0002.jpg",
            ]
        )
        return _call(ctx, FakeNodeInput()).data["copied"]["components"]

    def test_vtt_is_the_index_slot(self):
        vtt = self._components()[0]
        assert vtt["kind"] == "webvtt"
        assert vtt["role"] == "index"

    def test_frame_sequence_is_the_frames_slot(self):
        frames = self._components()[1]
        assert frames["kind"] == "frame_sequence"
        assert frames["role"] == "frames"

    def test_no_component_uses_a_non_slot_role(self):
        """Named separately so a regression says WHY rather than just showing a diff."""
        invalid = {"thumbnails", "media"}
        for component in self._components():
            assert component["role"] not in invalid, (
                f"{component['kind']} uses role {component['role']!r}, which is not a "
                "ComponentSlot — the Asset Service will answer 400."
            )


# ---------------------------------------------------------------------------
# 1.2.1: the handler's output is held to the manifest
# ---------------------------------------------------------------------------

from pathlib import Path  # noqa: E402

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


class TestOutputContract:
    def test_object_copy_matches_the_declared_schema(self):
        ctx = FakeNodeContext(
            s3=FakeS3Helpers(),
            logger=MagicMock(),
            config={
                "assetId": "asset-xyz",
                "sourceUri": "s3://mlake-dev-pipeline-data/exec/out/proxy.mp4",
                "destinationPlane": "managed",
                "representationId": "rep-fixed",
                "contentType": "video/mp4",
            },
        )
        # ``technical`` is forwarded from upstream as it is; proxy_finalize sends this.
        result = _call(ctx, FakeNodeInput(data={"technical": {"file_size_bytes": 1234}}))
        assert_output_matches_manifest(result.data, _MANIFEST, label="object copy")

    def test_prefix_copy_matches_the_declared_schema(self):
        listing = [
            f"{_SRC_PREFIX}clip_frame_.0000001.jpg",
            f"{_SRC_PREFIX}clip_frame_.0000002.jpg",
            f"{_SRC_PREFIX}thumbnails.vtt",
        ]
        ctx = _prefix_ctx(listing)
        result = _call(ctx, FakeNodeInput(data={"technical": {"file_size_bytes": 1234}}))
        assert_output_matches_manifest(result.data, _MANIFEST, label="prefix copy")
