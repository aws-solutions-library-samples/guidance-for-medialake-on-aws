"""Unit tests for the image-metadata node handler (fake libvips + fake S3)."""

from __future__ import annotations

import io
import logging
from types import SimpleNamespace

import pytest
from node_middleware import NodeContext, NodeInput

import handler as h


class _FakeImage:
    """Minimal stand-in for a pyvips image exposing the fields the node reads."""

    def __init__(self, fields: dict[str, object]) -> None:
        self.width = 4000
        self.height = 3000
        self.bands = 3
        self.interpretation = "srgb"
        self.xres = 11.811  # px/mm ~= 300 dpi
        self.yres = 11.811
        self._fields = fields

    def hasalpha(self) -> bool:
        return False

    def get_fields(self) -> list[str]:
        return list(self._fields.keys())

    def get_typeof(self, field: str) -> int:
        return 1 if field in self._fields else 0

    def get(self, field: str):
        return self._fields[field]


class _FakeVips:
    class Image:
        _fields: dict[str, object] = {}

        @staticmethod
        def new_from_buffer(data: bytes, options: str, **kwargs):  # noqa: ARG004
            return _FakeImage(_FakeVips.Image._fields)


class _FakeS3Client:
    """Fake S3 client supporting the ranged head read + download_file the node uses."""

    def __init__(self, body: bytes = b"SOURCEBYTES") -> None:
        self.body = body
        self.range_calls: list[str] = []
        self.full_calls: list[tuple[str, str]] = []
        self.download_calls: list[tuple[str, str]] = []

    def get_object(self, Bucket: str, Key: str, Range: str | None = None):  # noqa: N803
        if Range is not None:
            self.range_calls.append(Range)
            end = int(Range.split("-")[-1])
            return {"Body": io.BytesIO(self.body[: end + 1])}
        self.full_calls.append((Bucket, Key))
        return {"Body": io.BytesIO(self.body), "_bucket": Bucket, "_key": Key}

    def head_object(self, Bucket: str, Key: str):  # noqa: N803, ARG002
        return {"ContentLength": len(self.body)}

    def download_file(self, bucket: str, key: str, filename: str) -> None:
        self.download_calls.append((bucket, key))
        with open(filename, "wb") as fh:
            fh.write(self.body)


class _FakeS3:
    def __init__(self, body: bytes = b"SOURCEBYTES") -> None:
        self.client = _FakeS3Client(body)


#: The asset every handler-level test in this file runs on.
ASSET_ID = "a-1"


class _FakeSubject:
    """A ResolvedSubject stand-in: what the middleware hands a declaring node."""

    def __init__(self, asset_id: str, uri: str) -> None:
        self.asset_id = asset_id
        self._uri = uri

    def primary(self):
        return SimpleNamespace(component_id="comp-1", role="primary", uri=self._uri)


class _FakeAssets:
    """Stands in for ctx.assets when a node resolves an explicit config asset_id."""

    def __init__(self, uri: str = "s3://src/resolved.jpg") -> None:
        self._uri = uri
        self.calls: list = []

    def resolve_subject(self, asset_id: str, *, accepts, **_kw):
        self.calls.append((asset_id, list(accepts)))
        return _FakeSubject(asset_id, self._uri)


def _ctx(
    config: dict,
    *,
    body: bytes = b"SOURCEBYTES",
    subject_uri: str | None = "s3://src/o.jpg",
    asset_id: str = ASSET_ID,
) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="image-metadata",
        instance_id="n_meta0001",
        version="1.1.0",
        config=config,
        s3=_FakeS3(body),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
    )
    # The middleware resolves the subject from the manifest's consumes.accepts
    # BEFORE the handler runs, so a handler-level test starts from a resolved
    # subject rather than from a location on some upstream payload.
    # The subject is the asset the test is ABOUT. Default it from config.asset_id so a
    # test that names an asset there automatically gets a matching subject — otherwise
    # the handler sees subject.asset_id != asset_id and falls through to the
    # explicit-asset_id resolve path, reading different bytes than the test set up.
    _subject_asset = config.get("asset_id") or asset_id
    ctx.subject = _FakeSubject(_subject_asset, subject_uri) if subject_uri else None
    ctx.assets = _FakeAssets()
    return ctx


