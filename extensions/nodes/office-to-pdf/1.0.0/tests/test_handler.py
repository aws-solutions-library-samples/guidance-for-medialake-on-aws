"""Unit tests for the office-to-pdf node handler.

LibreOffice is injected via a fake (``_run_soffice`` is monkeypatched) so the
tests run without the binary. S3 is a fake client capturing download_file /
put_object calls.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
import os
import subprocess

import pytest
from node_middleware import NodeContext, NodeInput

import handler as h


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
            f.write(b"OFFICEDOC")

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

    def __init__(self, uri: str = "s3://src/resolved.docx") -> None:
        self._uri = uri
        self.calls: list = []

    def resolve_subject(self, asset_id: str, *, accepts, **_kw):
        self.calls.append((asset_id, list(accepts)))
        return _FakeSubject(asset_id, self._uri)


def _ctx(
    config: dict, *, subject_uri: str | None = "s3://src/o.docx", asset_id: str = ASSET_ID
) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="office-to-pdf",
        instance_id="n_off0001",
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


@pytest.fixture()
def fake_soffice(monkeypatch):
    """Fake soffice run: writes '<stem>.pdf' into --outdir like the real one."""
    captured: dict = {}

    def _fake_run(args: list[str], *, timeout: int) -> subprocess.CompletedProcess:
        captured["args"] = args
        captured["timeout"] = timeout
        out_dir = args[args.index("--outdir") + 1]
        src = args[-1]
        stem = os.path.splitext(os.path.basename(src))[0]
        with open(os.path.join(out_dir, f"{stem}.pdf"), "wb") as f:
            f.write(b"%PDF-CONVERTED")
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(h, "_run_soffice", _fake_run)
    return captured


# ---------------------------------------------------------------------------
# Handler happy path
# ---------------------------------------------------------------------------


class TestHandler:
    def test_converts_and_writes_pdf_component(self, fake_soffice):
        ctx = _ctx({"asset_id": "asset-123"}, subject_uri="s3://src/report.docx")
        out = h.handler.__wrapped__(ctx, NodeInput(data={}))

        # soffice invoked headless with convert-to pdf.
        args = fake_soffice["args"]
        assert args[0] == "soffice"
        assert "--headless" in args
        assert "pdf" in args[args.index("--convert-to") + 1]
        assert fake_soffice["timeout"] == h.DEFAULT_TIMEOUT_SECONDS

        # One managed PDF published via stage-then-copy.
        assert ctx.s3.client.downloads[0][:2] == ("src", "report.docx")
        assert len(ctx.s3.published) == 1
        pub = ctx.s3.published[0]
        assert pub["instance_id"] == "n_off0001"
        assert pub["name"] == "document.pdf"
        assert pub["content_type"] == "application/pdf"
        assert pub["destination_uri"].startswith(
            "s3://derived-bucket/tenant/t-1/assets/asset-123/representations/"
        )
        assert pub["destination_uri"].endswith("/document.pdf")
        assert pub["body"] == b"%PDF-CONVERTED"
        # No raw writes — the raw client is for reads only.
        assert ctx.s3.client.put_calls == []

        # Output carries a ready-to-register component + chain fields.
        assert out.data["asset_id"] == "asset-123"
        assert out.data["source_uri"] == "s3://src/report.docx"
        pdf = out.data["pdf"]
        assert pdf["origin"] == "managed"
        assert pdf["components"][0]["kind"] == "document"
        assert pdf["components"][0]["format"] == "pdf"
        assert pdf["technical"]["mediaType"] == "document"
        assert pdf["technical"]["source_format"] == "docx"
        # document-proxy consumes output.pdf.uri — must be the derived object.
        assert pdf["uri"] == pub["destination_uri"]

    @pytest.mark.parametrize("ext", ["docx", "xlsx", "pptx", "odt", "rtf"])
    def test_supported_formats_accepted(self, fake_soffice, ext):
        ctx = _ctx({"asset_id": "a-1"}, subject_uri=f"s3://src/f.{ext}")
        out = h.handler.__wrapped__(ctx, NodeInput(data={}))
        assert out.data["pdf"]["technical"]["source_format"] == ext

    def test_unsupported_format_raises(self, fake_soffice):
        ctx = _ctx({"asset_id": "a-1"}, subject_uri="s3://src/f.pages")
        with pytest.raises(ValueError, match="Unsupported office source format"):
            h.handler.__wrapped__(ctx, NodeInput(data={}))

    def test_asset_id_from_ingest_detail(self, fake_soffice):
        ctx = _ctx({})
        out = h.handler.__wrapped__(
            ctx,
            NodeInput(data={"detail": {"asset_id": "a-from-detail", "uri": "s3://src/f.docx"}}),
        )
        assert out.data["asset_id"] == "a-from-detail"

    def test_soffice_failure_raises_with_output_tail(self, monkeypatch):
        monkeypatch.setattr(
            h,
            "_run_soffice",
            lambda args, *, timeout: subprocess.CompletedProcess(
                args=args, returncode=77, stdout="", stderr="soffice: cannot open"
            ),
        )
        ctx = _ctx({"asset_id": "a-1"}, subject_uri="s3://src/f.docx")
        with pytest.raises(RuntimeError, match="cannot open"):
            h.handler.__wrapped__(ctx, NodeInput(data={}))

    def test_missing_pdf_output_raises(self, monkeypatch):
        # soffice exits 0 but produces nothing (a real LibreOffice failure mode).
        monkeypatch.setattr(
            h,
            "_run_soffice",
            lambda args, *, timeout: subprocess.CompletedProcess(
                args=args, returncode=0, stdout="", stderr=""
            ),
        )
        ctx = _ctx({"asset_id": "a-1"}, subject_uri="s3://src/f.docx")
        with pytest.raises(RuntimeError, match="produced no PDF"):
            h.handler.__wrapped__(ctx, NodeInput(data={}))


# ---------------------------------------------------------------------------
# 1.0.1: the handler's output is held to the manifest
# ---------------------------------------------------------------------------

from pathlib import Path  # noqa: E402

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


class TestOutputContract:
    def test_happy_path_matches_the_declared_schema(self, fake_soffice):
        ctx = _ctx({"asset_id": "asset-123"}, subject_uri="s3://src/report.docx")
        out = h.handler.__wrapped__(ctx, NodeInput(data={}))
        assert_output_matches_manifest(out.data, _MANIFEST, label="pdf")

    def test_the_component_is_root_addressed(self, fake_soffice):
        ctx = _ctx({"asset_id": "asset-123"}, subject_uri="s3://src/report.docx")
        out = h.handler.__wrapped__(ctx, NodeInput(data={}))
        pdf = next(v for v in out.data.values() if isinstance(v, dict) and v.get("components"))
        assert pdf["components"][0]["locations"] == [
            {"rootId": "managed:derived", "key": pdf["key"]}
        ]


def test_the_manifest_names_no_payload_location_fallback() -> None:
    """The descriptions used to promise a location read off the upstream payload, which the
    handler stopped doing; an author who trusted them wired a payload the node ignores."""
    import json
    import pathlib

    manifest = json.loads(
        (pathlib.Path(__file__).resolve().parents[1] / "node-manifest.json").read_text()
    )
    descriptions = [
        h.get("description", "")
        for side in ("inputs", "outputs")
        for h in manifest["connections"][side]
    ] + [p.get("description", "") for p in manifest["parameters"]]
    for stale in ("detail.uri", "location.uri", "bucket+key"):
        assert not [d for d in descriptions if stale in d], stale
