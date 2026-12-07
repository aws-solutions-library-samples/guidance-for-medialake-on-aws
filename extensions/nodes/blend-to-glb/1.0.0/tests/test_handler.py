"""Unit tests for the blend-to-glb node handler.

Blender is injected via a fake (``_run_blender`` is monkeypatched) so the
tests run without the binary. S3 is the real :class:`S3Helpers` over a fake
client so the execution-prefix artifact contract is exercised for real.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
import subprocess

import pytest
from node_middleware import NodeContext, NodeInput
from node_middleware.s3_helpers import S3Helpers

import handler as h

_PREFIX = "executions/t-1/p-1/e-1/"


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeS3Client:
    def __init__(self) -> None:
        self.put_calls: list[dict] = []
        self.downloads: list[tuple[str, str, str]] = []

    def download_file(self, bucket: str, key: str, path: str) -> None:
        self.downloads.append((bucket, key, path))
        with open(path, "wb") as f:
            f.write(b"BLENDFILE")

    def put_object(self, **kwargs):
        self.put_calls.append(kwargs)
        return {}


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

    def __init__(self, uri: str = "s3://src/resolved.blend") -> None:
        self._uri = uri
        self.calls: list = []

    def resolve_subject(self, asset_id: str, *, accepts, **_kw):
        self.calls.append((asset_id, list(accepts)))
        return _FakeSubject(asset_id, self._uri)


def _ctx(
    config: dict, *, subject_uri: str | None = "s3://src/o.blend", asset_id: str = ASSET_ID
) -> NodeContext:
    s3 = S3Helpers(
        bucket="data-bucket",
        tenant_id="t-1",
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        s3_client=_FakeS3Client(),
        execution_prefix=_PREFIX,
    )
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="blend-to-glb",
        instance_id="n_blend01",
        version="1.0.0",
        config=config,
        s3=s3,
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix=_PREFIX,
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


@pytest.fixture()
def fake_blender(monkeypatch):
    """Fake blender run: writes the GLB at the path after '--'."""
    captured: dict = {}

    def _fake_run(args: list[str], *, timeout: int) -> subprocess.CompletedProcess:
        captured["args"] = args
        captured["timeout"] = timeout
        out_path = args[args.index("--") + 1]
        with open(out_path, "wb") as f:
            f.write(b"glTF-BINARY-CONVERTED")
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(h, "_run_blender", _fake_run)
    return captured


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


class TestHandler:
    def test_converts_and_writes_execution_artifact(self, fake_blender):
        ctx = _ctx({"asset_id": "asset-123"}, subject_uri="s3://src/scenes/car.blend")
        out = h.handler.__wrapped__(ctx, NodeInput(data={}))

        # Source downloaded; GLB written under the EXECUTION prefix (artifact),
        # never to the derived bucket — model-proxy owns the registered proxy.
        client = ctx.s3.client
        assert client.downloads[0][:2] == ("src", "scenes/car.blend")
        # put_bytes goes through the real S3Helpers prefix enforcement.
        glb_put = next(p for p in client.put_calls if p["Key"].endswith("converted.glb"))
        assert glb_put["Bucket"] == "data-bucket"
        assert glb_put["Key"].startswith(_PREFIX)
        assert "nodes/n_blend01/artifacts/" in glb_put["Key"]
        assert glb_put["ContentType"] == "model/gltf-binary"
        assert glb_put["Body"] == b"glTF-BINARY-CONVERTED"

        # Output contract: model-proxy chains off data.source_uri.
        assert out.data["asset_id"] == "asset-123"
        assert out.data["source_uri"].startswith(f"s3://data-bucket/{_PREFIX}")
        assert out.data["source_uri"].endswith("converted.glb")
        assert out.data["blend_source_uri"] == "s3://src/scenes/car.blend"
        assert out.data["glb"]["format"] == "glb"
        assert out.data["glb"]["size_bytes"] == len(b"glTF-BINARY-CONVERTED")

    def test_blender_invocation_shape(self, fake_blender):
        ctx = _ctx(
            {"asset_id": "a-1", "conversion_timeout_seconds": 300}, subject_uri="s3://src/x.blend"
        )
        h.handler.__wrapped__(ctx, NodeInput(data={}))
        args = fake_blender["args"]
        assert args[0] == "blender"
        assert "--background" in args
        assert "--factory-startup" in args
        assert "--python" in args
        assert args[args.index("--python") + 1].endswith("export_glb.py")
        assert fake_blender["timeout"] == 300

    def test_asset_id_from_ingest_detail(self, fake_blender):
        ctx = _ctx({})
        out = h.handler.__wrapped__(
            ctx,
            NodeInput(data={"detail": {"asset_id": "a-from-detail", "uri": "s3://src/o.blend"}}),
        )
        assert out.data["asset_id"] == "a-from-detail"


# ---------------------------------------------------------------------------
# Failure modes
# ---------------------------------------------------------------------------


class TestFailures:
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

    def test_non_blend_source_raises(self, fake_blender):
        ctx = _ctx({"asset_id": "a-1"}, subject_uri="s3://src/model.obj")
        with pytest.raises(ValueError, match="blend-to-glb converts"):
            h.handler.__wrapped__(ctx, NodeInput(data={}))

    def test_blender_failure_raises_with_output_tail(self, monkeypatch):
        monkeypatch.setattr(
            h,
            "_run_blender",
            lambda args, *, timeout: subprocess.CompletedProcess(
                args=args, returncode=1, stdout="", stderr="Error: file corrupt"
            ),
        )
        ctx = _ctx({"asset_id": "a-1"}, subject_uri="s3://src/o.blend")
        with pytest.raises(RuntimeError, match="file corrupt"):
            h.handler.__wrapped__(ctx, NodeInput(data={}))

    def test_empty_glb_output_raises(self, monkeypatch):
        def _fake_run(args, *, timeout):
            out_path = args[args.index("--") + 1]
            with open(out_path, "wb"):
                pass  # zero-byte output
            return subprocess.CompletedProcess(args=args, returncode=0, stdout="", stderr="")

        monkeypatch.setattr(h, "_run_blender", _fake_run)
        ctx = _ctx({"asset_id": "a-1"}, subject_uri="s3://src/o.blend")
        with pytest.raises(RuntimeError, match="produced no GLB"):
            h.handler.__wrapped__(ctx, NodeInput(data={}))

    def test_missing_source_raises(self, fake_blender, monkeypatch):
        """No resolvable source at all: no subject, no accessor, no config override."""
        monkeypatch.delenv("CONTENT_BUCKET", raising=False)
        ctx = _ctx({"asset_id": "a-1"}, subject_uri=None)
        ctx.assets = None
        with pytest.raises(h.MissingSourceError):
            h.handler.__wrapped__(ctx, NodeInput(data={}))


# ---------------------------------------------------------------------------
# Source resolution (parity with office-to-pdf)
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
                {"source_uri": "s3://b/explicit.blend"}, {}, ASSET_ID, "t-1", ctx=ctx
            )
            == "s3://b/explicit.blend"
        )

    def test_config_source_uri_must_be_an_s3_uri(self):
        ctx = _ctx({})
        with pytest.raises(ValueError, match="must be an s3:// URI"):
            h.resolve_source_uri(
                {"source_uri": "https://example.com/x"}, {}, ASSET_ID, "t-1", ctx=ctx
            )

    def test_uses_the_middleware_resolved_subject(self):
        ctx = _ctx({}, subject_uri="s3://b/subject.blend")
        assert h.resolve_source_uri({}, {}, ASSET_ID, "t-1", ctx=ctx) == "s3://b/subject.blend"
        assert ctx.assets.calls == [], "already resolved; do not resolve a second time"

    def test_resolves_an_explicit_asset_id_that_is_not_the_subject(self):
        ctx = _ctx({}, subject_uri="s3://b/subject.blend")
        assert h.resolve_source_uri({}, {}, "a-other", "t-1", ctx=ctx) == "s3://src/resolved.blend"
        assert ctx.assets.calls == [("a-other", list(h.SOURCE_ACCEPTS))]

    def test_a_payload_location_is_IGNORED(self):
        """The behaviour this refactor exists to remove.

        A URI on an event is a cached authorization and storage decision: it goes
        stale, it encodes a storage class that may since have become Glacier, and
        it is only present when the trigger happened to be an ingest. Two
        pipelines differing only in their trigger behaved differently because of
        exactly this fallback chain.
        """
        ctx = _ctx({}, subject_uri="s3://b/subject.blend")
        payload = {
            "detail": {
                "uri": "s3://stale/from-detail.blend",
                "location": {"uri": "s3://stale/from-location.blend"},
                "storage_location": {"uri": "s3://stale/from-storage.blend"},
            },
            "s3_uri": "s3://stale/from-data.blend",
            "bucket": "stale",
            "key": "nope.blend",
        }
        assert h.resolve_source_uri({}, payload, ASSET_ID, "t-1", ctx=ctx) == "s3://b/subject.blend"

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
            h.resolve_source_uri(
                {}, {"detail": {"uri": "s3://stale/x.blend"}}, "a-9", "t-9", ctx=ctx
            )
        message = str(exc.value)
        assert "a-9" in message
        assert "t-9" in message
        assert "does NOT read a location off the" in message


# ---------------------------------------------------------------------------
# The declared output_schema holds against the real handler (both directions)
# ---------------------------------------------------------------------------

from pathlib import Path  # noqa: E402

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


def test_the_declaration_matches_the_handler(fake_blender):
    ctx = _ctx({"asset_id": "asset-123"}, subject_uri="s3://src/scenes/car.blend")
    out = h.handler.__wrapped__(ctx, NodeInput(data={}))
    assert_output_matches_manifest(out.data, _MANIFEST, label="convert")
