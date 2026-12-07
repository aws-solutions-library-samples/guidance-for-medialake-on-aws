"""Unit tests for the document-proxy node handler.

pdfium/Pillow rendering is injected via a fake (``_render_renditions`` is
monkeypatched) so the tests run without the native libraries. S3 is a fake
client capturing put_object calls.
"""

from __future__ import annotations

import io
import logging
from types import SimpleNamespace

import pytest
from node_middleware import NodeContext, NodeInput

import handler as h


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeS3Client:
    def __init__(self) -> None:
        self.put_calls: list[dict] = []
        self.get_keys: list[tuple[str, str]] = []

    def get_object(self, Bucket: str, Key: str):  # noqa: N803
        self.get_keys.append((Bucket, Key))
        return {"Body": io.BytesIO(b"%PDF-FAKE")}

    def put_object(self, **kwargs):
        self.put_calls.append(kwargs)
        return {}


class _FakeS3:
    """Records publish_managed_bytes calls (the sanctioned publish path)."""

    def __init__(self) -> None:
        self.client = _FakeS3Client()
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

    def __init__(self, uri: str = "s3://src/resolved.pdf") -> None:
        self._uri = uri
        self.calls: list = []

    def resolve_subject(self, asset_id: str, *, accepts, **_kw):
        self.calls.append((asset_id, list(accepts)))
        return _FakeSubject(asset_id, self._uri)


def _ctx(
    config: dict, *, subject_uri: str | None = "s3://src/o.pdf", asset_id: str = ASSET_ID
) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="document-proxy",
        instance_id="n_doc0001",
        version="1.0.0",
        config=config,
        s3=_FakeS3(),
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
def _fake_render(monkeypatch):
    captured: dict = {}

    def _fake(pdf_bytes, *, preview_max, thumb_dim, quality, dpi, thumbnail_lossless=None):
        captured.update(
            pdf_bytes=pdf_bytes,
            preview_max=preview_max,
            thumb_dim=thumb_dim,
            quality=quality,
            dpi=dpi,
            thumbnail_lossless=thumbnail_lossless,
        )
        return (b"PREVIEWWEBP", 1536, 2048, b"THUMBWEBP", 7)

    monkeypatch.setattr(h, "_render_renditions", _fake)
    return captured


# ---------------------------------------------------------------------------
# Thumbnail crop geometry
# ---------------------------------------------------------------------------


class TestThumbCropBox:
    def test_portrait_page_keeps_top_of_page(self):
        # Letter portrait at 144 DPI cover-fits to 512x663. The crop must be
        # anchored to the TOP: a vertically centered crop (rows 75..587)
        # discarded a heading in the top margin (rows ~28..39) and produced an
        # all-white thumbnail for sparse documents.
        assert h.thumb_crop_box(512, 663, 512) == (0, 0, 512, 512)

    def test_landscape_page_center_crops_horizontally(self):
        # Landscape cover-fits to 663x512 — full height kept, width centered.
        assert h.thumb_crop_box(663, 512, 512) == (75, 0, 587, 512)

    def test_square_page_is_identity(self):
        assert h.thumb_crop_box(512, 512, 512) == (0, 0, 512, 512)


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
                {"source_uri": "s3://b/explicit.pdf"}, {}, ASSET_ID, "t-1", ctx=ctx
            )
            == "s3://b/explicit.pdf"
        )

    def test_config_source_uri_must_be_an_s3_uri(self):
        ctx = _ctx({})
        with pytest.raises(ValueError, match="must be an s3:// URI"):
            h.resolve_source_uri(
                {"source_uri": "https://example.com/x"}, {}, ASSET_ID, "t-1", ctx=ctx
            )

    def test_uses_the_middleware_resolved_subject(self):
        ctx = _ctx({}, subject_uri="s3://b/subject.pdf")
        assert h.resolve_source_uri({}, {}, ASSET_ID, "t-1", ctx=ctx) == "s3://b/subject.pdf"
        assert ctx.assets.calls == [], "already resolved; do not resolve a second time"

    def test_resolves_an_explicit_asset_id_that_is_not_the_subject(self):
        ctx = _ctx({}, subject_uri="s3://b/subject.pdf")
        assert h.resolve_source_uri({}, {}, "a-other", "t-1", ctx=ctx) == "s3://src/resolved.pdf"
        assert ctx.assets.calls == [("a-other", list(h.SOURCE_ACCEPTS))]

    def test_a_payload_location_is_IGNORED(self):
        """The behaviour this refactor exists to remove.

        A URI on an event is a cached authorization and storage decision: it goes
        stale, it encodes a storage class that may since have become Glacier, and
        it is only present when the trigger happened to be an ingest. Two
        pipelines differing only in their trigger behaved differently because of
        exactly this fallback chain.
        """
        ctx = _ctx({}, subject_uri="s3://b/subject.pdf")
        payload = {
            "detail": {
                "uri": "s3://stale/from-detail.pdf",
                "location": {"uri": "s3://stale/from-location.pdf"},
                "storage_location": {"uri": "s3://stale/from-storage.pdf"},
            },
            "s3_uri": "s3://stale/from-data.pdf",
            "bucket": "stale",
            "key": "nope.pdf",
        }
        assert h.resolve_source_uri({}, payload, ASSET_ID, "t-1", ctx=ctx) == "s3://b/subject.pdf"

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
            h.resolve_source_uri({}, {"detail": {"uri": "s3://stale/x.pdf"}}, "a-9", "t-9", ctx=ctx)
        message = str(exc.value)
        assert "a-9" in message
        assert "t-9" in message
        assert "does NOT read a location off the" in message


