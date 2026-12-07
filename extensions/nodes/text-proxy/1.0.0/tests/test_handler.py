"""Unit tests for the text-proxy node handler.

Pillow rendering is injected via a fake (``_render_thumbnail`` is
monkeypatched) so the tests run without the native libraries. S3 is a fake
client capturing publish calls; HeadObject supplies the size the guard reads.
"""

from __future__ import annotations

import io
import logging
from types import SimpleNamespace

import handler as h
import pytest
from node_middleware import NodeContext, NodeInput

# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

SOURCE_TEXT = b"# Release Notes\n\n- fixed the widget\n- polished the frobnicator\n"


class _FakeS3Client:
    def __init__(self, body: bytes = SOURCE_TEXT, size: int | None = None) -> None:
        self.body = body
        self.size = len(body) if size is None else size
        self.get_keys: list[tuple[str, str]] = []
        self.head_keys: list[tuple[str, str]] = []

    def head_object(self, Bucket: str, Key: str):  # noqa: N803
        self.head_keys.append((Bucket, Key))
        return {"ContentLength": self.size}

    def get_object(self, Bucket: str, Key: str):  # noqa: N803
        self.get_keys.append((Bucket, Key))
        return {"Body": io.BytesIO(self.body)}


class _FakeS3:
    """Records publish_managed_bytes calls (the sanctioned publish path)."""

    def __init__(self, body: bytes = SOURCE_TEXT, size: int | None = None) -> None:
        self.client = _FakeS3Client(body=body, size=size)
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

    def __init__(self, uri: str = "s3://src/resolved.md") -> None:
        self._uri = uri
        self.calls: list = []

    def resolve_subject(self, asset_id: str, *, accepts, **_kw):
        self.calls.append((asset_id, list(accepts)))
        return _FakeSubject(asset_id, self._uri)


def _ctx(
    config: dict,
    *,
    subject_uri: str | None = "s3://src/notes.md",
    asset_id: str = ASSET_ID,
    body: bytes = SOURCE_TEXT,
    size: int | None = None,
) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="text-proxy",
        instance_id="n_text0001",
        version="1.0.0",
        config=config,
        s3=_FakeS3(body=body, size=size),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
    )
    # The middleware resolves the subject from the manifest's consumes.accepts
    # BEFORE the handler runs (same contract as document-proxy's tests).
    _subject_asset = config.get("asset_id") or asset_id
    ctx.subject = _FakeSubject(_subject_asset, subject_uri) if subject_uri else None
    ctx.assets = _FakeAssets()
    return ctx


@pytest.fixture(autouse=True)
def _fake_render(monkeypatch):
    captured: dict = {}

    def _fake(text, *, thumb_dim, max_lines):
        captured.update({"text": text, "thumb_dim": thumb_dim, "max_lines": max_lines})
        return b"WEBP-THUMB"

    monkeypatch.setattr(h, "_render_thumbnail", _fake)
    return captured


def _run(ctx: NodeContext, data: dict | None = None):
    # Sibling-node convention: call the inner function (`__wrapped__`) so the
    # test exercises the handler, not the middleware's Lambda-event envelope.
    return h.handler.__wrapped__(ctx, NodeInput(data=data or {"detail": {"asset_id": ASSET_ID}}))


def _data(result) -> dict:
    """The handler's payload."""
    return result.data


# ---------------------------------------------------------------------------
# Format normalization
# ---------------------------------------------------------------------------


class TestNormalizedFormat:
    def test_extension_wins_when_no_config(self):
        assert h.normalized_format({}, "s3://b/dir/readme.MD") == "md"

    def test_wire_aliases_normalize(self):
        assert h.normalized_format({"format": "plain"}, "s3://b/k") == "txt"
        assert h.normalized_format({"format": "markdown"}, "s3://b/k") == "md"
        assert h.normalized_format({"format": "ndjson"}, "s3://b/k") == "jsonl"

    def test_config_outranks_extension(self):
        assert h.normalized_format({"format": "csv"}, "s3://b/k.txt") == "csv"

    def test_extensionless_key_defaults_to_txt(self):
        assert h.normalized_format({}, "s3://b/LICENSE") == "txt"


# ---------------------------------------------------------------------------
# Binary guard
# ---------------------------------------------------------------------------


class TestLooksBinary:
    def test_utf8_prose_is_text(self):
        assert not h.looks_binary("héllo wörld — naïve café\n".encode())

    def test_a_nul_byte_is_decisive(self):
        assert h.looks_binary(b"text with a \x00 in it")

    def test_dense_control_bytes_are_binary(self):
        assert h.looks_binary(bytes(range(1, 9)) * 100)

    def test_empty_sample_is_not_binary(self):
        assert not h.looks_binary(b"")

    def test_handler_refuses_binary_sources(self):
        ctx = _ctx({}, body=b"\x00\x01\x02\x03" * 100)
        with pytest.raises(h.NotTextError):
            _run(ctx)


# ---------------------------------------------------------------------------
# Size guard
# ---------------------------------------------------------------------------


class TestSizeGuard:
    def test_oversized_source_is_refused_before_the_read(self):
        ctx = _ctx({}, size=h.DEFAULT_MAX_SOURCE_BYTES + 1)
        with pytest.raises(h.SourceTooLargeError):
            _run(ctx)
        # HeadObject ran; GetObject never did — the guard is pre-read.
        assert ctx.s3.client.head_keys and not ctx.s3.client.get_keys

    def test_config_ceiling_is_honoured(self):
        ctx = _ctx({"max_source_bytes": 10}, size=11)
        with pytest.raises(h.SourceTooLargeError):
            _run(ctx)


# ---------------------------------------------------------------------------
# Source resolution (the shared sibling-proxy convention)
# ---------------------------------------------------------------------------


