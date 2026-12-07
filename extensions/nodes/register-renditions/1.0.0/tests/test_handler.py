"""register-renditions 1.0.0 handler tests.

The node's job is two side effects per rendition (a copy to the Derived bucket and
a registration) plus an output the next step can address. Fakes stand in for S3,
the asset accessor and the service HTTP client; every test asserts on what was
sent to them, not on logging.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from handler import (  # noqa: E402
    derived_object_key,
    handler,
    rendition_filename,
    rendition_representation_id,
    rendition_technical,
)
from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)
from node_middleware import NodeContext, NodeInput, NodePermanentError  # noqa: E402

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _S3Client:
    def __init__(self, *, fail_code: str | None = None) -> None:
        self.copies: list[dict[str, Any]] = []
        self.fail_code = fail_code

    def copy(self, source: dict, bucket: str, key: str, ExtraArgs: dict | None = None) -> None:
        if self.fail_code:
            from botocore.exceptions import ClientError

            raise ClientError({"Error": {"Code": self.fail_code, "Message": "x"}}, "CopyObject")
        self.copies.append({"source": source, "bucket": bucket, "key": key, "extra": ExtraArgs})

    def head_object(self, Bucket: str, Key: str) -> dict:
        return {"ContentLength": 123_456}


class _S3:
    def __init__(self, client: _S3Client) -> None:
        self.client = client


class _Assets:
    def location(self, uri, **kwargs):
        """Root-addressed Location, as the real accessor builds it (test buckets)."""
        from medialake_node_core.locations import StorageRoots

        bucket = uri[len("s3://") :].split("/", 1)[0]
        root = "managed:derived" if "derived" in bucket else "managed:pipeline-data"
        return StorageRoots(buckets={root: bucket}).location(uri, **kwargs)

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def register_representation(self, asset_id: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append({"asset_id": asset_id, **kwargs})
        return {
            "asset_id": asset_id,
            "representation_id": kwargs.get("representation_id") or f"rep-{len(self.calls)}",
            "version_id": "ver-1",
            "purposes": kwargs.get("purposes", []),
        }


class _Response:
    def __init__(self, status: int, body: dict) -> None:
        self.status_code = status
        self._body = body

    def json(self) -> dict:
        return self._body


class _Http:
    def __init__(self, responses: list[_Response] | None = None) -> None:
        self.posts: list[tuple[str, dict]] = []
        self._responses = list(responses or [])

    def post(self, url: str, json: dict) -> _Response:  # noqa: A002 — mirrors requests
        self.posts.append((url, json))
        if self._responses:
            return self._responses.pop(0)
        if url.endswith("/v1/assets"):
            n = len([p for p in self.posts if p[0].endswith("/v1/assets")])
            return _Response(
                201,
                {
                    "data": {
                        "decision": "new_asset",
                        "assetId": f"asset-new-{n}",
                        "representationId": f"rep-new-{n}",
                    }
                },
            )
        return _Response(201, {"data": {"id": "edge-1"}})


def _ctx(
    config: dict[str, Any], *, s3: _S3Client | None = None, assets: Any = None, http: Any = None
):
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p1",
        execution_id="exec-1",
        instance_id="n_register",
        correlation_id="c1",
        node_id="register-renditions",
        version="1.0.0",
        node_run_id="nr-77",
        config=config,
        assets=assets if assets is not None else _Assets(),
        logger=logging.getLogger("test-register-renditions"),
        data_bucket="data",
        derived_bucket="derived",
        execution_prefix="executions/t1/p1/exec-1/",
        s3=_S3(s3 or _S3Client()),
    )
    ctx.http = http if http is not None else _Http()
    return ctx


def _output(index: int, ratio: str, framing: dict | None = None) -> dict[str, Any]:
    return {
        "index": index,
        "kind": "reframed_video",
        "name": f"social_{ratio}",
        "uri": f"s3://data/executions/exec-1/nodes/n_submit/mediaconvert/outputs/0{index}_social_{ratio}/match_social_{ratio}.mp4",
        "bucket": "data",
        "container": "MP4",
        "content_type": "video/mp4",
        "codec": "H264",
        "aspect_ratio": ratio,
        "resolution": "1080",
        "width": 1080 if ratio != "16x9" else 1920,
        "height": 1920 if ratio == "9x16" else 1080,
        "framing": framing or {"kind": "center_crop"},
        "framing_label": (framing or {"kind": "center_crop"})["kind"],
        "crop": None,
        "max_bitrate_kbps": 8000,
        "rate_control": "QVBR",
        "audio_codec": "AAC",
    }


def _completion(outputs: list[dict[str, Any]], **extra: Any) -> NodeInput:
    return NodeInput(
        data={
            "job_id": "job-9",
            "asset_id": "asset-42",
            "source_asset_id": "asset-42",
            "source_representation_id": "rep-src",
            "outputs": outputs,
            "output_count": len(outputs),
            "representations": [],
            "representation_count": 0,
            **extra,
        }
    )


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


class TestHelpers:
    def test_representation_id_is_deterministic_per_run_and_index(self):
        a = rendition_representation_id("nr-77", 0)
        assert a == rendition_representation_id("nr-77", 0)
        assert a != rendition_representation_id("nr-77", 1)
        assert a != rendition_representation_id("nr-78", 0)
        assert a.startswith("rep-rf-")

    def test_derived_key_is_tenant_first_identity_addressed(self):
        assert (
            derived_object_key("t1", "asset-42", "rep-rf-abc", "reframe_9x16.mp4")
            == "tenant/t1/assets/asset-42/representations/rep-rf-abc/v1/reframe_9x16.mp4"
        )

    def test_filename_carries_the_ratio(self):
        assert rendition_filename(_output(0, "9x16")) == "reframe_9x16.mp4"
        assert rendition_filename(_output(0, "1.91x1")) == "reframe_1_91x1.mp4"

    def test_technical_carries_the_reframe_block(self):
        technical = rendition_technical(
            _output(0, "9x16", {"kind": "anchored_crop", "anchor": "left"})
            | {"crop": {"X": 0, "Y": 0, "Width": 606, "Height": 1080}}
        )
        assert technical["aspectRatio"] == "9x16"
        assert technical["reframe"]["aspectRatio"] == "9x16"
        assert technical["reframe"]["framing"] == {"kind": "anchored_crop", "anchor": "left"}
        assert technical["reframe"]["crop"] == {"X": 0, "Y": 0, "Width": 606, "Height": 1080}
        assert technical["reframe"]["source"] == "anchor"
        assert (
            rendition_technical(_output(0, "1x1", {"kind": "smart_crop"}))["reframe"]["source"]
            == "inference"
        )
        assert (
            rendition_technical(
                _output(0, "1x1", {"kind": "crop_plan", "source": "manual", "boxes": []})
            )["reframe"]["source"]
            == "manual"
        )


class TestClipWindow:
    """1.0.1: a rendition cut from a segment records the window it covers."""

    def test_the_completions_clip_lands_on_the_reframe_block(self):
        clip = {
            "start_ms": 3000,
            "end_ms": 5500,
            "start_timecode": "00:00:03:00",
            "end_timecode": "00:00:05:12",
        }
        technical = rendition_technical(_output(0, "9x16"), clip)
        assert technical["reframe"]["clip"] == {"startMs": 3000, "endMs": 5500}

    def test_a_whole_asset_rendition_has_no_clip(self):
        assert "clip" not in rendition_technical(_output(0, "9x16"))["reframe"]
        assert "clip" not in rendition_technical(_output(0, "9x16"), None)["reframe"]

    def test_a_malformed_clip_is_ignored_rather_than_half_recorded(self):
        for bad in (
            {"start_ms": 5},
            {"start_ms": "3000", "end_ms": 5500},
            {"start_ms": 5500, "end_ms": 3000},
            "x",
        ):
            assert "clip" not in rendition_technical(_output(0, "9x16"), bad)["reframe"]

    def test_the_registered_representation_carries_the_window(self):
        s3, assets = _S3Client(), _Assets()
        ctx = _ctx({"save_as": "representation", "label": "Register"}, s3=s3, assets=assets)
        handler.__wrapped__(
            ctx,
            _completion([_output(0, "9x16")], clip={"start_ms": 3000, "end_ms": 5500}),
        )
        assert assets.calls[0]["technical"]["reframe"]["clip"] == {"startMs": 3000, "endMs": 5500}


# ---------------------------------------------------------------------------
# representation mode
# ---------------------------------------------------------------------------


class TestRepresentationMode:
    def test_copies_each_rendition_to_derived_and_registers_it(self):
        s3 = _S3Client()
        assets = _Assets()
        ctx = _ctx({"save_as": "representation", "label": "Register"}, s3=s3, assets=assets)
        out = handler.__wrapped__(ctx, _completion([_output(0, "9x16"), _output(1, "1x1")]))

        assert len(s3.copies) == 2
        first = s3.copies[0]
        assert first["source"] == {
            "Bucket": "data",
            "Key": "executions/exec-1/nodes/n_submit/mediaconvert/outputs/00_social_9x16/match_social_9x16.mp4",
        }
        assert first["bucket"] == "derived"
        rep0 = rendition_representation_id("nr-77", 0)
        assert (
            first["key"] == f"tenant/t1/assets/asset-42/representations/{rep0}/v1/reframe_9x16.mp4"
        )
        assert first["extra"] == {"ContentType": "video/mp4"}

        assert len(assets.calls) == 2
        call = assets.calls[0]
        assert call["asset_id"] == "asset-42"
        assert call["purposes"] == ["proxy/reframe"]
        assert call["structure"] == "single_file"
        assert call["representation_id"] == rep0
        assert call["derived_from"] == {"representationId": "rep-src"}
        assert call["size_bytes"] == 123_456
        # Root-addressed (1.0.2): the Derived bucket is managed:derived.
        assert call["components"][0]["locations"][0] == {
            "rootId": "managed:derived",
            "key": first["key"],
        }
        assert call["technical"]["reframe"]["aspectRatio"] == "9x16"

        data = out.data
        assert data["representation_count"] == 2
        assert data["save_as"] == "representation"
        assert [r["aspect_ratio"] for r in data["representations"]] == ["9x16", "1x1"]
        assert data["representations"][0]["asset_id"] == "asset-42"
        assert data["representations"][0]["representation_id"] == rep0
        assert data["representations"][0]["uri"].startswith("s3://derived/")

    def test_output_matches_the_manifest_declaration(self):
        ctx = _ctx({"save_as": "representation"})
        out = handler.__wrapped__(ctx, _completion([_output(0, "9x16")]))
        assert_output_matches_manifest(
            out.data,
            _MANIFEST,
            handle="representations",
            label="representation",
            # Only a derived asset has a parent and a title of its own.
            absent_ok=["representations[].parent_asset_id", "representations[].title"],
        )

    def test_custom_purpose(self):
        assets = _Assets()
        ctx = _ctx({"save_as": "representation", "purpose": "proxy/web"}, assets=assets)
        handler.__wrapped__(ctx, _completion([_output(0, "1x1")]))
        assert assets.calls[0]["purposes"] == ["proxy/web"]

    def test_bad_purpose_spelling_is_permanent(self):
        ctx = _ctx({"save_as": "representation", "purpose": "viewing_proxy"})
        with pytest.raises(NodePermanentError, match="type/subtype"):
            handler.__wrapped__(ctx, _completion([_output(0, "1x1")]))

    def test_no_outputs_is_an_empty_success(self):
        s3 = _S3Client()
        ctx = _ctx({"save_as": "representation"}, s3=s3)
        out = handler.__wrapped__(ctx, _completion([]))
        assert out.data["representation_count"] == 0 and out.data["representations"] == []
        assert s3.copies == []

    def test_non_reframed_entries_are_ignored(self):
        """A mixed completion also lists proxy_video entries under outputs in some shapes."""
        assets = _Assets()
        ctx = _ctx({}, assets=assets)
        outputs = [_output(0, "9x16"), {**_output(1, "1x1"), "kind": "proxy_video"}]
        out = handler.__wrapped__(ctx, _completion(outputs))
        assert out.data["representation_count"] == 1
        assert assets.calls[0]["technical"]["aspectRatio"] == "9x16"

    def test_missing_asset_id_is_permanent(self):
        ctx = _ctx({})
        payload = NodeInput(data={"outputs": [_output(0, "9x16")]})
        with pytest.raises(NodePermanentError, match="parent asset"):
            handler.__wrapped__(ctx, payload)

    def test_config_asset_id_wins_over_payload(self):
        assets = _Assets()
        ctx = _ctx({"asset_id": "asset-override"}, assets=assets)
        handler.__wrapped__(ctx, _completion([_output(0, "9x16")]))
        assert assets.calls[0]["asset_id"] == "asset-override"

    def test_missing_derived_bucket_is_permanent(self):
        ctx = _ctx({})
        ctx.derived_bucket = ""
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DERIVED_BUCKET", None)
            with pytest.raises(NodePermanentError, match="DERIVED_BUCKET"):
                handler.__wrapped__(ctx, _completion([_output(0, "9x16")]))

    def test_source_object_gone_is_permanent(self):
        ctx = _ctx({}, s3=_S3Client(fail_code="NoSuchKey"))
        with pytest.raises(NodePermanentError, match="Cannot copy"):
            handler.__wrapped__(ctx, _completion([_output(0, "9x16")]))

    def test_s3_hiccup_is_transient(self):
        from node_middleware import NodeTransientError

        ctx = _ctx({}, s3=_S3Client(fail_code="SlowDown"))
        with pytest.raises(NodeTransientError):
            handler.__wrapped__(ctx, _completion([_output(0, "9x16")]))

    def test_bad_save_as_is_permanent(self):
        ctx = _ctx({"save_as": "sidecar"})
        with pytest.raises(NodePermanentError, match="save_as"):
            handler.__wrapped__(ctx, _completion([_output(0, "9x16")]))

    def test_retry_registers_the_same_representation(self):
        """Same run, same index → same rep id and Derived key, so the service reaffirms."""
        a1, a2 = _Assets(), _Assets()
        handler.__wrapped__(_ctx({}, assets=a1), _completion([_output(0, "9x16")]))
        handler.__wrapped__(_ctx({}, assets=a2), _completion([_output(0, "9x16")]))
        assert a1.calls[0]["representation_id"] == a2.calls[0]["representation_id"]
        assert a1.calls[0]["components"] == a2.calls[0]["components"]


# ---------------------------------------------------------------------------
# new_asset mode
# ---------------------------------------------------------------------------


class TestNewAssetMode:
    def test_registers_an_asset_and_links_it_derived_from_the_parent(self):
        http = _Http()
        assets = _Assets()
        with patch.dict(os.environ, {"ASSET_SERVICE_URL": "https://api.example.test"}):
            ctx = _ctx(
                {"save_as": "new_asset", "parent_title": "Match highlights"},
                http=http,
                assets=assets,
            )
            out = handler.__wrapped__(ctx, _completion([_output(0, "9x16")]))

        assert assets.calls == []  # no representation on the parent
        urls = [u for u, _ in http.posts]
        assert urls == [
            "https://api.example.test/v1/assets",
            "https://api.example.test/v1/assets/asset-new-1/relationships",
        ]
        register_body = http.posts[0][1]
        assert register_body["source"] == "pipeline"
        assert register_body["storageLocation"]["rootId"] == "managed:derived"
        assert register_body["storageLocation"]["key"].startswith("tenant/t1/assets/asset-42/")
        assert "uri" not in register_body["storageLocation"]
        assert register_body["classification"] == {
            "mediaType": "video",
            "format": "mp4",
            "grouping": "standalone",
        }
        assert register_body["title"] == "Match highlights — 9:16"
        assert register_body["dedupStrategy"] == "independent_copy"
        assert register_body["producedBy"] == {
            "kind": "node_run",
            "pipelineRunId": "exec-1",
            "nodeRunId": "nr-77",
        }
        assert "origin" not in register_body["storageLocation"]  # strict request model

        edge_body = http.posts[1][1]
        assert edge_body["targetAssetId"] == "asset-42"
        assert edge_body["type"] == "DERIVED_FROM"
        assert edge_body["metadata"]["aspectRatio"] == "9x16"
        assert edge_body["metadata"]["sourceRepresentationId"] == "rep-src"

        rep = out.data["representations"][0]
        assert rep["asset_id"] == "asset-new-1"
        assert rep["parent_asset_id"] == "asset-42"
        assert rep["representation_id"] == "rep-new-1"
        assert rep["purposes"] == ["source/original"]
        assert rep["save_as"] == "new_asset"
        assert out.data["save_as"] == "new_asset"

    def test_title_falls_back_without_a_parent_title(self):
        http = _Http()
        with patch.dict(os.environ, {"ASSET_SERVICE_URL": "https://api.example.test"}):
            ctx = _ctx({"save_as": "new_asset"}, http=http)
            handler.__wrapped__(ctx, _completion([_output(0, "1x1")]))
        assert http.posts[0][1]["title"] == "Reframed 1:1"

    def test_service_4xx_is_permanent_and_5xx_transient(self):
        from node_middleware import NodeTransientError

        with patch.dict(os.environ, {"ASSET_SERVICE_URL": "https://api.example.test"}):
            http = _Http([_Response(422, {"error": {"message": "bad classification"}})])
            with pytest.raises(NodePermanentError, match="bad classification"):
                handler.__wrapped__(
                    _ctx({"save_as": "new_asset"}, http=http), _completion([_output(0, "1x1")])
                )
            http = _Http([_Response(503, {})])
            with pytest.raises(NodeTransientError):
                handler.__wrapped__(
                    _ctx({"save_as": "new_asset"}, http=http), _completion([_output(0, "1x1")])
                )

    def test_missing_asset_service_url_is_permanent(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ASSET_SERVICE_URL", None)
            with pytest.raises(NodePermanentError, match="ASSET_SERVICE_URL"):
                handler.__wrapped__(
                    _ctx({"save_as": "new_asset"}), _completion([_output(0, "1x1")])
                )

    def test_output_matches_the_manifest_declaration(self):
        with patch.dict(os.environ, {"ASSET_SERVICE_URL": "https://api.example.test"}):
            out = handler.__wrapped__(
                _ctx({"save_as": "new_asset"}), _completion([_output(0, "9x16")])
            )
        assert_output_matches_manifest(
            out.data, _MANIFEST, handle="representations", label="new_asset"
        )