# ---------------------------------------------------------------------------
# Handler happy path
# ---------------------------------------------------------------------------


class TestHandler:
    def test_writes_preview_and_thumbnail_and_returns_components(self, _fake_render):
        ctx = _ctx(
            {
                "asset_id": "asset-123",
                "preview_max_dimension": 2048,
                "thumbnail_dimension": 512,
                "render_dpi": 200,
            }
        )
        out = h.handler.__wrapped__(ctx, NodeInput(data={}))

        # Render received the source bytes + config.
        assert _fake_render["pdf_bytes"] == b"%PDF-FAKE"
        assert _fake_render["preview_max"] == 2048
        assert _fake_render["thumb_dim"] == 512
        assert _fake_render["dpi"] == 200

        # Two managed WebP objects published via stage-then-copy.
        pubs = ctx.s3.published
        assert len(pubs) == 2
        assert all(p["instance_id"] == "n_doc0001" for p in pubs)
        assert all(p["content_type"] == "image/webp" for p in pubs)
        uris = [p["destination_uri"] for p in pubs]
        assert any(u.endswith("/preview.webp") for u in uris)
        assert any(u.endswith("/thumbnail.webp") for u in uris)
        assert all(
            u.startswith("s3://derived-bucket/tenant/t-1/assets/asset-123/representations/")
            for u in uris
        )
        # No raw writes — the raw client is for reads only.
        assert ctx.s3.client.put_calls == []

        # Output carries ready-to-register components + page count.
        assert out.data["asset_id"] == "asset-123"
        assert out.data["page_count"] == 7
        preview = out.data["preview"]
        thumb = out.data["thumbnail"]
        assert preview["origin"] == "managed"
        assert preview["components"][0]["format"] == "webp"
        assert preview["technical"]["width"] == 1536
        assert preview["technical"]["height"] == 2048
        assert preview["technical"]["page_count"] == 7
        assert thumb["technical"]["width"] == 512

    def test_asset_id_from_ingest_detail(self):
        ctx = _ctx({})
        out = h.handler.__wrapped__(
            ctx,
            NodeInput(data={"detail": {"asset_id": "a-from-detail", "uri": "s3://src/d.pdf"}}),
        )
        assert out.data["asset_id"] == "a-from-detail"

    def test_an_explicit_source_uri_outranks_the_upstream_pdf(self):
        """The author's explicit override wins, as it does on every sibling node.

        The upstream PDF was ordered first, which made this node the lone exception to
        that precedence: an author who set `source_uri` to override an office chain was
        silently ignored and the chain's PDF was read instead.
        """
        ctx = _ctx({"asset_id": "a-doc", "source_uri": "s3://explicit/override.pdf"})
        h.handler.__wrapped__(
            ctx,
            NodeInput(data={"asset_id": "a-doc", "pdf": {"uri": "s3://derived/chain.pdf"}}),
        )
        assert ctx.s3.client.get_keys == [("explicit", "override.pdf")]

    def test_office_chain_reads_produced_pdf(self):
        """``office-to-pdf -> document-proxy`` chains with no configuration.

        The PDF is an execution-scoped INTERMEDIATE: nothing registered it as a
        representation and nothing will, so no asset reference can name it and the
        Asset Service cannot resolve it. A single named field from a known producer
        is the only way to reach it — and it must outrank the subject, or this node
        would re-render the original .docx it cannot read.
        """
        ctx = _ctx({}, subject_uri="s3://src/should-not-be-read.pdf")
        out = h.handler.__wrapped__(
            ctx,
            NodeInput(
                data={
                    "asset_id": "a-office",
                    "pdf": {"uri": "s3://derived/t/a/office.pdf"},
                }
            ),
        )
        assert out.data["asset_id"] == "a-office"
        assert ctx.s3.client.get_keys == [("derived", "t/a/office.pdf")]

    def test_a_generic_payload_location_does_NOT_stand_in_for_the_pdf(self):
        """Only the NAMED field counts, not anything location-shaped.

        `data.pdf.uri` says "the PDF the previous step made". The chain this
        replaced also probed detail.uri / location.uri / s3_uri / bucket+key, which
        said "any location-shaped thing on the payload" — and that is what read the
        wrong object when a pipeline's trigger shape changed.
        """
        ctx = _ctx({"asset_id": "a-doc"}, subject_uri="s3://src/subject.pdf")
        h.handler.__wrapped__(
            ctx,
            NodeInput(
                data={
                    "detail": {"uri": "s3://stale/from-detail.pdf"},
                    "s3_uri": "s3://stale/from-data.pdf",
                    "bucket": "stale",
                    "key": "nope.pdf",
                }
            ),
        )
        assert ctx.s3.client.get_keys == [("src", "subject.pdf")]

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
# The handler asks for a lossless thumbnail by default, and honours an opt-out
# ---------------------------------------------------------------------------