class TestResolveSourceUri:
    def test_config_source_uri_wins(self):
        ctx = _ctx({"source_uri": "s3://explicit/o.txt"})
        assert (
            h.resolve_source_uri({"source_uri": "s3://explicit/o.txt"}, ASSET_ID, "t-1", ctx=ctx)
            == "s3://explicit/o.txt"
        )

    def test_config_source_uri_must_be_an_s3_uri(self):
        with pytest.raises(ValueError):
            h.resolve_source_uri({"source_uri": "https://x/y.txt"}, ASSET_ID, "t-1", ctx=None)

    def test_uses_the_middleware_resolved_subject(self):
        ctx = _ctx({})
        assert h.resolve_source_uri({}, ASSET_ID, "t-1", ctx=ctx) == "s3://src/notes.md"

    def test_resolves_an_explicit_asset_id_that_is_not_the_subject(self):
        ctx = _ctx({}, subject_uri=None)
        uri = h.resolve_source_uri({}, "a-other", "t-1", ctx=ctx)
        assert uri == "s3://src/resolved.md"
        assert ctx.assets.calls == [("a-other", ["source/original"])]

    def test_the_refusal_names_the_asset_and_what_was_wanted(self):
        with pytest.raises(h.MissingSourceError) as excinfo:
            h.resolve_source_uri({}, "a-lost", "t-1", ctx=None)
        assert "a-lost" in str(excinfo.value)
        assert "source/original" in str(excinfo.value)


# ---------------------------------------------------------------------------
# Happy path — components, verbatim copy, content types
# ---------------------------------------------------------------------------


class TestHandlerHappyPath:
    def test_publishes_proxy_and_thumbnail_and_returns_components(self, _fake_render):
        ctx = _ctx({})
        result = _run(ctx)
        data = _data(result)

        assert data["asset_id"] == ASSET_ID
        assert data["format"] == "md"
        assert data["line_count"] == 4

        published = {p["name"]: p for p in ctx.s3.published}
        # The proxy copy is byte-verbatim — the render decode never re-encodes it.
        assert published["proxy.md"]["body"] == SOURCE_TEXT
        assert published["proxy.md"]["content_type"].startswith("text/markdown")
        assert published["thumbnail.webp"]["body"] == b"WEBP-THUMB"
        assert published["thumbnail.webp"]["content_type"] == "image/webp"

        proxy = data["proxy"]
        assert proxy["origin"] == "managed"
        assert proxy["components"][0]["kind"] == "text"
        assert proxy["components"][0]["format"] == "md"
        assert proxy["technical"]["mediaType"] == "document"
        assert proxy["technical"]["size_bytes"] == len(SOURCE_TEXT)

        thumb = data["thumbnail"]
        assert thumb["components"][0]["format"] == "webp"
        assert thumb["technical"]["width"] == 512

        # Derived keys are tenant-first and identity-addressed.
        assert published["proxy.md"]["destination_uri"].startswith(
            "s3://derived-bucket/tenant/t-1/assets/a-1/representations/rep-"
        )

    def test_unknown_format_serves_as_plain_text(self, _fake_render):
        ctx = _ctx({}, subject_uri="s3://src/notes.weirdext")
        data = _data(_run(ctx))
        assert data["format"] == "weirdext"
        published = {p["name"]: p for p in ctx.s3.published}
        assert published["proxy.weirdext"]["content_type"].startswith("text/plain")

    def test_caption_formats_carry_their_content_type(self, _fake_render):
        ctx = _ctx({}, subject_uri="s3://src/episode.vtt")
        data = _data(_run(ctx))
        assert data["format"] == "vtt"
        published = {p["name"]: p for p in ctx.s3.published}
        assert published["proxy.vtt"]["content_type"].startswith("text/vtt")

    # SECURITY REGRESSION GUARD: /media/proxy/* is served from the SAME
    # CloudFront origin as the SPA, so a tenant-supplied HTML/XML file stored
    # with its native content type would execute on the app origin (stored
    # XSS — browsers also execute embedded XHTML script in XML documents).
    # Markup formats MUST be stored inert.
    @pytest.mark.parametrize("ext", ["html", "xml", "ttml", "dfxp", "itt"])
    def test_markup_formats_are_stored_inert(self, _fake_render, ext):
        ctx = _ctx({}, subject_uri=f"s3://src/evil.{ext}")
        data = _data(_run(ctx))
        assert data["format"] == ext
        published = {p["name"]: p for p in ctx.s3.published}
        content_type = published[f"proxy.{ext}"]["content_type"]
        assert content_type.startswith("text/plain"), (
            f"A .{ext} proxy stored as {content_type!r} executes on the app origin — "
            "markup formats must be stored as text/plain."
        )

    def test_unresolved_variable_in_format_falls_back_to_the_extension(self, _fake_render):
        ctx = _ctx({"format": "{{nodes.upstream.output.format}}"}, subject_uri="s3://src/notes.md")
        data = _data(_run(ctx))
        assert data["format"] == "md"

    def test_thumbnail_render_receives_config(self, _fake_render):
        ctx = _ctx({"thumbnail_dimension": 256, "thumbnail_lines": 10})
        _run(ctx)
        assert _fake_render["thumb_dim"] == 256
        assert _fake_render["max_lines"] == 10

    def test_missing_asset_id_raises(self):
        ctx = _ctx({}, subject_uri=None)
        ctx.subject = None
        ctx.subject_asset_ids = []
        with pytest.raises(ValueError, match="asset_id"):
            h.handler.__wrapped__(ctx, NodeInput(data={}))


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
        result = _run(_ctx({}))
        assert_output_matches_manifest(_data(result), _MANIFEST, label="proxy + thumbnail")
