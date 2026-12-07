"""Unit tests for the image-proxy node handler (1.1.0 — libvips + LibRaw).

libvips and rawpy are injected via fakes (``_load_vips`` / ``_load_rawpy`` are
monkeypatched) so the tests run without the native libraries. S3 is a fake
client capturing put_object calls.
"""

from __future__ import annotations

import importlib.util
import io
import logging
import os
import sys
from types import SimpleNamespace

import numpy as np
import pytest
from node_middleware import NodeContext, NodeInput

# Load the handler under a node-version-unique module name: every node ships a
# top-level ``handler`` module and Python caches that name in ``sys.modules``,
# so a combined test session would otherwise bind this suite to whichever
# node's handler was imported first (generate-webvtt precedent).
_HANDLER_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src", "handler.py"))
_MODULE_NAME = "image_proxy_handler_1_3_0"
_spec = importlib.util.spec_from_file_location(_MODULE_NAME, _HANDLER_PATH)
assert _spec is not None and _spec.loader is not None
h = importlib.util.module_from_spec(_spec)
sys.modules[_MODULE_NAME] = h
_spec.loader.exec_module(h)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeImage:
    def __init__(self, width: int, height: int) -> None:
        self.width = width
        self.height = height

    def write_to_buffer(self, suffix: str, **_kw) -> bytes:  # noqa: ARG002
        assert suffix == ".webp"
        return b"WEBPDATA"

    def copy(self, **kwargs):
        """Mirror pyvips' ``copy(interpretation=...)`` used when wrapping arrays."""
        self.interpretation = kwargs.get("interpretation")
        return self


class _FakeLoadedImage(_FakeImage):
    """A decoded in-memory image supporting ``thumbnail_image`` (RAW path)."""

    def thumbnail_image(self, width: int, **kwargs):  # noqa: ARG002
        # Aspect-preserving bound to the requested width (3:2 fake sensor).
        return _FakeImage(width, int(width * 2 / 3))


class _FakeVipsImageFactory:
    # Mirrors pyvips: thumbnail_buffer(buffer, width, height=..., size=..., crop=...)
    @staticmethod
    def thumbnail_buffer(data: bytes, width: int, **kwargs):  # noqa: ARG004
        # Square center-crop only when crop is requested; otherwise a bounded,
        # aspect-preserving rendition (4:3 stand-in for the fake source).
        if kwargs.get("crop"):
            return _FakeImage(width, width)
        return _FakeImage(width, int(width * 0.75))

    @staticmethod
    def new_from_memory(data: bytes, width: int, height: int, bands: int, fmt: str):  # noqa: ARG004
        return _FakeLoadedImage(width, height)


class _FakeVips:
    Image = _FakeVipsImageFactory


class _FakeNdarray:
    """Minimal numpy-array stand-in (shape + tobytes) for the RAW path."""

    def __init__(self, height: int, width: int) -> None:
        self.shape = (height, width, 3)

    def tobytes(self) -> bytes:
        return b"RGB" * (self.shape[0] * self.shape[1])


class _FakeRaw:
    def __init__(self, height: int = 2000, width: int = 3000) -> None:
        self._h, self._w = height, width
        self.postprocess_kwargs: dict | None = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def postprocess(self, **kwargs):
        self.postprocess_kwargs = kwargs
        return _FakeNdarray(self._h, self._w)