class TestThumbnailLossless:
    """The handler must ask for a lossless thumbnail, and mean it in both directions.

    `_fake_render` is autouse and records the kwarg, so these read it directly.
    """

    def test_requests_a_lossless_thumbnail_by_default(self, _fake_render):
        """No config: still lossless.

        The default lives in three places that have to agree — the module constant,
        the manifest `default_values`, and the pipeline template's node config. This
        pins the one the code actually reads when the template says nothing.
        """
        ctx = _ctx({"asset_id": "asset-123"})
        h.handler.__wrapped__(ctx, NodeInput(data={}))
        assert _fake_render["thumbnail_lossless"] is True

    def test_an_explicit_false_is_honoured(self, _fake_render):
        """`config.get(...) or True` would swallow this, which is why the handler
        tests `is None` instead."""
        ctx = _ctx({"asset_id": "asset-123", "thumbnail_lossless": False})
        h.handler.__wrapped__(ctx, NodeInput(data={}))
        assert _fake_render["thumbnail_lossless"] is False

    def test_an_explicit_true_is_honoured(self, _fake_render):
        ctx = _ctx({"asset_id": "asset-123", "thumbnail_lossless": True})
        h.handler.__wrapped__(ctx, NodeInput(data={}))
        assert _fake_render["thumbnail_lossless"] is True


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
    def test_happy_path_matches_the_declared_schema(self, _fake_render):
        ctx = _ctx({"asset_id": "asset-123", "thumbnail_dimension": 512})
        out = h.handler.__wrapped__(ctx, NodeInput(data={}))
        assert_output_matches_manifest(out.data, _MANIFEST, label="rendered")
