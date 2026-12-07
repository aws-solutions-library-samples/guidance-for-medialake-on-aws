"""Source resolution for mediaconvert-submit 2.2.0.

The regression these exist for: every manual-trigger-fed pipeline in the catalog
(shot-detection, face-appearances-video, person-identity,
person-identity-review) failed on this node with

    Cannot resolve source from upstream data. Expected one of: 'source_uri',
    's3_uri', 'uri', or 'bucket' + 'key' fields. Available fields: ['schema',
    'subject', 'subjects', 'params', 'origin', 'assetId']

because the standardized trigger envelope is an asset REFERENCE and carries no
location by design — ``trigger_pipeline.py`` rejects ``uri``/``s3_uri`` on
trigger input. ``mediaconvert-submit`` was the one media node the
node-standardization pass missed: it declared no ``consumes`` and read locations
straight off the payload.

The other half of the regression is that ``source_mode: asset_service`` was not
a working alternative: it read snake_case ``asset_id`` (the envelope is
camelCase) and, having found one, synthesized
``s3://{content_bucket}/tenants/{tenant}/assets/{asset_id}`` — no
representation, no file extension, and not where a connector-ingested original
lives.
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass
from typing import Any

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from config_model import InputConfig  # noqa: E402
from node_middleware import NodeContext, NodeInput  # noqa: E402
from source_resolver import resolve_source  # noqa: E402

#: The envelope a trigger actually seeds — a reference and nothing else.
TRIGGER_ENVELOPE: dict[str, Any] = {
    "schema": "medialake.trigger/1",
    "subject": {"assetId": "asset-42"},
    "subjects": [{"assetId": "asset-42"}],
    "params": {},
    "origin": {"kind": "manual"},
    "assetId": "asset-42",
}

SUBJECT_URI = "s3://ml2-dev-content/tenant/t-abc123/originals/fivecut.mp4"
UPSTREAM_URI = "s3://source-bucket/videos/input.mp4"


@dataclass
class _FakeComponent:
    uri: str
    component_id: str = "c-primary"


class _FakeSubject:
    """Stands in for ``medialake_node_core.assets.ResolvedSubject``."""

    def __init__(self, asset_id: str, uri: str | None) -> None:
        self.asset_id = asset_id
        self._uri = uri

    def primary(self) -> _FakeComponent:
        if self._uri is None:
            raise RuntimeError("no entry-point component")
        return _FakeComponent(uri=self._uri)


class _FakeAssets:
    """Records ``resolve_subject`` calls; answers with a fixed URI."""

    def __init__(self, uri: str | None = None) -> None:
        self.uri = uri
        self.calls: list[dict[str, Any]] = []

    def resolve_subject(self, asset_id: str, **kwargs: Any) -> _FakeSubject:
        self.calls.append({"asset_id": asset_id, **kwargs})
        if self.uri is None:
            raise RuntimeError(f"no representation for {asset_id}")
        return _FakeSubject(asset_id, self.uri)

    def asset_uri(self, asset_id: str) -> str:  # pragma: no cover
        raise AssertionError(
            "asset_uri() synthesizes a key that skips authorization, storage "
            "status and representation selection — the resolver must not call it."
        )


def _ctx(
    *,
    config: dict[str, Any] | None = None,
    subject: Any = None,
    subject_asset_ids: list[str] | None = None,
    assets: Any = None,
) -> NodeContext:
    ctx = NodeContext(
        pipeline_id="pipe-def456",
        execution_id="exec-ghi789",
        correlation_id="corr-jkl012",
        tenant_id="t-abc123",
        node_id="mediaconvert-submit",
        instance_id="n_make_proxy",
        version="2.2.0",
        node_run_id="nr-001",
        config=config or {},
        assets=assets if assets is not None else _FakeAssets(),
        logger=logging.getLogger("test-mediaconvert-submit-source"),
        data_bucket="mlake-dev-pipeline-data",
        execution_prefix="executions/t-abc123/pipe-def456/exec-ghi789/",
    )
    ctx.subject = subject
    ctx.subject_asset_ids = subject_asset_ids or ([subject.asset_id] if subject else [])
    return ctx


def _upstream_cfg(**kwargs: Any) -> InputConfig:
    return InputConfig(source_mode="upstream", **kwargs)


def _asset_service_cfg(**kwargs: Any) -> InputConfig:
    return InputConfig(source_mode="asset_service", **kwargs)


class TestTriggerEnvelope:
    """The regression: a trigger-fed run has a reference, not a location."""

    def test_upstream_mode_falls_back_to_the_resolved_subject(self):
        ctx = _ctx(subject=_FakeSubject("asset-42", SUBJECT_URI))

        source = resolve_source(ctx, NodeInput(data=dict(TRIGGER_ENVELOPE)), _upstream_cfg())

        assert source.s3_uri == SUBJECT_URI
        assert source.bucket == "ml2-dev-content"
        assert source.key == "tenant/t-abc123/originals/fivecut.mp4"
        assert source.filename == "fivecut.mp4"

    def test_the_owning_asset_is_carried_so_the_completion_leg_can_register(self):
        # _handle_completion raises NodePermanentError without source_asset_id,
        # so losing it here turns a successful transcode into an unregistered one.
        ctx = _ctx(subject=_FakeSubject("asset-42", SUBJECT_URI))
        envelope = {k: v for k, v in TRIGGER_ENVELOPE.items() if k != "assetId"}

        source = resolve_source(ctx, NodeInput(data=envelope), _upstream_cfg())

        assert source.asset_id == "asset-42"

    def test_asset_service_mode_also_resolves_from_the_envelope(self):
        # It used to look for snake_case 'asset_id' only, which the envelope
        # does not carry, and then synthesize a path from it.
        assets = _FakeAssets(SUBJECT_URI)
        ctx = _ctx(assets=assets)

        source = resolve_source(ctx, NodeInput(data=dict(TRIGGER_ENVELOPE)), _asset_service_cfg())

        assert source.s3_uri == SUBJECT_URI
        assert assets.calls == [{"asset_id": "asset-42", "accepts": ["source/original"]}]

    def test_no_subject_and_no_location_names_every_avenue_tried(self):
        ctx = _ctx(assets=_FakeAssets(None))

        with pytest.raises(ValueError) as exc:
            resolve_source(
                ctx,
                NodeInput(data={"schema": "medialake.trigger/1", "params": {}}),
                _upstream_cfg(),
            )

        message = str(exc.value)
        assert "upstream payload" in message
        assert "subject" in message
        assert "source/original" in message


class TestUpstreamLocation:
    """default-video-pipeline feeds this node from source-media-info."""

    def test_an_upstream_uri_is_used_without_consulting_the_asset_service(self):
        assets = _FakeAssets(SUBJECT_URI)
        ctx = _ctx(subject=_FakeSubject("asset-42", SUBJECT_URI), assets=assets)
        data = {"source_uri": UPSTREAM_URI, "asset_id": "asset-42"}

        source = resolve_source(ctx, NodeInput(data=data), _upstream_cfg())

        assert source.s3_uri == UPSTREAM_URI
        assert assets.calls == [], "the subject was already resolved; do not resolve again"

    @pytest.mark.parametrize("field", ["source_uri", "s3_uri", "uri"])
    def test_every_carried_location_spelling(self, field):
        ctx = _ctx()

        source = resolve_source(ctx, NodeInput(data={field: UPSTREAM_URI}), _upstream_cfg())

        assert source.s3_uri == UPSTREAM_URI

    def test_bucket_and_key_are_joined(self):
        ctx = _ctx()
        data = {"bucket": "source-bucket", "key": "videos/input.mp4"}

        source = resolve_source(ctx, NodeInput(data=data), _upstream_cfg())

        assert source.s3_uri == UPSTREAM_URI
        assert source.folder == "videos"

    def test_asset_service_mode_ignores_an_upstream_location(self):
        # Explicitly choosing asset_service means "resolve it, do not trust a
        # cached location on the event".
        ctx = _ctx(subject=_FakeSubject("asset-42", SUBJECT_URI))
        data = {"source_uri": UPSTREAM_URI, "asset_id": "asset-42"}

        source = resolve_source(ctx, NodeInput(data=data), _asset_service_cfg())

        assert source.s3_uri == SUBJECT_URI


class TestExplicitAssetId:
    def test_an_asset_that_is_not_the_subject_is_resolved_directly(self):
        # Falling back to the subject here would transcode the wrong bytes and
        # report success.
        derived_uri = "s3://ml2-dev-derived/tenant/t-abc123/assets/asset-99/proxy.mp4"
        assets = _FakeAssets(derived_uri)
        ctx = _ctx(
            config={"asset_id": "asset-99"},
            subject=_FakeSubject("asset-42", SUBJECT_URI),
            assets=assets,
        )

        source = resolve_source(ctx, NodeInput(data={}), _asset_service_cfg())

        assert source.s3_uri == derived_uri
        assert assets.calls[0]["asset_id"] == "asset-99"

    def test_an_upstream_asset_id_wins_over_the_run_subject(self):
        assets = _FakeAssets("s3://b/k.mp4")
        ctx = _ctx(subject=_FakeSubject("asset-42", SUBJECT_URI), assets=assets)

        resolve_source(ctx, NodeInput(data={"asset_id": "asset-99"}), _asset_service_cfg())

        assert assets.calls[0]["asset_id"] == "asset-99"


class TestRenditionAccepts:
    @pytest.mark.parametrize(
        ("rendition", "accepts"),
        [
            ("original", ["source/original"]),
            ("source", ["source/original"]),
            ("proxy", ["proxy/viewing", "source/original"]),
            ("mezzanine", ["master/mezzanine", "source/original"]),
            # Already a purpose — passed straight through.
            ("proxy/editing", ["proxy/editing"]),
        ],
    )
    def test_asset_rendition_maps_to_representation_purposes(self, rendition, accepts):
        assets = _FakeAssets(SUBJECT_URI)
        ctx = _ctx(assets=assets)

        resolve_source(
            ctx,
            NodeInput(data={"assetId": "asset-42"}),
            _asset_service_cfg(asset_rendition=rendition),
        )

        assert assets.calls[0]["accepts"] == accepts


class TestSubjectMismatch:
    def test_a_subject_with_no_entry_point_falls_through_to_a_resolve(self):
        assets = _FakeAssets(SUBJECT_URI)
        ctx = _ctx(
            subject=_FakeSubject("asset-42", None),
            subject_asset_ids=["asset-42"],
            assets=assets,
        )

        source = resolve_source(ctx, NodeInput(data=dict(TRIGGER_ENVELOPE)), _upstream_cfg())

        assert source.s3_uri == SUBJECT_URI
        assert assets.calls[0]["asset_id"] == "asset-42"

    def test_a_non_s3_subject_uri_falls_through_and_the_service_refusal_surfaces(self):
        # A CDN/HTTPS delivery URL is not something MediaConvert can read, so the
        # subject is not usable as a source. The resolve that follows is allowed to
        # raise its own typed refusal rather than being flattened into this node's
        # generic "cannot resolve" — the Asset Service's reason is the useful one.
        assets = _FakeAssets(None)
        ctx = _ctx(
            subject=_FakeSubject("asset-42", "https://cdn.example/asset-42.mp4"),
            assets=assets,
        )

        with pytest.raises(RuntimeError, match="no representation for asset-42"):
            resolve_source(ctx, NodeInput(data=dict(TRIGGER_ENVELOPE)), _upstream_cfg())

        assert assets.calls[0]["asset_id"] == "asset-42"
