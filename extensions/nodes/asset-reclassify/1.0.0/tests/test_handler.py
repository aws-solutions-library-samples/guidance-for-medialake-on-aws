"""Tests for the asset-reclassify node.

The behaviours that matter: an upstream verdict wins over a static literal, the
closed mediaType vocabulary is enforced before any HTTP call, the "only if
currently other" guard is delegated to the server, and an inconclusive judgement
skips rather than failing the run.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import sys

import pytest
from node_middleware import NodeContext, NodeInput

# Load under a node-unique module name: every node ships a top-level ``handler``
# module and Python caches that name in sys.modules, so a combined test session
# would otherwise bind this suite to whichever node imported first.
_HANDLER_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "src", "handler.py")
)
_MODULE_NAME = "asset_reclassify_handler_1_0_0"
_spec = importlib.util.spec_from_file_location(_MODULE_NAME, _HANDLER_PATH)
assert _spec is not None and _spec.loader is not None
h = importlib.util.module_from_spec(_spec)
sys.modules[_MODULE_NAME] = h
_spec.loader.exec_module(h)


class _FakeAssets:
    """Records reclassify_asset calls and returns a canned result."""

    def __init__(self, result: dict | None = None) -> None:
        self.calls: list[dict] = []
        self.result = result or {
            "asset_id": "a-1",
            "media_type": "image",
            "previous_media_type": "other",
            "changed": True,
            "skipped": False,
            "skipped_reason": "",
        }

    def reclassify_asset(self, **kwargs):
        self.calls.append(kwargs)
        return self.result


def _ctx(config: dict, assets: _FakeAssets | None = None) -> NodeContext:
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="asset-reclassify",
        instance_id="n_recl0001",
        version="1.0.0",
        config=config,
        assets=assets or _FakeAssets(),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
    )


def _run(config: dict, data: dict, assets: _FakeAssets | None = None):
    fake = assets or _FakeAssets()
    ctx = _ctx(config, fake)
    return fake, h.handler.__wrapped__(ctx, NodeInput(data=data))


class TestDig:
    def test_reads_nested_path(self):
        assert h.dig({"a": {"b": {"c": 7}}}, "a.b.c") == 7

    def test_missing_path_is_none(self):
        assert h.dig({"a": {}}, "a.b.c") is None

    def test_empty_path_is_none(self):
        assert h.dig({"a": 1}, "") is None

    def test_non_dict_midway_is_none(self):
        assert h.dig({"a": 5}, "a.b") is None


class TestAssetIdResolution:
    def test_config_wins(self):
        fake, out = _run(
            {"assetId": "cfg-asset", "mediaType": "image"},
            {"detail": {"asset_id": "payload-asset"}},
        )
        assert fake.calls[0]["asset_id"] == "cfg-asset"

    def test_falls_back_to_detail(self):
        fake, out = _run({"mediaType": "image"}, {"detail": {"asset_id": "a-detail"}})
        assert fake.calls[0]["asset_id"] == "a-detail"

    def test_falls_back_to_top_level(self):
        fake, out = _run({"mediaType": "image"}, {"asset_id": "a-top"})
        assert fake.calls[0]["asset_id"] == "a-top"

    def test_unresolved_template_is_ignored(self):
        fake, out = _run(
            {"assetId": "{{nodes.x.output.asset_id}}", "mediaType": "image"},
            {"asset_id": "a-real"},
        )
        assert fake.calls[0]["asset_id"] == "a-real"

    def test_missing_asset_id_raises(self):
        with pytest.raises(ValueError, match="asset_id"):
            _run({"mediaType": "image"}, {})


class TestMediaTypeResolution:
    def test_literal_config(self):
        assert h.resolve_media_type({"mediaType": "document"}, {}) == ("document", "config")

    def test_case_insensitive(self):
        assert h.resolve_media_type({"mediaType": "IMAGE"}, {})[0] == "image"

    def test_source_path_wins_over_literal(self):
        """An upstream verdict must beat the static default."""
        resolved, origin = h.resolve_media_type(
            {"mediaType": "other", "mediaTypeSourcePath": "verdict.media_type"},
            {"verdict": {"media_type": "document"}},
        )
        assert resolved == "document"
        assert origin == "source_path"

    def test_source_path_absent_falls_back_to_literal(self):
        resolved, origin = h.resolve_media_type(
            {"mediaType": "image", "mediaTypeSourcePath": "verdict.media_type"}, {}
        )
        assert resolved == "image"
        assert origin == "config"

    def test_illegal_source_path_value_does_not_fall_back(self):
        """A bad verdict must not be silently masked by the literal default."""
        resolved, origin = h.resolve_media_type(
            {"mediaType": "image", "mediaTypeSourcePath": "verdict.media_type"},
            {"verdict": {"media_type": "hologram"}},
        )
        assert resolved is None
        assert origin == "unresolved"

    def test_illegal_literal_is_rejected(self):
        assert h.resolve_media_type({"mediaType": "hologram"}, {})[0] is None

    @pytest.mark.parametrize("media_type", sorted(h.MEDIA_TYPES))
    def test_every_closed_type_resolves(self, media_type):
        assert h.resolve_media_type({"mediaType": media_type}, {})[0] == media_type


class TestGuard:
    def test_only_if_other_is_sent_by_default(self):
        """The guard is delegated to the server so it cannot race a concurrent write."""
        fake, _ = _run({"assetId": "a-1", "mediaType": "image"}, {})
        assert fake.calls[0]["only_if"] == ["other"]

    def test_guard_can_be_disabled(self):
        fake, _ = _run(
            {"assetId": "a-1", "mediaType": "image", "onlyIfCurrentlyOther": False}, {}
        )
        assert fake.calls[0]["only_if"] is None

    def test_server_skip_is_surfaced(self):
        assets = _FakeAssets(
            {
                "asset_id": "a-1",
                "media_type": "video",
                "previous_media_type": "video",
                "changed": False,
                "skipped": True,
                "skipped_reason": "current mediaType 'video' is not in the allowed set",
            }
        )
        _, out = _run({"assetId": "a-1", "mediaType": "image"}, {}, assets)
        assert out.data["skipped"] is True
        assert out.data["changed"] is False


class TestReasonAndConfidence:
    def test_literal_reason(self):
        fake, _ = _run({"assetId": "a-1", "mediaType": "image", "reason": "because"}, {})
        assert fake.calls[0]["reason"] == "because"

    def test_reason_source_path_wins(self):
        fake, _ = _run(
            {
                "assetId": "a-1",
                "mediaType": "image",
                "reason": "static",
                "reasonSourcePath": "verdict.reason",
            },
            {"verdict": {"reason": "from upstream"}},
        )
        assert fake.calls[0]["reason"] == "from upstream"

    def test_confidence_from_source_path(self):
        fake, _ = _run(
            {"assetId": "a-1", "mediaType": "image", "confidenceSourcePath": "verdict.confidence"},
            {"verdict": {"confidence": 0.91}},
        )
        assert fake.calls[0]["confidence"] == pytest.approx(0.91)

    def test_out_of_range_confidence_is_dropped(self):
        fake, _ = _run(
            {"assetId": "a-1", "mediaType": "image", "confidenceSourcePath": "verdict.confidence"},
            {"verdict": {"confidence": 4.2}},
        )
        assert fake.calls[0]["confidence"] is None

    def test_boolean_confidence_is_rejected(self):
        """bool is an int subclass — it must not sneak through as a score."""
        fake, _ = _run(
            {"assetId": "a-1", "mediaType": "image", "confidenceSourcePath": "verdict.confidence"},
            {"verdict": {"confidence": True}},
        )
        assert fake.calls[0]["confidence"] is None

    def test_absent_confidence_is_none(self):
        fake, _ = _run({"assetId": "a-1", "mediaType": "image"}, {})
        assert fake.calls[0]["confidence"] is None


class TestUnresolvedJudgement:
    def test_skips_by_default(self):
        """An inconclusive judgement must not abort a library-wide triage pass."""
        fake, out = _run({"assetId": "a-1", "mediaTypeSourcePath": "verdict.media_type"}, {})
        assert out.data["skipped"] is True
        assert out.data["changed"] is False
        assert "mediaType" in out.data["skipped_reason"]
        assert fake.calls == [], "no HTTP call should be made"

    def test_fails_when_configured_to(self):
        with pytest.raises(ValueError, match="mediaType"):
            _run(
                {
                    "assetId": "a-1",
                    "mediaTypeSourcePath": "verdict.media_type",
                    "failOnInvalid": True,
                },
                {},
            )

    def test_invalid_upstream_value_skips(self):
        fake, out = _run(
            {"assetId": "a-1", "mediaTypeSourcePath": "verdict.media_type"},
            {"verdict": {"media_type": "hologram"}},
        )
        assert out.data["skipped"] is True
        assert fake.calls == []


class TestOutput:
    def test_happy_path_output_shape(self):
        _, out = _run({"assetId": "a-1", "mediaType": "image"}, {})
        assert out.data["asset_id"] == "a-1"
        assert out.data["media_type"] == "image"
        assert out.data["previous_media_type"] == "other"
        assert out.data["changed"] is True
        assert out.data["skipped"] is False
        assert out.data["media_type_origin"] == "config"

    def test_origin_recorded_for_upstream_verdict(self):
        _, out = _run(
            {"assetId": "a-1", "mediaTypeSourcePath": "verdict.media_type"},
            {"verdict": {"media_type": "image"}},
        )
        assert out.data["media_type_origin"] == "source_path"