class _FakeRawpy:
    """Fake ``rawpy`` module recording imread calls."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.imread_calls = 0
        self.last_raw: _FakeRaw | None = None

    def imread(self, fileobj):  # noqa: ARG002
        self.imread_calls += 1
        if self.fail:
            raise ValueError("LibRaw: unsupported file format")
        self.last_raw = _FakeRaw()
        return self.last_raw


class _FakeS3Client:
    """Fake S3 client supporting the ranged head read + download_file the node uses."""

    def __init__(self, body: bytes = b"SOURCEBYTES") -> None:
        self.put_calls: list[dict] = []
        self.body = body
        self.range_calls: list[str] = []
        self.download_calls: list[tuple[str, str]] = []

    def get_object(self, Bucket: str, Key: str, Range: str | None = None):  # noqa: N803
        if Range is not None:
            self.range_calls.append(Range)
            # "bytes=0-15" -> first 16 bytes
            end = int(Range.split("-")[-1])
            return {"Body": io.BytesIO(self.body[: end + 1])}
        return {"Body": io.BytesIO(self.body), "_bucket": Bucket, "_key": Key}

    def download_file(self, bucket: str, key: str, filename: str) -> None:
        self.download_calls.append((bucket, key))
        with open(filename, "wb") as handle:
            handle.write(self.body)

    def put_object(self, **kwargs):
        self.put_calls.append(kwargs)
        return {}


class _FakeS3:
    """Records publish_managed_bytes calls (the sanctioned publish path)."""

    def __init__(self, body: bytes = b"SOURCEBYTES") -> None:
        self.client = _FakeS3Client(body)
        self.published: list[dict] = []

    def publish_managed_bytes(
        self,
        *,
        instance_id: str,
        name: str,
        body: bytes,
        content_type: str,
        destination_uri: str,
    ) -> str:
        self.published.append(
            {
                "instance_id": instance_id,
                "name": name,
                "body": body,
                "content_type": content_type,
                "destination_uri": destination_uri,
            }
        )
        return destination_uri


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

    def location(self, uri, **kwargs):
        """Root-addressed Location, as the real accessor builds it (test buckets)."""
        from medialake_node_core.locations import StorageRoots

        bucket = uri[len("s3://") :].split("/", 1)[0]
        root = "managed:derived" if "derived" in bucket else "managed:pipeline-data"
        return StorageRoots(buckets={root: bucket}).location(uri, **kwargs)

    def __init__(self, uri: str = "s3://src/resolved.png") -> None:
        self._uri = uri
        self.calls: list = []

    def resolve_subject(self, asset_id: str, *, accepts, **_kw):
        self.calls.append((asset_id, list(accepts)))
        return _FakeSubject(asset_id, self._uri)


def _ctx(
    config: dict,
    *,
    body: bytes = b"SOURCEBYTES",
    subject_uri: str | None = "s3://src/o.png",
    asset_id: str = ASSET_ID,
) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="image-proxy",
        instance_id="n_img0001",
        version="1.2.0",
        config=config,
        s3=_FakeS3(body),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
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
    monkeypatch.setattr(h, "_load_vips", lambda: _FakeVips)


# ---------------------------------------------------------------------------
# Source resolution
# ---------------------------------------------------------------------------


class TestResolveSourceUri:
    def test_config_source_uri_wins(self):
        """An explicit source_uri outranks even a resolved subject.

        It is the author pointing at specific bytes — typically an
        execution-scoped intermediate an upstream node just wrote.
        """
        ctx = _ctx({})
        assert (
            h.resolve_source_uri(
                {"source_uri": "s3://b/explicit.png"}, {}, ASSET_ID, "t-1", ctx=ctx
            )
            == "s3://b/explicit.png"
        )

    def test_config_source_uri_must_be_an_s3_uri(self):
        ctx = _ctx({})
        with pytest.raises(ValueError, match="must be an s3:// URI"):
            h.resolve_source_uri(
                {"source_uri": "https://example.com/x"}, {}, ASSET_ID, "t-1", ctx=ctx
            )

    def test_uses_the_middleware_resolved_subject(self):
        ctx = _ctx({}, subject_uri="s3://b/subject.png")
        assert h.resolve_source_uri({}, {}, ASSET_ID, "t-1", ctx=ctx) == "s3://b/subject.png"
        assert ctx.assets.calls == [], "already resolved; do not resolve a second time"

    def test_resolves_an_explicit_asset_id_that_is_not_the_subject(self):
        ctx = _ctx({}, subject_uri="s3://b/subject.png")
        assert h.resolve_source_uri({}, {}, "a-other", "t-1", ctx=ctx) == "s3://src/resolved.png"
        assert ctx.assets.calls == [("a-other", list(h.SOURCE_ACCEPTS))]

    def test_a_payload_location_is_IGNORED(self):
        """The behaviour this refactor exists to remove.

        A URI on an event is a cached authorization and storage decision: it goes
        stale, it encodes a storage class that may since have become Glacier, and
        it is only present when the trigger happened to be an ingest. Two
        pipelines differing only in their trigger behaved differently because of
        exactly this fallback chain.
        """
        ctx = _ctx({}, subject_uri="s3://b/subject.png")
        payload = {
            "detail": {
                "uri": "s3://stale/from-detail.png",
                "location": {"uri": "s3://stale/from-location.png"},
                "storage_location": {"uri": "s3://stale/from-storage.png"},
            },
            "s3_uri": "s3://stale/from-data.png",
            "bucket": "stale",
            "key": "nope.png",
        }
        assert h.resolve_source_uri({}, payload, ASSET_ID, "t-1", ctx=ctx) == "s3://b/subject.png"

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
            h.resolve_source_uri({}, {"detail": {"uri": "s3://stale/x.png"}}, "a-9", "t-9", ctx=ctx)
        message = str(exc.value)
        assert "a-9" in message
        assert "t-9" in message
        assert "does NOT read a location off the" in message


# ---------------------------------------------------------------------------
# Handler happy path
# ---------------------------------------------------------------------------


class TestHandler:
    def test_writes_proxy_and_thumbnail_ladder_and_returns_components(self):
        ctx = _ctx(
            {"asset_id": "asset-123", "proxy_max_dimension": 2048}, subject_uri="s3://src/orig.heic"
        )
        out = h.handler.__wrapped__(ctx, NodeInput(data={}))

        # Three managed objects published via stage-then-copy, all WebP:
        # the proxy + the 400/800 thumbnail ladder.
        pubs = ctx.s3.published
        assert len(pubs) == 3
        assert all(p["instance_id"] == "n_img0001" for p in pubs)
        assert all(p["content_type"] == "image/webp" for p in pubs)
        uris = [p["destination_uri"] for p in pubs]
        assert any(u.endswith("/proxy.webp") for u in uris)
        # Ladder tiers are named by their rendered long edge — the exact
        # filename shape the frontend's extractThumbnailSrcSet regex
        # (/(\d{2,4})\.webp$/) keys on.
        assert any(u.endswith("/400.webp") for u in uris)
        assert any(u.endswith("/800.webp") for u in uris)
        assert all(
            u.startswith("s3://derived-bucket/tenant/t-1/assets/asset-123/representations/")
            for u in uris
        )
        # Both tiers live under ONE representation id (same rendition,
        # different resolutions — the srcset walks one rep's locations).
        ladder_reps = {u.rsplit("/", 2)[0] for u in uris if not u.endswith("proxy.webp")}
        assert len(ladder_reps) == 1
        # No raw writes — the raw client is for reads only.
        assert ctx.s3.client.put_calls == []

        # Output carries ready-to-register managed components for both renditions.
        assert out.data["asset_id"] == "asset-123"
        proxy = out.data["proxy"]
        thumb = out.data["thumbnail"]
        assert proxy["origin"] == "managed"
        assert proxy["components"][0]["format"] == "webp"
        assert proxy["technical"]["mediaType"] == "image"
        # One component per tier, each with a managed location.
        assert len(thumb["components"]) == 2
        # Root-addressed (1.3.2): every tier is the Derived root plus its key.
        assert {c["locations"][0]["rootId"] for c in thumb["components"]} == {"managed:derived"}
        tier_uris = [f"s3://derived-bucket/{c['locations'][0]['key']}" for c in thumb["components"]]
        assert tier_uris[0].endswith("/400.webp")
        assert tier_uris[1].endswith("/800.webp")
        # Representation-level dimensions = the largest tier; per-tier facts
        # under technical.ladder. Aspect preserved (4:3 fake) — never cropped.
        assert thumb["technical"]["width"] == 800
        assert thumb["technical"]["height"] == 600
        assert [t["long_edge"] for t in thumb["technical"]["ladder"]] == [400, 800]
        assert thumb["technical"]["ladder"][0]["height"] == 300

    def test_small_source_collapses_ladder_tiers_honestly(self, monkeypatch):
        """A source smaller than a rung must not advertise widths it does not
        have: size="down" never upscales, equal tiers dedupe, and the filename
        is the ACTUAL long edge."""

        class _TinyVipsFactory:
            @staticmethod
            def thumbnail_buffer(data: bytes, width: int, **kwargs):  # noqa: ARG004
                # A 300px-wide source: every request bounds to 300 (4:3).
                bounded = min(width, 300)
                return _FakeImage(bounded, int(bounded * 0.75))

        class _TinyVips:
            Image = _TinyVipsFactory

        monkeypatch.setattr(h, "_load_vips", lambda: _TinyVips())
        ctx = _ctx({"asset_id": "a-small"}, subject_uri="s3://src/small.jpg")
        out = h.handler.__wrapped__(ctx, NodeInput(data={}))

        thumb = out.data["thumbnail"]
        assert len(thumb["components"]) == 1, "identical tiers must collapse"
        assert thumb["components"][0]["locations"][0]["key"].endswith("/300.webp")
        assert [t["long_edge"] for t in thumb["technical"]["ladder"]] == [300]

    def test_asset_id_from_ingest_detail(self):
        ctx = _ctx({})
        out = h.handler.__wrapped__(
            ctx,
            NodeInput(data={"detail": {"asset_id": "a-from-detail", "uri": "s3://src/o.jpg"}}),
        )
        assert out.data["asset_id"] == "a-from-detail"

    def test_missing_asset_id_raises(self):
        """No asset id from config, the payload, OR the run's subject.

        The subject is now a legitimate source of the id — that is what makes the
        declared ``consumes.subject`` contract usable past the first hop — so this
        must clear it to exercise the genuine "no asset anywhere" refusal.
        """
        ctx = _ctx({}, subject_uri=None)
        ctx.assets = None
        with pytest.raises(ValueError, match="asset_id"):
            h.handler.__wrapped__(ctx, NodeInput(data={}))


# ---------------------------------------------------------------------------
# Camera RAW path (rawpy/LibRaw)
# ---------------------------------------------------------------------------


class TestSourceExtension:
    def test_lowercases_and_strips_path(self):
        assert h._source_extension("a/b/PHOTO.CR2") == "cr2"

    def test_no_extension(self):
        assert h._source_extension("a/b/noext") == ""


class TestRawDecoding:
    @pytest.mark.parametrize("ext", ["cr2", "cr3", "nef", "arw", "dng", "raf", "rw2"])
    def test_raw_extensions_use_rawpy(self, monkeypatch, ext):
        fake_rawpy = _FakeRawpy()
        monkeypatch.setattr(h, "_load_rawpy", lambda: fake_rawpy)
        ctx = _ctx({"asset_id": "a-raw"}, subject_uri=f"s3://src/shot.{ext}")
        out = h.handler.__wrapped__(ctx, NodeInput(data={}))
        # Decoded exactly once via rawpy, rendered at both sizes from memory.
        assert fake_rawpy.imread_calls == 1
        kwargs = fake_rawpy.last_raw.postprocess_kwargs
        assert kwargs == {
            "use_camera_wb": True,
            "output_bps": 8,
            "half_size": True,
        }
        # 3:2 fake sensor: proxy bounded at 2048; ladder top tier at 800.
        assert out.data["proxy"]["technical"]["width"] == 2048
        assert out.data["thumbnail"]["technical"]["width"] == 800
        assert out.data["thumbnail"]["technical"]["height"] == 533
        ladder = out.data["thumbnail"]["technical"]["ladder"]
        assert [t["long_edge"] for t in ladder] == [400, 800]
        # Renditions are still managed WebP components.
        assert out.data["proxy"]["components"][0]["format"] == "webp"
        assert all(p["content_type"] == "image/webp" for p in ctx.s3.published)

    def test_non_raw_extension_skips_rawpy(self, monkeypatch):
        fake_rawpy = _FakeRawpy()
        monkeypatch.setattr(h, "_load_rawpy", lambda: fake_rawpy)
        ctx = _ctx({"asset_id": "a-jpg"}, subject_uri="s3://src/photo.jpg")
        h.handler.__wrapped__(ctx, NodeInput(data={}))
        assert fake_rawpy.imread_calls == 0

    def test_rawpy_failure_falls_back_to_libvips(self, monkeypatch):
        fake_rawpy = _FakeRawpy(fail=True)
        monkeypatch.setattr(h, "_load_rawpy", lambda: fake_rawpy)
        ctx = _ctx({"asset_id": "a-raw"}, subject_uri="s3://src/shot.dng")
        out = h.handler.__wrapped__(ctx, NodeInput(data={}))
        assert fake_rawpy.imread_calls == 1
        # libvips fallback (thumbnail_buffer 4:3 fake) still produced renditions.
        assert out.data["proxy"]["technical"]["width"] == 2048
        assert out.data["proxy"]["technical"]["height"] == 1536
        assert len(ctx.s3.published) == 3  # proxy + 2 ladder tiers


# ---------------------------------------------------------------------------
# Decode backend routing (1.2.0)
# ---------------------------------------------------------------------------

EXR_MAGIC_BYTES = b"\x76\x2f\x31\x01" + b"\0" * 12
RADIANCE_HEAD = b"#?RADIANCE\n\0\0\0\0\0"
DPX_HEAD = b"SDPX" + b"\0" * 12
PNG_HEAD = b"\x89PNG\r\n\x1a\n" + b"\0" * 8


class TestDecodeBackendSelection:
    """Extension proposes, magic bytes decide."""

    @pytest.mark.parametrize(
        ("ext", "head", "expected"),
        [
            ("exr", EXR_MAGIC_BYTES, "exr"),
            ("sxr", EXR_MAGIC_BYTES, "exr"),
            ("exr", b"", "exr"),
            ("hdr", RADIANCE_HEAD, "radiance"),
            ("hdr", b"", "radiance"),
            ("dpx", DPX_HEAD, "dpx"),
            ("dpx", b"", "dpx"),
            ("cr2", b"", "raw"),
            ("nef", b"", "raw"),
            ("rwl", b"", "raw"),
            ("gpr", b"", "raw"),
            ("jp2", b"", "pillow"),
            ("jxl", b"", "pillow"),
            ("bmp", b"", "pillow"),
            ("tga", b"", "pillow"),
            ("jpg", b"", "vips"),
            ("png", PNG_HEAD, "vips"),
            ("tiff", b"", "vips"),
            ("heic", b"", "vips"),
            ("", b"", "vips"),
        ],
    )
    def test_routing(self, ext, head, expected):
        assert h._decode_backend(ext, head) == expected

    def test_magic_overrides_wrong_extension(self):
        """An EXR saved as .png must still decode as EXR."""
        assert h._decode_backend("png", EXR_MAGIC_BYTES) == "exr"

    def test_extensionless_exr_detected_by_magic(self):
        assert h._decode_backend("", EXR_MAGIC_BYTES) == "exr"

    def test_extensionless_radiance_detected_by_magic(self):
        assert h._decode_backend("", RADIANCE_HEAD) == "radiance"

    def test_ambiguous_pic_only_radiance_when_magic_agrees(self):
        """`.pic` is also Softimage/PICT, so content has to confirm it."""
        assert h._decode_backend("pic", RADIANCE_HEAD) == "radiance"
        # Without Radiance magic it still routes to the radiance branch by
        # extension, but that branch falls back rather than failing (see
        # TestHdrRouting.test_radiance_failure_falls_back_to_vips).
        assert h._decode_backend("pic", b"") == "radiance"


class TestHdrRouting:
    def _run(self, monkeypatch, ext, body, **config):
        ctx = _ctx({"asset_id": "a-hdr", **config}, body=body, subject_uri=f"s3://src/orig.{ext}")
        inputs = NodeInput(data={})
        out = h.handler.__wrapped__(ctx, inputs)
        return ctx, out

    def test_exr_streams_to_disk_and_tone_maps(self, monkeypatch, tmp_path):
        captured = {}

        def fake_decode_exr(path, **kwargs):
            captured["path"] = path
            captured["kwargs"] = kwargs
            captured["exists"] = os.path.exists(path)
            return SimpleNamespace(
                rgb=np.full((4, 6, 3), 8.0, dtype=np.float32),
                alpha=None,
                info={"exr_multipart": True, "exr_deep": True, "exr_layer": "RGBA"},
            )

        monkeypatch.setattr(h, "decode_exr", fake_decode_exr)
        ctx, out = self._run(monkeypatch, "exr", EXR_MAGIC_BYTES)

        # Streamed via download_file, not read into memory with get_object.
        assert ctx.s3.client.download_calls == [("src", "orig.exr")]
        assert captured["exists"] is True
        assert captured["path"].endswith(".exr")
        assert out.data["source_decode"]["backend"] == "exr"
        assert out.data["source_decode"]["exr_multipart"] is True
        assert out.data["source_decode"]["exr_deep"] is True
        assert len(ctx.s3.published) == 3  # proxy + 2 ladder tiers

    def test_exr_temp_file_is_cleaned_up(self, monkeypatch):
        seen = {}

        def fake_decode_exr(path, **kwargs):
            seen["path"] = path
            return SimpleNamespace(rgb=np.zeros((2, 2, 3), dtype=np.float32), alpha=None, info={})

        monkeypatch.setattr(h, "decode_exr", fake_decode_exr)
        self._run(monkeypatch, "exr", EXR_MAGIC_BYTES)
        assert not os.path.exists(seen["path"]), "temp EXR left behind in /tmp"

    def test_exr_deep_budget_passed_from_config(self, monkeypatch):
        captured = {}

        def fake_decode_exr(path, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(rgb=np.zeros((2, 2, 3), dtype=np.float32), alpha=None, info={})

        monkeypatch.setattr(h, "decode_exr", fake_decode_exr)
        self._run(monkeypatch, "exr", EXR_MAGIC_BYTES, max_deep_megapixels=2.0)
        assert captured["max_deep_pixels"] == 2_000_000

    def test_exr_alpha_is_carried_through(self, monkeypatch):
        def fake_decode_exr(path, **kwargs):
            return SimpleNamespace(
                rgb=np.zeros((3, 3, 3), dtype=np.float32),
                alpha=np.ones((3, 3), dtype=np.float32),
                info={},
            )

        monkeypatch.setattr(h, "decode_exr", fake_decode_exr)
        _, out = self._run(monkeypatch, "exr", EXR_MAGIC_BYTES)
        assert out.data["proxy"]["technical"]["format"] == "webp"

    def test_radiance_routed_and_tone_mapped(self, monkeypatch):
        monkeypatch.setattr(
            h,
            "decode_radiance",
            lambda data: SimpleNamespace(
                rgb=np.full((3, 4, 3), 5.0, dtype=np.float32),
                info={"radiance_rle": True},
            ),
        )
        _, out = self._run(monkeypatch, "hdr", RADIANCE_HEAD)
        assert out.data["source_decode"]["backend"] == "radiance"
        assert out.data["source_decode"]["radiance_rle"] is True

    def test_radiance_failure_falls_back_to_vips(self, monkeypatch):
        def boom(data):
            raise h.RadianceDecodeError("not really radiance")

        monkeypatch.setattr(h, "decode_radiance", boom)
        _, out = self._run(monkeypatch, "pic", b"junkjunkjunkjunk")
        assert out.data["source_decode"]["backend"] == "vips"
        assert out.data["source_decode"]["radiance_fallback"] is True

    def test_dpx_linear_source_is_tone_mapped(self, monkeypatch):
        monkeypatch.setattr(
            h,
            "decode_dpx",
            lambda data: SimpleNamespace(
                rgb=np.full((2, 2, 3), 3.0, dtype=np.float32),
                alpha=None,
                is_linear=True,
                info={"dpx_log_encoded": True},
            ),
        )
        _, out = self._run(monkeypatch, "dpx", DPX_HEAD)
        assert out.data["source_decode"]["backend"] == "dpx"
        assert out.data["source_decode"]["dpx_log_encoded"] is True

    def test_dpx_display_referred_source_skips_tone_curve(self, monkeypatch):
        monkeypatch.setattr(
            h,
            "decode_dpx",
            lambda data: SimpleNamespace(
                rgb=np.full((2, 2, 3), 0.5, dtype=np.float32),
                alpha=np.ones((2, 2), dtype=np.float32),
                is_linear=False,
                info={},
            ),
        )
        _, out = self._run(monkeypatch, "dpx", DPX_HEAD)
        assert out.data["source_decode"]["backend"] == "dpx"

    def test_dpx_failure_raises_actionable_error(self, monkeypatch):
        def boom(data):
            raise h.DpxDecodeError("RLE-encoded DPX is not supported")

        monkeypatch.setattr(h, "decode_dpx", boom)
        with pytest.raises(ValueError, match="Could not decode DPX"):
            self._run(monkeypatch, "dpx", DPX_HEAD)


class TestPillowRouting:
    def _run(self, ext, body=b"SOURCEBYTES"):
        ctx = _ctx({"asset_id": "a-p"}, body=body, subject_uri=f"s3://src/orig.{ext}")
        inputs = NodeInput(data={})
        return ctx, h.handler.__wrapped__(ctx, inputs)

    def test_pillow_only_extension_skips_vips(self, monkeypatch):
        monkeypatch.setattr(
            h,
            "decode_with_pillow",
            lambda data: SimpleNamespace(
                pixels=np.zeros((5, 5, 3), dtype=np.uint8),
                info={"pillow_format": "JPEG2000"},
            ),
        )
        _, out = self._run("jp2")
        assert out.data["source_decode"]["backend"] == "pillow"
        assert out.data["source_decode"]["pillow_format"] == "JPEG2000"

    def test_vips_failure_falls_back_to_pillow(self, monkeypatch):
        class _FailingVips:
            class Image:
                @staticmethod
                def thumbnail_buffer(*args, **kwargs):
                    raise RuntimeError("unsupported image format")

                @staticmethod
                def new_from_memory(data, width, height, bands, fmt):
                    return _FakeLoadedImage(width, height)

        monkeypatch.setattr(h, "_load_vips", lambda: _FailingVips)
        monkeypatch.setattr(
            h,
            "decode_with_pillow",
            lambda data: SimpleNamespace(
                pixels=np.zeros((7, 9, 3), dtype=np.uint8),
                info={"pillow_format": "WEIRD"},
            ),
        )
        _, out = self._run("jpg")
        assert out.data["source_decode"]["backend"] == "pillow"
        assert out.data["source_decode"]["vips_fallback"] is True

    def test_no_decoder_raises_combined_error(self, monkeypatch):
        class _FailingVips:
            class Image:
                @staticmethod
                def thumbnail_buffer(*args, **kwargs):
                    raise RuntimeError("libvips said no")

        def boom(data):
            raise h.PillowDecodeError("Pillow said no")

        monkeypatch.setattr(h, "_load_vips", lambda: _FailingVips)
        monkeypatch.setattr(h, "decode_with_pillow", boom)
        with pytest.raises(ValueError, match="No decoder could read source"):
            self._run("jpg")


class TestToneMappingConfig:
    def test_invalid_tone_mapping_rejected(self):
        ctx = _ctx({"asset_id": "a-1", "tone_mapping": "bogus"}, subject_uri="s3://src/orig.jpg")
        inputs = NodeInput(data={})
        with pytest.raises(ValueError, match="Invalid tone_mapping"):
            h.handler.__wrapped__(ctx, inputs)

    @pytest.mark.parametrize("curve", ["aces", "reinhard", "none", "ACES", " aces "])
    def test_valid_tone_mapping_accepted(self, curve):
        ctx = _ctx({"asset_id": "a-1", "tone_mapping": curve}, subject_uri="s3://src/orig.jpg")
        inputs = NodeInput(data={})
        assert h.handler.__wrapped__(ctx, inputs).data["asset_id"] == "a-1"

    def test_non_numeric_exposure_rejected(self):
        ctx = _ctx({"asset_id": "a-1", "exposure_stops": "bright"}, subject_uri="s3://src/orig.jpg")
        inputs = NodeInput(data={})
        with pytest.raises(ValueError, match="exposure_stops must be numeric"):
            h.handler.__wrapped__(ctx, inputs)

    def test_defaults_applied_when_absent(self):
        ctx = _ctx({"asset_id": "a-1"}, subject_uri="s3://src/orig.jpg")
        inputs = NodeInput(data={})
        out = h.handler.__wrapped__(ctx, inputs)
        assert out.data["source_decode"]["backend"] == "vips"


class TestHeadRead:
    def test_head_read_is_ranged_and_non_fatal(self):
        ctx = _ctx({"asset_id": "a-1"}, body=PNG_HEAD, subject_uri="s3://src/orig.png")
        inputs = NodeInput(data={})
        h.handler.__wrapped__(ctx, inputs)
        assert ctx.s3.client.range_calls == ["bytes=0-15"]

    def test_head_read_failure_does_not_break_routing(self, monkeypatch):
        ctx = _ctx({"asset_id": "a-1"})

        def boom(**kwargs):
            raise RuntimeError("AccessDenied on ranged GET")

        monkeypatch.setattr(ctx.s3.client, "get_object", boom)
        assert h._read_head(ctx, "b", "k") == b""


# ---------------------------------------------------------------------------
# Photoshop routing (PSD + PSB)
# ---------------------------------------------------------------------------

PSD_HEAD = b"8BPS\x00\x01" + b"\0" * 10
PSB_HEAD = b"8BPS\x00\x02" + b"\0" * 10


class TestPhotoshopRouting:
    def _run(self, ext, body=b"SOURCEBYTES"):
        ctx = _ctx({"asset_id": "a-psd"}, body=body, subject_uri=f"s3://src/art.{ext}")
        inputs = NodeInput(data={})
        return ctx, h.handler.__wrapped__(ctx, inputs)

    @pytest.mark.parametrize(
        ("ext", "head"),
        [("psd", b""), ("psb", b""), ("psd", PSD_HEAD), ("psb", PSB_HEAD)],
    )
    def test_routes_to_psd_backend(self, ext, head):
        assert h._decode_backend(ext, head) == "psd"

    def test_magic_routes_psb_despite_wrong_extension(self):
        assert h._decode_backend("png", PSB_HEAD) == "psd"

    def test_psd_backend_used_and_info_forwarded(self, monkeypatch):
        monkeypatch.setattr(
            h,
            "decode_psd",
            lambda data: SimpleNamespace(
                pixels=np.zeros((6, 8, 3), dtype=np.uint8),
                info={"psd_variant": "psb", "psd_layer_count": 12},
            ),
        )
        _, out = self._run("psb", PSB_HEAD)
        assert out.data["source_decode"]["backend"] == "psd"
        assert out.data["source_decode"]["psd_variant"] == "psb"
        assert out.data["source_decode"]["psd_layer_count"] == 12

    def test_psd_failure_falls_back_to_pillow(self, monkeypatch):
        """Pillow can still read version-1 PSD if psd-tools chokes."""

        def boom(data):
            raise h.PsdDecodeError("psd-tools said no")

        monkeypatch.setattr(h, "decode_psd", boom)
        monkeypatch.setattr(
            h,
            "decode_with_pillow",
            lambda data: SimpleNamespace(
                pixels=np.zeros((4, 4, 3), dtype=np.uint8),
                info={"pillow_format": "PSD"},
            ),
        )
        _, out = self._run("psd", PSD_HEAD)
        assert out.data["source_decode"]["backend"] == "pillow"
        assert out.data["source_decode"]["psd_fallback"] is True

    def test_psd_not_routed_to_pillow_only_list(self):
        from pillow_decode import PILLOW_ONLY_EXTENSIONS

        assert "psd" not in PILLOW_ONLY_EXTENSIONS
        assert "psb" not in PILLOW_ONLY_EXTENSIONS


# ---------------------------------------------------------------------------
# Output contract — the handler returns exactly what the manifest declares
# ---------------------------------------------------------------------------

from pathlib import Path  # noqa: E402

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


class TestOutputContract:
    def test_happy_path_matches_the_declared_schema(self):
        ctx = _ctx(
            {"asset_id": "asset-123", "proxy_max_dimension": 2048}, subject_uri="s3://src/orig.heic"
        )
        out = h.handler.__wrapped__(ctx, NodeInput(data={}))
        assert_output_matches_manifest(out.data, _MANIFEST, label="proxy + ladder")


class TestDeterministicFailuresAreNotRetried:
    """A source no decoder can read fails once, as a ``NodePermanentError``.

    The node used to let the EXR, Pillow-only and PSD-then-Pillow decoders' ``RuntimeError`` escape, which
    the middleware classifies as the retryable catch-all, so a truncated image ran four attempts
    over about 3.5 minutes before the run failed on the same decode error.
    """

    @staticmethod
    def _truncated_png() -> bytes:
        from PIL import Image

        buf = io.BytesIO()
        Image.fromarray(
            np.random.default_rng(1).integers(0, 255, (64, 64, 3), dtype=np.uint8)
        ).save(buf, format="PNG")
        return buf.getvalue()[:400]

    @staticmethod
    def _run(ext: str, body: bytes):
        ctx = _ctx({"asset_id": "a-x"}, body=body, subject_uri=f"s3://src/x.{ext}")
        return h.handler.__wrapped__(ctx, NodeInput(data={}))

    @staticmethod
    def _assert_permanent(exc: BaseException) -> None:
        from medialake_node_core.errors import NodePermanentError, classify_error

        assert isinstance(exc, h.UndecodableSourceError)
        assert classify_error(exc) == (NodePermanentError, True)

    @staticmethod
    def _failing_vips(monkeypatch) -> None:
        class _FailingVips:
            class Image:
                @staticmethod
                def thumbnail_buffer(*_args, **_kwargs):
                    raise RuntimeError("VipsForeignLoad: buffer is not in a known format")

        monkeypatch.setattr(h, "_load_vips", lambda: _FailingVips)

    def test_a_truncated_png_fails_permanently(self, monkeypatch):
        self._failing_vips(monkeypatch)
        with pytest.raises(Exception, match="No decoder could read source") as e:
            self._run("png", self._truncated_png())
        self._assert_permanent(e.value)

    def test_an_empty_source_fails_permanently(self, monkeypatch):
        self._failing_vips(monkeypatch)
        with pytest.raises(Exception) as e:
            self._run("jpg", b"")
        self._assert_permanent(e.value)

    def test_a_truncated_pillow_only_source_fails_permanently(self):
        # The live failure: Pillow's own "image file is truncated" escaped as a RuntimeError.
        with pytest.raises(Exception, match="with Pillow") as e:
            self._run("jp2", self._truncated_png())
        self._assert_permanent(e.value)

    def test_a_psd_neither_decoder_reads_fails_permanently(self):
        with pytest.raises(Exception, match="psd-tools") as e:
            self._run("psd", PSD_HEAD + b"garbage")
        self._assert_permanent(e.value)

    def test_an_exr_decode_failure_fails_permanently(self, monkeypatch):
        def boom(path, **kwargs):
            raise h.ExrDecodeError("EXR contains no readable channel layers")

        monkeypatch.setattr(h, "decode_exr", boom)
        with pytest.raises(Exception, match="Could not decode EXR") as e:
            self._run("exr", EXR_MAGIC_BYTES)
        self._assert_permanent(e.value)

    def test_a_dpx_decode_failure_fails_permanently(self, monkeypatch):
        def boom(data):
            raise h.DpxDecodeError("Truncated DPX raster at row 3")

        monkeypatch.setattr(h, "decode_dpx", boom)
        with pytest.raises(Exception) as e:
            self._run("dpx", DPX_HEAD)
        self._assert_permanent(e.value)