@pytest.fixture(autouse=True)
def _fake_vips(monkeypatch):
    _FakeVips.Image._fields = {
        "vips-loader": "jpegload",
        "orientation": 6,
        "exif-ifd0-Make": "Canon (7 bytes, ASCII)",
        "exif-ifd0-Model": "Canon EOS R5 (13 bytes, ASCII)",
        "exif-ifd2-ExposureTime": "1/200 (Rational, ...)",
        "exif-ifd3-GPSLatitude": "51/1 30/1 0/1 (Rational, ...)",
        "iptc-data": b"\x00\x01",
        "xmp-data": b"<xmp/>",
    }
    monkeypatch.setattr(h, "_load_vips", lambda: _FakeVips)


class TestResolveSourceUri:
    def test_config_source_uri_wins(self):
        """An explicit source_uri outranks even a resolved subject.

        It is the author pointing at specific bytes — typically an
        execution-scoped intermediate an upstream node just wrote.
        """
        ctx = _ctx({})
        assert (
            h.resolve_source_uri(
                {"source_uri": "s3://b/explicit.jpg"}, {}, ASSET_ID, "t-1", ctx=ctx
            )
            == "s3://b/explicit.jpg"
        )

    def test_config_source_uri_must_be_an_s3_uri(self):
        ctx = _ctx({})
        with pytest.raises(ValueError, match="must be an s3:// URI"):
            h.resolve_source_uri(
                {"source_uri": "https://example.com/x"}, {}, ASSET_ID, "t-1", ctx=ctx
            )

    def test_uses_the_middleware_resolved_subject(self):
        ctx = _ctx({}, subject_uri="s3://b/subject.jpg")
        assert h.resolve_source_uri({}, {}, ASSET_ID, "t-1", ctx=ctx) == "s3://b/subject.jpg"
        assert ctx.assets.calls == [], "already resolved; do not resolve a second time"

    def test_resolves_an_explicit_asset_id_that_is_not_the_subject(self):
        ctx = _ctx({}, subject_uri="s3://b/subject.jpg")
        assert h.resolve_source_uri({}, {}, "a-other", "t-1", ctx=ctx) == "s3://src/resolved.jpg"
        assert ctx.assets.calls == [("a-other", list(h.SOURCE_ACCEPTS))]

    def test_a_payload_location_is_IGNORED(self):
        """The behaviour this refactor exists to remove.

        A URI on an event is a cached authorization and storage decision: it goes
        stale, it encodes a storage class that may since have become Glacier, and
        it is only present when the trigger happened to be an ingest. Two
        pipelines differing only in their trigger behaved differently because of
        exactly this fallback chain.
        """
        ctx = _ctx({}, subject_uri="s3://b/subject.jpg")
        payload = {
            "detail": {
                "uri": "s3://stale/from-detail.jpg",
                "location": {"uri": "s3://stale/from-location.jpg"},
                "storage_location": {"uri": "s3://stale/from-storage.jpg"},
            },
            "s3_uri": "s3://stale/from-data.jpg",
            "bucket": "stale",
            "key": "nope.jpg",
        }
        assert h.resolve_source_uri({}, payload, ASSET_ID, "t-1", ctx=ctx) == "s3://b/subject.jpg"

    def test_an_asset_id_is_never_turned_into_a_guessed_path(self, monkeypatch):
        """The canonical-bucket fabrication is deleted, not fixed.

        It was only ever right for bytes that happen to live in the canonical
        bucket. For a connector-registered asset it produced a plausible key that
        did not exist, and the failure surfaced as NoSuchKey deep inside the work
        rather than as a contract violation at the boundary — which is how one
        pipeline appeared to work and its sibling did not.
        """
        monkeypatch.setenv("CONTENT_BUCKET", "content-bkt")
        ctx = _ctx({}, subject_uri=None)
        ctx.assets = None
        with pytest.raises(h.MissingSourceError):
            h.resolve_source_uri({}, {}, "a-9", "t-9", ctx=ctx)

    def test_the_refusal_names_the_asset_and_what_was_wanted(self):
        ctx = _ctx({}, subject_uri=None)
        ctx.assets = None
        with pytest.raises(h.MissingSourceError) as exc:
            h.resolve_source_uri({}, {"detail": {"uri": "s3://stale/x.jpg"}}, "a-9", "t-9", ctx=ctx)
        message = str(exc.value)
        assert "a-9" in message
        assert "t-9" in message
        assert "does NOT read a location off the" in message


class TestExtractMetadata:
    def test_technical_and_exif(self):
        img = _FakeImage(_FakeVips.Image._fields)
        meta = h.extract_metadata(img, include_gps=True)
        tech = meta["technical"]
        assert tech["mediaType"] == "image"
        assert tech["width"] == 4000 and tech["height"] == 3000
        assert tech["xdpi"] == 300  # 11.811 px/mm * 25.4
        assert tech["loader"] == "jpegload"
        assert tech["orientation"] == 6
        exif = meta["descriptive"]["exif"]
        # libvips type annotation is stripped from EXIF string values.
        assert exif["exif-ifd0-Make"] == "Canon"
        assert exif["exif-ifd0-Model"] == "Canon EOS R5"
        assert meta["descriptive"]["iptc_present"] is True
        assert meta["descriptive"]["xmp_present"] is True

    def test_gps_excluded_when_disabled(self):
        img = _FakeImage(_FakeVips.Image._fields)
        meta = h.extract_metadata(img, include_gps=False)
        assert not any("GPS" in k for k in meta["descriptive"]["exif"])

    def test_gps_included_when_enabled(self):
        img = _FakeImage(_FakeVips.Image._fields)
        meta = h.extract_metadata(img, include_gps=True)
        assert any("GPS" in k for k in meta["descriptive"]["exif"])


class TestPillowGpsOptOut:
    """Pillow's getexif() hands back the whole IFD, GPSInfo included, so the
    include_gps opt-out has to be applied to its output too — the field-by-field
    filter in extract_metadata only covers the libvips path."""

    _PILLOW_META = {
        "technical": {"format": "jp2", "width": 64, "height": 48},
        "descriptive": {"exif": {"Make": "Canon", "GPSInfo": {"1": "N"}, "GPSLatitude": "51/1"}},
    }

    def _run_pillow(self, monkeypatch, *, include_gps: bool, ext: str = "jp2"):
        monkeypatch.setattr(h, "pillow_metadata", lambda data: dict(self._PILLOW_META))
        out = _run(_ctx({"asset_id": "a-1", "include_gps": include_gps}), ext)
        assert out.data["technical"]["metadata_backend"] == "pillow"
        return out.data["descriptive"]["exif"]

    def test_gps_excluded_when_disabled(self, monkeypatch):
        exif = self._run_pillow(monkeypatch, include_gps=False)
        assert not any("GPS" in k for k in exif)
        assert exif["Make"] == "Canon"  # non-GPS EXIF survives

    def test_gps_included_when_enabled(self, monkeypatch):
        exif = self._run_pillow(monkeypatch, include_gps=True)
        assert "GPSInfo" in exif

    def test_vips_fallback_to_pillow_also_strips_gps(self, monkeypatch):
        class _BrokenVips:
            class Image:
                @staticmethod
                def new_from_buffer(*args, **kwargs):
                    raise RuntimeError("unsupported image format")

        monkeypatch.setattr(h, "_load_vips", lambda: _BrokenVips)
        exif = self._run_pillow(monkeypatch, include_gps=False, ext="jpg")
        assert not any("GPS" in k for k in exif)


class TestHandler:
    def test_returns_technical_and_descriptive(self):
        ctx = _ctx({"asset_id": "asset-77", "include_gps": True}, subject_uri="s3://src/o.tiff")
        out = h.handler.__wrapped__(ctx, NodeInput(data={}))
        assert out.data["asset_id"] == "asset-77"
        assert out.data["technical"]["width"] == 4000
        assert out.data["descriptive"]["exif"]["exif-ifd0-Make"] == "Canon"

    def test_asset_id_from_detail(self):
        ctx = _ctx({})
        out = h.handler.__wrapped__(
            ctx,
            NodeInput(data={"detail": {"asset_id": "a-det", "uri": "s3://src/o.png"}}),
        )
        assert out.data["asset_id"] == "a-det"


# ---------------------------------------------------------------------------
# Backend routing + graceful degradation (1.1.0)
# ---------------------------------------------------------------------------

EXR_MAGIC_BYTES = b"\x76\x2f\x31\x01" + b"\0" * 12
RADIANCE_HEAD = b"#?RADIANCE\n\0\0\0\0\0"
DPX_HEAD = b"SDPX" + b"\0" * 12


def _run(ctx, ext: str):
    """Run the handler against a subject whose URI carries *ext*.

    This node routes to a metadata backend by source EXTENSION, so the extension
    has to reach it. It used to arrive on the payload as ``detail.uri``; it now
    arrives on the resolved subject, which is the only place a location comes from.
    """
    ctx.subject = _FakeSubject(ctx.config.get("asset_id") or ASSET_ID, f"s3://src/orig.{ext}")
    return h.handler.__wrapped__(ctx, NodeInput(data={}))


class TestBackendRouting:
    def test_exr_uses_header_only_download(self, monkeypatch):
        captured = {}

        def fake_exr_metadata(path):
            captured["path"] = path
            captured["exists"] = __import__("os").path.exists(path)
            return {
                "technical": {"format": "exr", "multipart": True, "deep": True},
                "descriptive": {"exr_attributes": {"owner": "Studio"}},
            }

        monkeypatch.setattr(h, "exr_metadata", fake_exr_metadata)
        ctx = _ctx({"asset_id": "a-1"}, body=EXR_MAGIC_BYTES)
        out = _run(ctx, "exr")

        assert ctx.s3.client.download_calls == [("src", "orig.exr")]
        assert captured["exists"] is True
        assert out.data["technical"]["format"] == "exr"
        assert out.data["technical"]["metadata_backend"] == "exr"
        assert out.data["technical"]["multipart"] is True
        assert out.data["descriptive"]["exr_attributes"]["owner"] == "Studio"

    def test_exr_temp_file_cleaned_up(self, monkeypatch):
        seen = {}

        def fake_exr_metadata(path):
            seen["path"] = path
            return {"technical": {}, "descriptive": {}}

        monkeypatch.setattr(h, "exr_metadata", fake_exr_metadata)
        _run(_ctx({"asset_id": "a-1"}, body=EXR_MAGIC_BYTES), "exr")
        import os as _os

        assert not _os.path.exists(seen["path"]), "temp EXR left behind"

    def test_radiance_routed(self, monkeypatch):
        monkeypatch.setattr(
            h,
            "radiance_metadata",
            lambda data: {
                "technical": {"format": "hdr", "scene_linear": True},
                "descriptive": {},
            },
        )
        out = _run(_ctx({"asset_id": "a-1"}, body=RADIANCE_HEAD), "hdr")
        assert out.data["technical"]["metadata_backend"] == "radiance"
        assert out.data["technical"]["scene_linear"] is True

    def test_radiance_failure_falls_back_to_vips(self, monkeypatch):
        def boom(data):
            raise ValueError("not radiance")

        monkeypatch.setattr(h, "radiance_metadata", boom)
        out = _run(_ctx({"asset_id": "a-1"}, body=b"junkjunkjunkjunk"), "pic")
        # Falls through to the libvips reader (faked), so metadata still arrives.
        assert out.data["technical"]["metadata_backend"] == "vips"
        assert out.data["technical"]["width"] == 4000

    def test_dpx_routed(self, monkeypatch):
        monkeypatch.setattr(
            h,
            "dpx_metadata",
            lambda data: {
                "technical": {"format": "dpx", "log_encoded": True},
                "descriptive": {"dpx_header": {"creator": "Nuke"}},
            },
        )
        out = _run(_ctx({"asset_id": "a-1"}, body=DPX_HEAD), "dpx")
        assert out.data["technical"]["metadata_backend"] == "dpx"
        assert out.data["technical"]["log_encoded"] is True

    def test_pillow_only_extension_routed(self, monkeypatch):
        monkeypatch.setattr(
            h,
            "pillow_metadata",
            lambda data: {
                "technical": {"format": "jp2", "width": 64, "height": 48},
                "descriptive": {"exif": {}},
            },
        )
        out = _run(_ctx({"asset_id": "a-1"}), "jp2")
        assert out.data["technical"]["metadata_backend"] == "pillow"
        assert out.data["technical"]["width"] == 64

    def test_vips_failure_falls_back_to_pillow(self, monkeypatch):
        class _BrokenVips:
            class Image:
                @staticmethod
                def new_from_buffer(*args, **kwargs):
                    raise RuntimeError("unsupported image format")

        monkeypatch.setattr(h, "_load_vips", lambda: _BrokenVips)
        monkeypatch.setattr(
            h,
            "pillow_metadata",
            lambda data: {
                "technical": {"format": "bmp", "width": 8, "height": 8},
                "descriptive": {},
            },
        )
        out = _run(_ctx({"asset_id": "a-1"}), "jpg")
        assert out.data["technical"]["metadata_backend"] == "pillow"

    def test_head_read_is_ranged(self):
        ctx = _ctx({"asset_id": "a-1"})
        _run(ctx, "jpg")
        assert ctx.s3.client.range_calls == ["bytes=0-15"]


class TestBoundedHeaderReads:
    """The header parsers must not buffer whole objects — a DPX plate or an HDR
    dome is routinely hundreds of MB and only its first bytes are ever parsed."""

    def test_dpx_reads_only_its_header(self, monkeypatch):
        monkeypatch.setattr(
            h,
            "dpx_metadata",
            lambda data: {"technical": {"format": "dpx"}, "descriptive": {}},
        )
        ctx = _ctx({"asset_id": "a-1"}, body=DPX_HEAD)
        _run(ctx, "dpx")
        assert ctx.s3.client.range_calls == ["bytes=0-15", "bytes=0-851"]
        assert ctx.s3.client.full_calls == []

    def test_radiance_reads_only_its_header(self, monkeypatch):
        monkeypatch.setattr(
            h,
            "radiance_metadata",
            lambda data: {"technical": {"format": "hdr"}, "descriptive": {}},
        )
        ctx = _ctx({"asset_id": "a-1"}, body=RADIANCE_HEAD)
        _run(ctx, "hdr")
        assert ctx.s3.client.range_calls[-1] == f"bytes=0-{h._RADIANCE_READ_BYTES - 1}"
        assert ctx.s3.client.full_calls == []

    def test_radiance_fallback_to_vips_reads_full_object(self, monkeypatch):
        # A mislabelled .pic falls through to libvips, which does need the object.
        monkeypatch.setattr(
            h, "radiance_metadata", lambda data: (_ for _ in ()).throw(ValueError("no"))
        )
        ctx = _ctx({"asset_id": "a-1"}, body=b"junkjunkjunkjunk")
        _run(ctx, "pic")
        assert ctx.s3.client.full_calls == [("src", "orig.pic")]

    def test_oversize_exr_degrades_without_downloading(self, monkeypatch):
        monkeypatch.setattr(h, "_MAX_EXR_DOWNLOAD_BYTES", 4)
        monkeypatch.setattr(
            h,
            "exr_metadata",
            lambda path: pytest.fail("must not download an oversize EXR"),
        )
        ctx = _ctx({"asset_id": "a-1"}, body=EXR_MAGIC_BYTES)
        out = _run(ctx, "exr")
        assert ctx.s3.client.download_calls == []
        assert out.data["technical"]["metadata_available"] is False
        assert "download limit" in out.data["technical"]["metadata_degraded_reason"]


class TestGracefulDegradation:
    """This node runs FIRST, so it must never be the reason a proxy is not made."""

    def test_unreadable_source_does_not_raise(self, monkeypatch):
        class _BrokenVips:
            class Image:
                @staticmethod
                def new_from_buffer(*args, **kwargs):
                    raise RuntimeError("libvips cannot open this")

        def boom(data):
            raise ValueError("Pillow cannot either")

        monkeypatch.setattr(h, "_load_vips", lambda: _BrokenVips)
        monkeypatch.setattr(h, "pillow_metadata", boom)

        out = _run(_ctx({"asset_id": "a-1"}), "weirdformat")
        tech = out.data["technical"]
        assert tech["metadata_available"] is False
        assert tech["mediaType"] == "image"
        assert tech["format"] == "weirdformat"
        assert "metadata_degraded_reason" in tech
        # asset_id + source_uri must still flow so image-proxy can run next.
        assert out.data["asset_id"] == "a-1"
        assert out.data["source_uri"] == "s3://src/orig.weirdformat"

    def test_exr_header_failure_degrades(self, monkeypatch):
        def boom(path):
            raise RuntimeError("corrupt EXR header")

        monkeypatch.setattr(h, "exr_metadata", boom)
        out = _run(_ctx({"asset_id": "a-1"}, body=EXR_MAGIC_BYTES), "exr")
        assert out.data["technical"]["metadata_available"] is False
        assert "corrupt EXR header" in out.data["technical"]["metadata_degraded_reason"]

    def test_dpx_header_failure_degrades(self, monkeypatch):
        def boom(data):
            raise ValueError("bad dpx")

        monkeypatch.setattr(h, "dpx_metadata", boom)
        out = _run(_ctx({"asset_id": "a-1"}, body=DPX_HEAD), "dpx")
        assert out.data["technical"]["metadata_available"] is False

    def test_output_is_json_serialisable_even_when_degraded(self, monkeypatch):
        import json

        class _BrokenVips:
            class Image:
                @staticmethod
                def new_from_buffer(*args, **kwargs):
                    raise RuntimeError("no")

        monkeypatch.setattr(h, "_load_vips", lambda: _BrokenVips)
        monkeypatch.setattr(
            h, "pillow_metadata", lambda data: (_ for _ in ()).throw(ValueError("no"))
        )
        out = _run(_ctx({"asset_id": "a-1"}), "xyz")
        json.dumps(out.data)


class TestJsonCoercion:
    def test_numpy_and_enum_values_are_coerced(self, monkeypatch):
        """EXR/DPX headers carry numpy + pybind enums that json.dumps would reject."""
        import json

        import numpy as np
        import OpenEXR

        monkeypatch.setattr(
            h,
            "exr_metadata",
            lambda path: {
                "technical": {
                    "window": (
                        np.array([0, 0], np.int32),
                        np.array([9, 5], np.int32),
                    ),
                    "compression": OpenEXR.ZIP_COMPRESSION,
                    "width": np.int64(10),
                },
                "descriptive": {"exr_attributes": {"arr": np.zeros((2,), np.float32)}},
            },
        )
        out = _run(_ctx({"asset_id": "a-1"}, body=EXR_MAGIC_BYTES), "exr")
        json.dumps(out.data)  # must not raise
        assert out.data["technical"]["window"] == [[0, 0], [9, 5]]
        assert out.data["technical"]["compression"] == "ZIP_COMPRESSION"
        assert out.data["technical"]["width"] == 10


# ---------------------------------------------------------------------------
# The declared output_schema holds against the real handler (both directions)
# ---------------------------------------------------------------------------

from pathlib import Path  # noqa: E402

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


def test_the_declaration_matches_the_handler():
    ctx = _ctx({"asset_id": "asset-77", "include_gps": True}, subject_uri="s3://src/o.tiff")
    out = h.handler.__wrapped__(ctx, NodeInput(data={}))
    assert_output_matches_manifest(out.data, _MANIFEST, label="tiff")
