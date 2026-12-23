"""Unit tests for the update-asset-metadata pipeline node (1.1.0).

The 2.0.0 rework exposes the timeline metadata model as choices (spec R9):
a ``grain`` selector (asset | segments | representation), namespaces picked
from the live registry, and the segments grain writing a whole lane version
either from an inline list or from a run artifact reference.

Pins:
(a) asset grain — versioned write via MetadataWriteClient (PATCH
    /v1/assets/{id}/metadata, namespace in body, createdByRunId = node_run_id)
(b) segments grain — POST /v1/assets/{id}/segments with producedBy.runId,
    items normalization (wrapped payload AND flat producer shapes), commit
    control, strict-rejection handling both ways of fail_on_invalid
(b2) segments from a run artifact — itemsSourceUri is
    exactly-one-of with itemsSourcePath; a small artifact degenerates to the
    single-call write; a large one becomes a bounded assembly (allocate,
    echo, commit once); an integrity failure fails the step and NEVER commits
(c) representation grain — by id / by purpose / embedStandard block
(d) _extract named errors: a configured path resolving to neither a
    dict nor a list raises, never returns {} silently
(e) output keys asset_updated / segments_written / representation_updated are
    ALWAYS present (null when unused) — (f) no execution-mode claim is ever sent (adversarial F1 closure)
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import sys
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest

# Add src to path for imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from handler import (
    SEGMENT_CHUNK_MAX_ITEMS,
    _chunk_segment_items,
    handler,
)
from node_middleware.artifact_io import ARTIFACT_SCHEMA_VERSION, ArtifactIntegrityError
from node_middleware.metadata_write import MetadataWriteRejected, MetadataWriteUnavailable

# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


@dataclass
class FakeHttpResponse:
    status_code: int = 200
    body: dict = field(default_factory=dict)

    def json(self) -> Any:
        return self.body


def _asset_write_ok(meta_version: int = 7, alias: str = "production", **extra) -> dict:
    return {
        "data": {
            "assetId": "asset-aaa",
            "metaVersion": meta_version,
            "alias": alias,
            "complianceStatus": "compliant",
            "validationErrors": [],
            "effectiveWriteMode": extra.get("effectiveWriteMode", "direct"),
            "gateReason": extra.get("gateReason", "direct"),
            "provenanceVerified": True,
        }
    }


def _segments_write_ok(
    version: int = 1, alias: str = "production", count: int = 2, **extra
) -> dict:
    return {
        "data": {
            "assetId": "asset-aaa",
            "version": version,
            "alias": alias,
            "segmentCount": count,
            "segmentIds": [f"s{i}" for i in range(count)],
            "committed": extra.get("committed", True),
            "gateReason": extra.get("gateReason", "gate_pass"),
            "complianceStatus": "compliant",
            "validationErrors": [],
        }
    }


@dataclass
class FakeHttpClient:
    """Captures PATCH/POST calls and returns canned responses.

    ``responses`` (a queue) exists for the multi-call assembly: each staged
    chunk gets its own response so a test can assert the allocated version is
    echoed rather than re-requested.
    """

    response: FakeHttpResponse = field(
        default_factory=lambda: FakeHttpResponse(200, _asset_write_ok())
    )
    responses: list = field(default_factory=list)
    patch_calls: list = field(default_factory=list)
    post_calls: list = field(default_factory=list)

    def _next(self) -> FakeHttpResponse:
        if self.responses:
            return self.responses.pop(0)
        return self.response

    def patch(self, endpoint: str, json: dict | None = None, **kw: Any) -> FakeHttpResponse:  # noqa: A002
        self.patch_calls.append({"endpoint": endpoint, "json": json, **kw})
        return self._next()

    def post(self, endpoint: str, json: dict | None = None, **kw: Any) -> FakeHttpResponse:  # noqa: A002
        self.post_calls.append({"endpoint": endpoint, "json": json, **kw})
        return self._next()


@dataclass
class FakeAssetAccessor:
    reclassify_response: dict = field(
        default_factory=lambda: {
            "asset_id": "asset-aaa",
            "representation_id": "rep-abc",
            "purposes": ["source_original"],
            "version_id": "ver-3",
            "technical_changed": True,
        }
    )
    find_representation_response: str | None = "rep-found-001"
    #: The asset's representations as the Asset Service lists them (camelCase wire shape).
    representations: list = field(
        default_factory=lambda: [{"representationId": "rep-abc", "currentVersionId": "ver-7"}]
    )
    reclassify_calls: list = field(default_factory=list)
    find_representation_calls: list = field(default_factory=list)
    list_representations_calls: list = field(default_factory=list)

    def reclassify_representation(
        self,
        *,
        asset_id: str,
        representation_id: str,
        add_purposes: list[str],
        remove_purposes=None,
        technical=None,
        status=None,
    ) -> dict[str, Any]:
        self.reclassify_calls.append(
            {
                "asset_id": asset_id,
                "representation_id": representation_id,
                "add_purposes": add_purposes,
                "technical": technical,
            }
        )
        return self.reclassify_response

    def find_representation(self, asset_id: str, *, purpose: str) -> str | None:
        self.find_representation_calls.append({"asset_id": asset_id, "purpose": purpose})
        return self.find_representation_response

    def list_representations(self, asset_id: str) -> list[dict[str, Any]]:
        self.list_representations_calls.append(asset_id)
        return self.representations


@dataclass
class FakeEventPublisher:
    publish_calls: list = field(default_factory=list)

    def publish(self, detail_type: str, detail: dict) -> None:
        self.publish_calls.append({"detail_type": detail_type, "detail": detail})


@dataclass
class FakeNodeContext:
    pipeline_id: str = "pipe-def456"
    execution_id: str = "exec-ghi789"
    correlation_id: str = "corr-jkl012"
    tenant_id: str = "t-abc123"
    node_id: str = "update-asset-metadata"
    instance_id: str = "n_update_meta"
    version: str = "2.0.0"
    node_run_id: str = "nr-run-42"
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
    execution_prefix: str = "executions/t-abc123/pipe-def456/exec-ghi789/"
    #: The run's referent, stamped by the trigger worker. Present on every run
    #: regardless of what this node declares in `consumes`.
    subject_asset_ids: list = field(default_factory=list)
    subject: Any = None


@dataclass
class FakeNodeInput:
    data: dict = field(default_factory=dict)
    source_instance_id: str = "n_upstream"
    source_handle: str = ""
    artifacts: dict = field(default_factory=dict)
    inputs: dict = field(default_factory=dict)
    generation: list = field(default_factory=list)
    generation_truncated: bool = False


@pytest.fixture(autouse=True)
def _service_urls(monkeypatch):
    monkeypatch.setenv("ASSET_SERVICE_URL", "https://asset-service.test")


def make_ctx(
    config: dict, assets=None, http=None, events=None, subject_asset_ids=None
) -> FakeNodeContext:
    return FakeNodeContext(
        assets=assets or FakeAssetAccessor(),
        http=http or FakeHttpClient(),
        events=events,
        config=config,
        logger=MagicMock(),
        subject_asset_ids=list(subject_asset_ids or []),
    )


def make_inputs(data: dict | None = None) -> FakeNodeInput:
    return FakeNodeInput(data=data or {"asset_id": "asset-aaa"})


def _tr(start: float) -> dict:
    return {
        "start_time": {"value": start, "rate": 1.0},
        "duration": {"value": 1.0, "rate": 1.0},
    }


# ---------------------------------------------------------------------------
# (a) Asset grain
# ---------------------------------------------------------------------------


class TestAssetGrain:
    def test_versioned_endpoint_and_body(self):
        http = FakeHttpClient()
        ctx = make_ctx(
            {
                "assetId": "asset-aaa",
                "grain": "asset",
                "namespace": "rights",
                "metadata": {"license": "CC-BY"},
            },
            http=http,
        )
        result = handler.__wrapped__(ctx, make_inputs())

        call = http.patch_calls[0]
        assert call["endpoint"] == "https://asset-service.test/v1/assets/asset-aaa/metadata"
        assert call["json"]["namespace"] == "rights"
        assert call["json"]["value"] == {"license": "CC-BY"}
        # Stamped by the client from node_run_id, never the node author.
        assert call["json"]["createdByRunId"] == "nr-run-42"
        data = result.data
        assert data["asset_updated"]["meta_version"] == 7
        assert data["asset_updated"]["alias"] == "production"
        assert data["asset_updated"]["held_candidate"] is False

    def test_forwards_every_upstream_contribution(self):
        """The envelopes carry the contributions of every model call whose output
        reached this write; this node is where the value is written, so it forwards
        the LIST onto the metadata version (provenance). Two prompts → both."""
        http = FakeHttpClient()
        ctx = make_ctx(
            {
                "assetId": "asset-aaa",
                "grain": "asset",
                "namespace": "descriptive",
                "sourcePath": "analysis",
            },
            http=http,
        )
        model = {
            "kind": "model",
            "id": "m",
            "coordinate": "bedrock/anthropic.claude-3-haiku",
            "nameAtWrite": "Claude 3 Haiku",
        }
        inputs = make_inputs({"analysis": {"product_description": "A red mug."}})
        inputs.generation = [
            {
                "role": "description",
                "invocationId": "inv-1",
                "model": model,
                "prompt": {
                    "kind": "prompt",
                    "id": "01M3PSD",
                    "version": 3,
                    "nameAtWrite": "Product Shot Description",
                },
                "hops": 0,
            },
            {
                "role": "on-screen-text",
                "invocationId": "inv-2",
                "model": model,
                "prompt": {
                    "kind": "prompt",
                    "id": "01M3LT",
                    "version": 1,
                    "nameAtWrite": "Lower Third",
                },
                "hops": 1,
            },
        ]
        handler.__wrapped__(ctx, inputs)
        body = http.patch_calls[0]["json"]
        assert "generatedBy" not in body
        assert [(c["invocationId"], c["hops"]) for c in body["contributions"]] == [
            ("inv-1", 1),
            ("inv-2", 2),
        ]
        assert body["contributions"][0]["prompt"]["nameAtWrite"] == "Product Shot Description"
        assert body["contributions"][0]["assurance"] == "asserted"

    def test_no_contributions_upstream_sends_none(self):
        http = FakeHttpClient()
        ctx = make_ctx(
            {
                "assetId": "asset-aaa",
                "grain": "asset",
                "namespace": "rights",
                "metadata": {"a": 1},
            },
            http=http,
        )
        handler.__wrapped__(ctx, make_inputs())
        assert "contributions" not in http.patch_calls[0]["json"]
        assert "generatedBy" not in http.patch_calls[0]["json"]

    def test_source_path_merges_over_static(self):
        http = FakeHttpClient()
        ctx = make_ctx(
            {
                "assetId": "asset-aaa",
                "grain": "asset",
                "namespace": "probe",
                "metadata": {"a": 1, "b": "static"},
                "sourcePath": "mediainfo.general",
            },
            http=http,
        )
        handler.__wrapped__(
            ctx, make_inputs({"mediainfo": {"general": {"b": "extracted", "c": 3}}})
        )

        value = http.patch_calls[0]["json"]["value"]
        assert value == {"a": 1, "b": "extracted", "c": 3}

    def test_source_path_to_scalar_raises_named_error(self):
        """The silent-{} data-loss behaviour is gone."""
        ctx = make_ctx({"assetId": "a", "grain": "asset", "namespace": "ns", "sourcePath": "count"})
        with pytest.raises(ValueError, match="sourcePath 'count' resolved to int"):
            handler.__wrapped__(ctx, make_inputs({"count": 5, "asset_id": "a"}))

    def test_source_path_missing_raises_named_error(self):
        ctx = make_ctx(
            {
                "assetId": "a",
                "grain": "asset",
                "namespace": "ns",
                "sourcePath": "gone.away",
            }
        )
        with pytest.raises(ValueError, match="sourcePath 'gone.away'"):
            handler.__wrapped__(ctx, make_inputs({"asset_id": "a"}))

    def test_missing_namespace_raises(self):
        ctx = make_ctx({"assetId": "a", "grain": "asset"})
        with pytest.raises(ValueError, match="requires 'namespace'"):
            handler.__wrapped__(ctx, make_inputs())

    def test_review_hold_visible_on_output(self):
        http = FakeHttpClient(
            FakeHttpResponse(
                200,
                _asset_write_ok(
                    alias="candidate",
                    gateReason="review_hold",
                    effectiveWriteMode="review",
                ),
            )
        )
        ctx = make_ctx({"assetId": "a", "grain": "asset", "namespace": "ns"}, http=http)
        result = handler.__wrapped__(ctx, make_inputs())
        assert result.data["asset_updated"]["held_candidate"] is True
        assert result.data["asset_updated"]["gate_reason"] == "review_hold"

    def test_rejection_raises_when_fail_on_invalid(self):
        http = FakeHttpClient(
            FakeHttpResponse(
                422,
                {"error": {"message": "invalid", "validationErrors": [{"field": "x"}]}},
            )
        )
        ctx = make_ctx({"assetId": "a", "grain": "asset", "namespace": "ns"}, http=http)
        with pytest.raises(MetadataWriteRejected):
            handler.__wrapped__(ctx, make_inputs())

    def test_rejection_recorded_when_not_fail_on_invalid(self):
        http = FakeHttpClient(
            FakeHttpResponse(
                422,
                {"error": {"message": "invalid", "validationErrors": [{"field": "x"}]}},
            )
        )
        ctx = make_ctx(
            {
                "assetId": "a",
                "grain": "asset",
                "namespace": "ns",
                "fail_on_invalid": False,
            },
            http=http,
        )
        result = handler.__wrapped__(ctx, make_inputs())
        assert result.data["asset_updated"]["compliance_status"] == "invalid"
        assert result.data["asset_updated"]["validation_errors"] == [{"field": "x"}]


def _namespace_refusal(code: str) -> FakeHttpResponse:
    return FakeHttpResponse(
        422,
        {
            "error": {
                "code": code,
                "message": "the namespace has no usable block",
                "details": [{"field": "ns", "message": "no block"}],
            }
        },
    )


_NAMESPACE_REFUSAL_CODES = [
    "METADATA_NAMESPACE_NOT_GOVERNED",
    "METADATA_NAMESPACE_NO_USABLE_MAJOR",
    "METADATA_NAMESPACE_WRONG_SCOPE",
]


class TestNamespaceRefusals:
    """``fail_on_invalid: false`` absorbs a VALUE rejection only (grain asset, segments, slice)."""

    @pytest.mark.parametrize("code", _NAMESPACE_REFUSAL_CODES)
    @pytest.mark.parametrize("fail_on_invalid", [True, False])
    def test_an_asset_namespace_refusal_always_fails_the_step(self, code, fail_on_invalid):
        http = FakeHttpClient(_namespace_refusal(code))
        ctx = make_ctx(
            {
                "assetId": "a",
                "grain": "asset",
                "namespace": "ns",
                "fail_on_invalid": fail_on_invalid,
            },
            http=http,
        )
        with pytest.raises(MetadataWriteRejected) as raised:
            handler.__wrapped__(ctx, make_inputs())
        assert raised.value.error_code == code

    @pytest.mark.parametrize("code", _NAMESPACE_REFUSAL_CODES)
    def test_a_segments_namespace_refusal_fails_the_step_even_when_not_failing_on_invalid(
        self, code
    ):
        http = FakeHttpClient(_namespace_refusal(code))
        ctx = _segments_ctx(http=http, fail_on_invalid=False)
        with pytest.raises(MetadataWriteRejected) as raised:
            handler.__wrapped__(ctx, _segments_inputs())
        assert raised.value.error_code == code

    @pytest.mark.parametrize("fail_on_invalid", [True, False])
    def test_a_503_is_raised_for_retry_whatever_fail_on_invalid_says(self, fail_on_invalid):
        http = FakeHttpClient(
            FakeHttpResponse(503, {"error": {"code": "SCHEMA_UNAVAILABLE", "message": "down"}})
        )
        ctx = make_ctx(
            {
                "assetId": "a",
                "grain": "asset",
                "namespace": "ns",
                "fail_on_invalid": fail_on_invalid,
            },
            http=http,
        )
        with pytest.raises(MetadataWriteUnavailable) as raised:
            handler.__wrapped__(ctx, make_inputs())
        assert raised.value.retryable is True


# ---------------------------------------------------------------------------
# (b) Segments grain — the timeline lane write
# ---------------------------------------------------------------------------


def _segments_ctx(http=None, **config_overrides) -> FakeNodeContext:
    config = {
        "assetId": "asset-aaa",
        "grain": "segments",
        "segmentsNamespace": "audio.transcript",
        "itemsSourcePath": "segments",
    }
    config.update(config_overrides)
    return make_ctx(
        config, http=http or FakeHttpClient(FakeHttpResponse(201, _segments_write_ok()))
    )


def _segments_inputs(items: list | None = None) -> FakeNodeInput:
    if items is None:
        items = [
            {"timeRange": _tr(0), "payload": {"label": "line 0"}},
            {"timeRange": _tr(1), "payload": {"label": "line 1"}},
        ]
    return make_inputs({"asset_id": "asset-aaa", "segments": items})


class TestSegmentsGrain:
    def test_posts_the_lane_write_with_run_provenance(self):
        http = FakeHttpClient(FakeHttpResponse(201, _segments_write_ok()))
        ctx = _segments_ctx(http=http)
        result = handler.__wrapped__(ctx, _segments_inputs())

        call = http.post_calls[0]
        assert call["endpoint"] == "https://asset-service.test/v1/assets/asset-aaa/segments"
        body = call["json"]
        # The namespace rides the BODY, never the path.
        assert body["namespace"] == "audio.transcript"
        assert body["commit"] is True
        assert len(body["items"]) == 2
        assert body["items"][0]["timeRange"] == _tr(0)
        assert body["items"][0]["payload"] == {"label": "line 0"}
        # run provenance only — no identity assertion is possible.
        # The pipeline is snapshotted by the owner from the verified run, never sent.
        assert body["producedBy"] == {"runId": "nr-run-42"}
        out = result.data["segments_written"]
        assert out["version"] == 1
        assert out["alias"] == "production"
        assert out["segment_count"] == 2
        assert out["committed"] is True

    def test_propose_and_producer_label_ride_the_write_with_contributions(self):
        """A/B: several producers of one lane, each version held; the label is
        presentation only and the prompt is the contribution the envelope carried."""
        http = FakeHttpClient(FakeHttpResponse(201, _segments_write_ok()))
        ctx = _segments_ctx(http=http, publishMode="propose", producerLabel="Pegasus persona")
        inputs = _segments_inputs()
        inputs.generation = [
            {
                "role": "segmentation",
                "invocationId": "inv-1",
                "model": {
                    "kind": "model",
                    "id": "m",
                    "coordinate": "twelvelabs/pegasus1.5",
                    "nameAtWrite": "Pegasus 1.5",
                },
                "prompt": {
                    "kind": "prompt",
                    "id": "01M3PERSONA",
                    "version": 3,
                    "nameAtWrite": "News Persona Segments",
                },
                "hops": 0,
            }
        ]
        handler.__wrapped__(ctx, inputs)
        body = http.post_calls[0]["json"]
        assert body["destination"] == "candidate"
        assert body["producedBy"]["label"] == "Pegasus persona"
        assert "generatedBy" not in body["producedBy"]
        assert set(body["producedBy"]) == {"runId", "label", "contributions"}
        [c] = body["producedBy"]["contributions"]
        assert (c["prompt"]["id"], c["prompt"]["version"], c["hops"]) == ("01M3PERSONA", 3, 1)

    def test_publish_is_the_default_and_sends_no_destination(self):
        http = FakeHttpClient(FakeHttpResponse(201, _segments_write_ok()))
        handler.__wrapped__(_segments_ctx(http=http), _segments_inputs())
        assert "destination" not in http.post_calls[0]["json"]

    def test_flat_producer_items_are_wrapped(self):
        """A producer emitting {time_range, label, speaker} (no payload key)
        still lands as {timeRange, payload:{label, speaker}}."""
        http = FakeHttpClient(FakeHttpResponse(201, _segments_write_ok()))
        ctx = _segments_ctx(http=http)
        handler.__wrapped__(
            ctx,
            _segments_inputs([{"time_range": _tr(2), "label": "hello", "speaker": "speaker_0"}]),
        )
        item = http.post_calls[0]["json"]["items"][0]
        assert item["timeRange"] == _tr(2)
        assert item["payload"] == {"label": "hello", "speaker": "speaker_0"}

    def test_caller_supplied_ids_ride_along(self):
        http = FakeHttpClient(FakeHttpResponse(201, _segments_write_ok()))
        ctx = _segments_ctx(http=http)
        handler.__wrapped__(
            ctx,
            _segments_inputs(
                [{"id": "scene-1", "timeRange": _tr(0), "payload": {"level": "scene"}}]
            ),
        )
        assert http.post_calls[0]["json"]["items"][0]["id"] == "scene-1"

    def test_commit_false_stages(self):
        http = FakeHttpClient(
            FakeHttpResponse(201, _segments_write_ok(alias="open", committed=False))
        )
        ctx = _segments_ctx(http=http, commit=False)
        result = handler.__wrapped__(ctx, _segments_inputs())
        assert http.post_calls[0]["json"]["commit"] is False
        assert result.data["segments_written"]["committed"] is False
        assert result.data["segments_written"]["alias"] == "open"

    def test_gated_hold_is_visible(self):
        http = FakeHttpClient(
            FakeHttpResponse(201, _segments_write_ok(alias="candidate", gateReason="gate_hold"))
        )
        ctx = _segments_ctx(http=http)
        result = handler.__wrapped__(ctx, _segments_inputs())
        out = result.data["segments_written"]
        assert out["held_candidate"] is True
        assert out["gate_reason"] == "gate_hold"

    def test_strict_rejection_raises_by_default(self):
        http = FakeHttpClient(
            FakeHttpResponse(
                422,
                {
                    "error": {
                        "message": "one or more segments failed validation",
                        "validationErrors": [
                            {"index": 0, "rule": "timerange"},
                            {"index": 3, "rule": "enum"},
                        ],
                    }
                },
            )
        )
        ctx = _segments_ctx(http=http)
        with pytest.raises(MetadataWriteRejected) as exc_info:
            handler.__wrapped__(ctx, _segments_inputs())
        assert len(exc_info.value.validation_errors) == 2

    def test_strict_rejection_recorded_when_not_fail_on_invalid(self):
        http = FakeHttpClient(
            FakeHttpResponse(
                422,
                {
                    "error": {
                        "message": "rejected",
                        "validationErrors": [{"index": 1, "rule": "enum"}],
                    }
                },
            )
        )
        ctx = _segments_ctx(http=http, fail_on_invalid=False)
        result = handler.__wrapped__(ctx, _segments_inputs())
        out = result.data["segments_written"]
        assert out["committed"] is False
        assert out["gate_reason"] == "validation_rejected"
        assert out["validation_errors"] == [{"index": 1, "rule": "enum"}]

    def test_missing_namespace_raises(self):
        ctx = _segments_ctx()
        ctx.config.pop("segmentsNamespace")
        with pytest.raises(ValueError, match="segmentsNamespace"):
            handler.__wrapped__(ctx, _segments_inputs())

    def test_missing_items_path_raises(self):
        ctx = _segments_ctx()
        ctx.config.pop("itemsSourcePath")
        with pytest.raises(ValueError, match="itemsSourcePath"):
            handler.__wrapped__(ctx, _segments_inputs())

    def test_both_item_sources_raises(self):
        """Exactly-one-of, not a precedence rule: two wired sources with a
        silent winner is how a lane gets published from the stale one."""
        ctx = _segments_ctx(
            itemsSourceUri="s3://bucket/tenants/t-abc123/runs/nr-1/artifacts/appearance/manifest.json"
        )
        with pytest.raises(ValueError, match="both are configured"):
            handler.__wrapped__(ctx, _segments_inputs())

    def test_non_list_at_items_path_raises(self):
        ctx = _segments_ctx()
        with pytest.raises(ValueError, match="LIST"):
            handler.__wrapped__(ctx, make_inputs({"asset_id": "a", "segments": {"not": "a list"}}))

    def test_empty_list_raises(self):
        ctx = _segments_ctx()
        with pytest.raises(ValueError, match="empty item set"):
            handler.__wrapped__(ctx, _segments_inputs([]))

    def test_empty_list_skips_when_configured(self):
        """skipIfEmpty: a producer whose empty result is legitimate (a
        transcribe step on a music bed emits zero cues) records a no-op —
        every grain key present, gate_reason names the skip, nothing written."""
        ctx = _segments_ctx()
        ctx.config["skipIfEmpty"] = True
        out = handler.__wrapped__(ctx, _segments_inputs([]))
        seg = out.data["segments_written"]
        assert seg["segment_count"] == 0
        assert seg["version"] is None
        assert seg["committed"] is False
        assert seg["gate_reason"] == "skipped_empty_items"
        assert out.data["asset_updated"] is None
        assert out.data["representation_updated"] is None
        assert out.data["grain"] == "segments"
        # No write reached the scope owner.
        assert ctx.http.post_calls == []

    def test_item_without_timerange_raises(self):
        ctx = _segments_ctx()
        with pytest.raises(ValueError, match="timeRange"):
            handler.__wrapped__(ctx, _segments_inputs([{"payload": {"label": "x"}}]))


# ---------------------------------------------------------------------------
# (b2) Segments grain from a run artifact
# ---------------------------------------------------------------------------

_ARTIFACT_BUCKET = "mlake-dev-pipeline-data"
_ARTIFACT_PREFIX = "tenants/t-abc123/runs/nr-run-42/artifacts/appearance/"
_ARTIFACT_URI = f"s3://{_ARTIFACT_BUCKET}/{_ARTIFACT_PREFIX}manifest.json"


class FakeS3Client:
    """An in-memory S3 whose objects are real bytes.

    The artifact tests go through the genuine ``artifact_io`` reader — gzip,
    JSONL, sha256 — rather than stubbing ``read_artifact``. The whole value of
    the contract is the integrity checking, and a mocked reader would assert
    that the handler calls a function, not that a truncated artifact is caught.
    """

    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = dict(objects)
        self.get_calls: list[str] = []

    def get_object(self, *, Bucket: str, Key: str):  # noqa: N803 — boto3 kwargs
        self.get_calls.append(Key)
        try:
            body = self.objects[Key]
        except KeyError as exc:
            raise RuntimeError(f"NoSuchKey: s3://{Bucket}/{Key}") from exc
        return {"Body": _Bytes(body)}


class _Bytes:
    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    def read(self) -> bytes:
        return self._raw


@dataclass
class FakeS3Helpers:
    """Stands in for ``ctx.s3`` — the handler only reaches for ``.client``."""

    client: Any = None


def _build_artifact(
    rows: list[dict],
    *,
    items_per_part: int = 2,
    corrupt_part: int | None = None,
    drop_part: int | None = None,
    total_items_override: int | None = None,
    schema_version: int = ARTIFACT_SCHEMA_VERSION,
) -> tuple[FakeS3Client, str]:
    """Write a real artifact into a fake S3 and return (client, manifest uri).

    The damage knobs (``corrupt_part`` / ``drop_part`` / ``total_items_override``
    / ``schema_version``) exist so each integrity rule is provable rather than
    assumed.
    """
    objects: dict[str, bytes] = {}
    parts: list[dict] = []
    for index in range(0, len(rows), items_per_part):
        chunk = rows[index : index + items_per_part]
        name = f"part-{index // items_per_part:05d}.jsonl.gz"
        payload = gzip.compress(
            b"".join(
                json.dumps(row, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
                for row in chunk
            )
        )
        part_index = index // items_per_part
        digest = hashlib.sha256(payload).hexdigest()
        if corrupt_part == part_index:
            # Bytes that no longer hash to what the manifest promises.
            payload = gzip.compress(b'{"timeRange": {}, "payload": {"tampered": true}}\n')
        if drop_part != part_index:
            objects[f"{_ARTIFACT_PREFIX}{name}"] = payload
        parts.append(
            {
                "name": name,
                "items": len(chunk),
                "sha256": digest,
                "bytes": len(payload),
            }
        )

    manifest = {
        "schema_version": schema_version,
        "stage": "appearance",
        "run_id": "nr-run-42",
        "tenant_id": "t-abc123",
        "producer": {"node_id": "face-name", "version": "1.0.0"},
        "parts": parts,
        "total_items": (total_items_override if total_items_override is not None else len(rows)),
        "created_at": "2026-08-13T00:00:00+00:00",
    }
    objects[f"{_ARTIFACT_PREFIX}manifest.json"] = json.dumps(manifest, sort_keys=True).encode(
        "utf-8"
    )
    return FakeS3Client(objects), _ARTIFACT_URI


def _artifact_rows(count: int, *, size: int = 0) -> list[dict]:
    rows = []
    for index in range(count):
        payload: dict[str, Any] = {"label": f"person-{index}", "confidence": 0.9}
        if size:
            payload["filler"] = "x" * size
        rows.append({"timeRange": _tr(index), "payload": payload})
    return rows


def _artifact_ctx(
    s3_client: FakeS3Client, http=None, uri: Any = _ARTIFACT_URI, **overrides
) -> FakeNodeContext:
    config = {
        "assetId": "asset-aaa",
        "grain": "segments",
        "segmentsNamespace": "appearances.people",
        "itemsSourceUri": uri,
    }
    config.update(overrides)
    ctx = make_ctx(config, http=http or FakeHttpClient(FakeHttpResponse(201, _segments_write_ok())))
    ctx.s3 = FakeS3Helpers(client=s3_client)
    return ctx


def _commit_ok(version: int = 9, alias: str = "production", count: int = 0) -> dict:
    return {
        "data": {
            "assetId": "asset-aaa",
            "version": version,
            "alias": alias,
            "segmentCount": count,
            "gateReason": "gate_pass",
        }
    }


class TestSegmentsFromArtifact:
    def test_single_chunk_artifact_degenerates_to_one_call(self):
        """An artifact under the per-call cap is written exactly as 1.1.0 wrote
        an inline list: one POST, commit=true, no version echoed. The assembly
        machinery must not add a round-trip to the common case."""
        s3, uri = _build_artifact(_artifact_rows(4))
        http = FakeHttpClient(FakeHttpResponse(201, _segments_write_ok(count=4)))
        ctx = _artifact_ctx(s3, http=http, uri=uri)

        result = handler.__wrapped__(ctx, make_inputs())

        assert len(http.post_calls) == 1
        body = http.post_calls[0]["json"]
        assert body["namespace"] == "appearances.people"
        assert body["commit"] is True
        assert "version" not in body
        assert len(body["items"]) == 4
        assert body["items"][0]["payload"]["label"] == "person-0"
        # The pipeline is snapshotted by the owner from the verified run, never sent.
        assert body["producedBy"] == {"runId": "nr-run-42"}
        out = result.data["segments_written"]
        assert out["assembled"] is False
        assert out["chunk_count"] == 1
        assert out["committed"] is True

    def test_artifact_block_is_accepted_and_manifest_checksum_verified(self):
        """Wiring the whole {artifact:{uri,sha256}} block gets the manifest
        itself verified, not only the parts."""
        s3, uri = _build_artifact(_artifact_rows(2))
        manifest_bytes = s3.objects[f"{_ARTIFACT_PREFIX}manifest.json"]
        block = {
            "artifact": {
                "uri": uri,
                "schema_version": ARTIFACT_SCHEMA_VERSION,
                "total_items": 2,
                "parts": 1,
                "sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            }
        }
        ctx = _artifact_ctx(s3, uri=block)
        result = handler.__wrapped__(ctx, make_inputs())
        assert result.data["segments_written"]["segment_count"] == 2

    def test_manifest_checksum_mismatch_aborts_before_any_write(self):
        s3, uri = _build_artifact(_artifact_rows(2))
        block = {"artifact": {"uri": uri, "sha256": "0" * 64}}
        ctx = _artifact_ctx(s3, uri=block)
        with pytest.raises(ArtifactIntegrityError, match="checksum mismatch"):
            handler.__wrapped__(ctx, make_inputs())
        assert ctx.http.post_calls == []

    def test_large_artifact_becomes_a_bounded_assembly(self):
        """Over the per-call cap: chunk 1 allocates the version with
        commit=false, every later chunk echoes it, and ONE commit publishes."""
        rows = _artifact_rows(SEGMENT_CHUNK_MAX_ITEMS + 5)
        s3, uri = _build_artifact(rows, items_per_part=400)
        http = FakeHttpClient(
            responses=[
                FakeHttpResponse(201, _segments_write_ok(version=9, alias="open", committed=False)),
                FakeHttpResponse(201, _segments_write_ok(version=9, alias="open", committed=False)),
                FakeHttpResponse(200, _commit_ok(version=9, count=len(rows))),
            ]
        )
        ctx = _artifact_ctx(s3, http=http, uri=uri)

        result = handler.__wrapped__(ctx, make_inputs())

        assert len(http.post_calls) == 3
        first, second, commit = http.post_calls
        assert first["endpoint"].endswith("/segments")
        assert first["json"]["commit"] is False
        assert "version" not in first["json"]
        assert len(first["json"]["items"]) == SEGMENT_CHUNK_MAX_ITEMS
        # The allocated version is echoed, never re-requested.
        assert second["json"]["version"] == 9
        assert second["json"]["commit"] is False
        assert len(second["json"]["items"]) == 5
        assert commit["endpoint"].endswith("/segments/commit")
        assert commit["json"]["version"] == 9
        assert "items" not in commit["json"]

        out = result.data["segments_written"]
        assert out["assembled"] is True
        assert out["chunk_count"] == 2
        assert out["version"] == 9
        assert out["committed"] is True
        assert out["alias"] == "production"
        assert out["segment_count"] == len(rows)

    def test_assembly_without_an_allocated_version_raises(self):
        """A staged first chunk with no version back means the remaining chunks
        cannot join the same assembly — the lane would be written in fragments."""
        rows = _artifact_rows(SEGMENT_CHUNK_MAX_ITEMS + 1)
        s3, uri = _build_artifact(rows, items_per_part=600)
        http = FakeHttpClient(
            responses=[
                FakeHttpResponse(
                    201,
                    {
                        "data": {
                            "assetId": "asset-aaa",
                            "alias": "open",
                            "segmentCount": 1000,
                            "committed": False,
                        }
                    },
                )
            ]
        )
        ctx = _artifact_ctx(s3, http=http, uri=uri)
        with pytest.raises(RuntimeError, match="without returning a version"):
            handler.__wrapped__(ctx, make_inputs())
        # Nothing was committed, so the previous lane version is still live.
        assert not any(call["endpoint"].endswith("/segments/commit") for call in http.post_calls)

    def test_commit_false_leaves_the_assembly_open(self):
        rows = _artifact_rows(SEGMENT_CHUNK_MAX_ITEMS + 2)
        s3, uri = _build_artifact(rows, items_per_part=500)
        http = FakeHttpClient(
            FakeHttpResponse(201, _segments_write_ok(version=4, alias="open", committed=False))
        )
        ctx = _artifact_ctx(s3, http=http, uri=uri, commit=False)
        result = handler.__wrapped__(ctx, make_inputs())
        assert not any(call["endpoint"].endswith("/segments/commit") for call in http.post_calls)
        out = result.data["segments_written"]
        assert out["committed"] is False
        assert out["version"] == 4
        assert out["gate_reason"] == "assembly_open"

    def test_corrupt_part_mid_assembly_never_commits(self):
        """The integrity guarantee that matters: a truncated/tampered artifact
        must not become a published lane version. Staged rows for an
        uncommitted version are invisible, so aborting before the commit leaves
        the prior version live."""
        rows = _artifact_rows(SEGMENT_CHUNK_MAX_ITEMS + 400)
        s3, uri = _build_artifact(rows, items_per_part=700, corrupt_part=1)
        http = FakeHttpClient(
            FakeHttpResponse(201, _segments_write_ok(version=3, alias="open", committed=False))
        )
        ctx = _artifact_ctx(s3, http=http, uri=uri)
        with pytest.raises(ArtifactIntegrityError, match="checksum mismatch"):
            handler.__wrapped__(ctx, make_inputs())
        assert not any(call["endpoint"].endswith("/segments/commit") for call in http.post_calls)

    def test_integrity_failure_is_not_absorbed_by_fail_on_invalid(self):
        """fail_on_invalid governs SCHEMA rejections — a producer emitting rows
        the namespace refuses. An unreadable artifact is different in kind: the
        item set is of unknown completeness, so absorbing it would report a
        partial lane as a complete one."""
        rows = _artifact_rows(6)
        s3, uri = _build_artifact(rows, items_per_part=2, drop_part=1)
        ctx = _artifact_ctx(s3, uri=uri, fail_on_invalid=False)
        with pytest.raises(ArtifactIntegrityError, match="could not be read"):
            handler.__wrapped__(ctx, make_inputs())

    def test_item_count_disagreement_raises(self):
        s3, uri = _build_artifact(_artifact_rows(4), total_items_override=99)
        ctx = _artifact_ctx(s3, uri=uri)
        with pytest.raises(ArtifactIntegrityError, match="part list is incomplete"):
            handler.__wrapped__(ctx, make_inputs())

    def test_unknown_schema_version_refused(self):
        s3, uri = _build_artifact(_artifact_rows(2), schema_version=99)
        ctx = _artifact_ctx(s3, uri=uri)
        with pytest.raises(ArtifactIntegrityError, match="schema_version 99"):
            handler.__wrapped__(ctx, make_inputs())

    def test_zero_item_artifact_skips_when_configured(self):
        """A face pass over a landscape shot writes a real artifact with zero
        parts — 'ran and found nothing', which skipIfEmpty records honestly."""
        s3, uri = _build_artifact([])
        ctx = _artifact_ctx(s3, uri=uri, skipIfEmpty=True)
        result = handler.__wrapped__(ctx, make_inputs())
        seg = result.data["segments_written"]
        assert seg["segment_count"] == 0
        assert seg["gate_reason"] == "skipped_empty_items"
        assert ctx.http.post_calls == []

    def test_zero_item_artifact_raises_without_skip(self):
        s3, uri = _build_artifact([])
        ctx = _artifact_ctx(s3, uri=uri)
        with pytest.raises(ValueError, match="empty item set"):
            handler.__wrapped__(ctx, make_inputs())

    def test_artifact_rows_are_normalized_like_inline_rows(self):
        """A flat producer row from an artifact is wrapped identically, and a
        malformed row names the artifact URI so it is locatable."""
        s3, uri = _build_artifact([{"time_range": _tr(0), "label": "hi", "speaker": "s0"}])
        http = FakeHttpClient(FakeHttpResponse(201, _segments_write_ok(count=1)))
        ctx = _artifact_ctx(s3, http=http, uri=uri)
        handler.__wrapped__(ctx, make_inputs())
        item = http.post_calls[0]["json"]["items"][0]
        assert item["timeRange"] == _tr(0)
        assert item["payload"] == {"label": "hi", "speaker": "s0"}

    def test_malformed_artifact_row_names_the_artifact(self):
        s3, uri = _build_artifact([{"payload": {"label": "no range"}}])
        ctx = _artifact_ctx(s3, uri=uri)
        with pytest.raises(ValueError, match="itemsSourceUri"):
            handler.__wrapped__(ctx, make_inputs())

    def test_reference_to_a_part_is_refused(self):
        s3, _ = _build_artifact(_artifact_rows(2))
        ctx = _artifact_ctx(
            s3, uri=f"s3://{_ARTIFACT_BUCKET}/{_ARTIFACT_PREFIX}part-00000.jsonl.gz"
        )
        with pytest.raises(ValueError, match="manifest.json"):
            handler.__wrapped__(ctx, make_inputs())

    def test_missing_s3_helper_raises(self):
        s3, uri = _build_artifact(_artifact_rows(2))
        ctx = _artifact_ctx(s3, uri=uri)
        ctx.s3 = None
        with pytest.raises(ValueError, match="requires the S3 helper"):
            handler.__wrapped__(ctx, make_inputs())

    def test_non_string_uri_raises(self):
        s3, _ = _build_artifact(_artifact_rows(2))
        ctx = _artifact_ctx(s3, uri=42)
        with pytest.raises(ValueError, match="itemsSourceUri must be"):
            handler.__wrapped__(ctx, make_inputs())


class TestChunking:
    """The chunker is what keeps every call inside the route's 400."""

    def test_splits_on_the_item_cap(self):
        rows = _artifact_rows(SEGMENT_CHUNK_MAX_ITEMS * 2 + 3)
        chunks = list(_chunk_segment_items(rows))
        assert [len(c) for c in chunks] == [
            SEGMENT_CHUNK_MAX_ITEMS,
            SEGMENT_CHUNK_MAX_ITEMS,
            3,
        ]

    def test_splits_on_the_byte_cap_before_the_item_cap(self):
        rows = _artifact_rows(20, size=200)
        chunks = list(_chunk_segment_items(rows, max_bytes=1200))
        assert len(chunks) > 1
        assert sum(len(c) for c in chunks) == 20
        for chunk in chunks:
            body = json.dumps(chunk, separators=(",", ":")).encode("utf-8")
            # Each chunk stays inside the budget once its own framing is
            # discounted (the chunker sizes items, not the list wrapper).
            assert len(body) - (len(chunk) - 1) - 2 <= 1200

    def test_an_oversized_single_item_is_still_emitted(self):
        """No chunking can split one row. Emitting it and letting the route's
        400 name the real size beats looping or silently dropping it."""
        rows = _artifact_rows(1, size=4096)
        chunks = list(_chunk_segment_items(rows, max_bytes=10))
        assert [len(c) for c in chunks] == [1]

    def test_empty_stream_yields_no_chunks(self):
        assert list(_chunk_segment_items([])) == []

    def test_is_lazy(self):
        """Materialising the stream to slice it would put the whole item set
        back in memory — the ceiling the artifact contract exists to avoid."""
        pulled: list[int] = []

        def source():
            for index in range(SEGMENT_CHUNK_MAX_ITEMS * 3):
                pulled.append(index)
                yield {"timeRange": _tr(index), "payload": {}}

        chunks = _chunk_segment_items(source())
        next(chunks)
        # One chunk out means the item cap plus the one row that tripped it.
        assert len(pulled) == SEGMENT_CHUNK_MAX_ITEMS + 1


# ---------------------------------------------------------------------------
# (c) Representation grain
# ---------------------------------------------------------------------------


class TestRepresentationGrain:
    def test_by_literal_id(self):
        assets = FakeAssetAccessor()
        ctx = make_ctx(
            {
                "assetId": "asset-aaa",
                "grain": "representation",
                "representationId": "rep-abc",
                "technical": {"codec": "h264"},
            },
            assets=assets,
        )
        result = handler.__wrapped__(ctx, make_inputs())
        assert assets.reclassify_calls[0]["representation_id"] == "rep-abc"
        assert assets.reclassify_calls[0]["technical"] == {"codec": "h264"}
        assert assets.reclassify_calls[0]["add_purposes"] == []
        assert result.data["representation_updated"]["technical_changed"] is True

    def test_by_purpose(self):
        assets = FakeAssetAccessor()
        ctx = make_ctx(
            {
                "assetId": "asset-aaa",
                "grain": "representation",
                "purpose": "viewing_proxy",
                "technical": {"w": 1920},
            },
            assets=assets,
        )
        handler.__wrapped__(ctx, make_inputs())
        assert assets.find_representation_calls[0]["purpose"] == "viewing_proxy"
        assert assets.reclassify_calls[0]["representation_id"] == "rep-found-001"

    def test_purpose_not_found_raises(self):
        assets = FakeAssetAccessor(find_representation_response=None)
        ctx = make_ctx(
            {"assetId": "a", "grain": "representation", "purpose": "thumbnail"},
            assets=assets,
        )
        with pytest.raises(ValueError, match="No representation found"):
            handler.__wrapped__(ctx, make_inputs())

    def test_no_target_raises(self):
        ctx = make_ctx({"assetId": "a", "grain": "representation"})
        with pytest.raises(ValueError, match="representationId.*purpose"):
            handler.__wrapped__(ctx, make_inputs())

    def test_embed_standard_publishes_block(self):
        events = FakeEventPublisher()
        ctx = make_ctx(
            {
                "assetId": "asset-aaa",
                "grain": "representation",
                "representationId": "rep-abc",
                "technical": {"codec": "h264"},
                "embedStandard": "mediainfo",
            },
            events=events,
        )
        result = handler.__wrapped__(ctx, make_inputs())
        publish = events.publish_calls[0]
        assert publish["detail_type"] == "EmbeddedMetadataExtracted"
        assert publish["detail"]["standards"] == {"mediainfo": {"codec": "h264"}}
        assert publish["detail"]["version_id"] == "ver-3"
        assert "version" not in publish["detail"]
        assert result.data["representation_updated"]["embedded_standard"] == "mediainfo"
        assert result.data["representation_updated"]["embedded_version_id"] == "ver-3"
        assert "embedded_version" not in result.data["representation_updated"]

    def test_embed_only_keeps_the_payload_off_the_representations_technical(self):
        """Raw tags such as EXIF belong to the embedded block alone: merging them into the
        representation's measured `technical` would bury width and height in tags."""
        events = FakeEventPublisher()
        assets = FakeAssetAccessor()
        ctx = make_ctx(
            {
                "assetId": "asset-aaa",
                "grain": "representation",
                "representationId": "rep-abc",
                "technicalSourcePath": "descriptive.exif",
                "embedStandard": "exif",
                "embedOnly": True,
            },
            assets=assets,
            events=events,
        )
        result = handler.__wrapped__(
            ctx, make_inputs({"descriptive": {"exif": {"exif-ifd0-Make": "Example"}}})
        )
        # Nothing about the representation changes, so no change request is sent: the Asset
        # Service refuses one that changes nothing (400), which failed the image pipeline.
        assert assets.reclassify_calls == []
        assert assets.list_representations_calls == ["asset-aaa"]
        publish = events.publish_calls[0]
        assert publish["detail"]["standards"] == {"exif": {"exif-ifd0-Make": "Example"}}
        # The block is written to the file's CURRENT version, read from the asset.
        assert publish["detail"]["version_id"] == "ver-7"
        assert result.data["representation_updated"]["embedded_standard"] == "exif"
        assert result.data["representation_updated"]["embedded_version_id"] == "ver-7"
        assert result.data["representation_updated"]["technical_changed"] is False

    @pytest.mark.parametrize(
        "representations",
        [
            [],
            [{"representationId": "rep-other", "currentVersionId": "ver-1"}],
            [{"representationId": "rep-abc"}],
        ],
    )
    def test_embed_only_needs_the_files_current_version(self, representations):
        """With no version to write the tags to, the step fails instead of losing them."""
        events = FakeEventPublisher()
        assets = FakeAssetAccessor(representations=representations)
        ctx = make_ctx(
            {
                "assetId": "asset-aaa",
                "grain": "representation",
                "representationId": "rep-abc",
                "technicalSourcePath": "descriptive.exif",
                "embedStandard": "exif",
                "embedOnly": True,
            },
            assets=assets,
            events=events,
        )
        with pytest.raises(ValueError, match="current version"):
            handler.__wrapped__(
                ctx, make_inputs({"descriptive": {"exif": {"exif-ifd0-Make": "Example"}}})
            )
        assert events.publish_calls == []

    def test_embed_only_without_a_standard_raises(self):
        ctx = make_ctx(
            {
                "assetId": "a",
                "grain": "representation",
                "representationId": "rep-abc",
                "technical": {"x": 1},
                "embedOnly": True,
            },
        )
        with pytest.raises(ValueError, match="embedOnly requires embedStandard"):
            handler.__wrapped__(ctx, make_inputs())

    def test_embed_standard_without_publisher_raises(self):
        ctx = make_ctx(
            {
                "assetId": "a",
                "grain": "representation",
                "representationId": "rep-abc",
                "technical": {"x": 1},
                "embedStandard": "technical",
            },
            events=None,
        )
        with pytest.raises(ValueError, match="events publisher"):
            handler.__wrapped__(ctx, make_inputs())


# ---------------------------------------------------------------------------
# (d) Grain dispatch + output contract
# ---------------------------------------------------------------------------


class TestGrainDispatchAndOutput:
    def test_unknown_grain_raises(self):
        ctx = make_ctx({"assetId": "a", "grain": "segment"})
        with pytest.raises(ValueError, match="Unknown grain 'segment'"):
            handler.__wrapped__(ctx, make_inputs())

    def test_missing_asset_id_raises(self):
        ctx = make_ctx({"grain": "asset", "namespace": "ns"})
        with pytest.raises(ValueError, match="Missing asset_id"):
            handler.__wrapped__(ctx, FakeNodeInput(data={}))

    def test_asset_id_falls_back_to_inputs(self):
        http = FakeHttpClient()
        ctx = make_ctx({"grain": "asset", "namespace": "ns"}, http=http)
        handler.__wrapped__(ctx, make_inputs({"detail": {"asset_id": "from-detail"}}))
        assert "from-detail" in http.patch_calls[0]["endpoint"]

    def test_all_grain_keys_always_present(self):
        """An absent key is substituted downstream as literal {{...}}."""
        ctx = make_ctx({"assetId": "a", "grain": "asset", "namespace": "ns"})
        result = handler.__wrapped__(ctx, make_inputs())
        for key in ("asset_updated", "segments_written", "representation_updated"):
            assert key in result.data
        assert result.data["segments_written"] is None
        assert result.data["representation_updated"] is None
        assert result.data["grain"] == "asset"

    def test_no_execution_mode_claim_ever_sent(self):
        """Adversarial F1 closure: no code path puts an execution-mode claim
        on the wire."""
        http = FakeHttpClient(FakeHttpResponse(201, _segments_write_ok()))
        ctx = _segments_ctx(http=http)
        handler.__wrapped__(ctx, _segments_inputs())
        asset_http = FakeHttpClient()
        handler.__wrapped__(
            make_ctx({"assetId": "a", "grain": "asset", "namespace": "ns"}, http=asset_http),
            make_inputs(),
        )
        for call in [*http.post_calls, *asset_http.patch_calls]:
            payload = json.dumps(call["json"])
            assert "executionMode" not in payload
            assert "execution_mode" not in payload


# ---------------------------------------------------------------------------
# Asset-id resolution
# ---------------------------------------------------------------------------


class TestAssetIdResolution:
    """Where the asset id comes from, and what happens when it never arrived.

    Observed on a test deployment: every shipped template configures this node with
    ``assetId: "{{nodes.manual_trigger.output.asset_id}}"``, that reference did not
    resolve (the trigger payload spells it ``assetId``), and the middleware's
    resolver returns an unresolved reference UNCHANGED. The literal string went
    into the request path — ``POST /v1/assets/{{nodes.manual_trigger.output
    .asset_id}}/segments/append`` — and the Asset Service answered 403 Access
    denied, which reads as a permissions bug and is not one.

    The resolver is fixed separately; these are the two guarantees this node owes
    regardless: never send an unresolved template as an identifier, and fall back to
    the run's subject when no id was configured.
    """

    def test_an_unresolved_template_reference_is_refused(self):
        ctx = make_ctx(
            {
                "assetId": "{{nodes.manual_trigger.output.asset_id}}",
                "grain": "asset",
                "namespace": "video.shots",
                "value": {"x": 1},
            }
        )
        with pytest.raises(ValueError, match="unresolved template reference"):
            handler.__wrapped__(ctx, FakeNodeInput(data={}))

    def test_the_refusal_names_the_trigger_cause(self):
        ctx = make_ctx({"assetId": "{{nodes.manual_trigger.output.asset_id}}"})
        with pytest.raises(ValueError) as exc:
            handler.__wrapped__(ctx, FakeNodeInput(data={}))
        message = str(exc.value)
        assert "trigger writes no output" in message
        assert "omit 'assetId'" in message

    def test_no_configured_id_falls_back_to_the_run_subject(self):
        # This is what makes a trigger-started run work without every upstream node
        # having to re-emit the asset id.
        http = FakeHttpClient()
        ctx = make_ctx(
            {"grain": "asset", "namespace": "video.shots", "value": {"x": 1}},
            http=http,
            subject_asset_ids=["asset-subject-1"],
        )
        result = handler.__wrapped__(ctx, FakeNodeInput(data={}))
        assert result.data["asset_id"] == "asset-subject-1"

    def test_an_explicit_id_still_wins_over_the_subject(self):
        ctx = make_ctx(
            {
                "assetId": "asset-explicit",
                "grain": "asset",
                "namespace": "video.shots",
                "value": {"x": 1},
            },
            subject_asset_ids=["asset-subject-1"],
        )
        result = handler.__wrapped__(ctx, FakeNodeInput(data={}))
        assert result.data["asset_id"] == "asset-explicit"

    def test_upstream_data_still_wins_over_the_subject(self):
        ctx = make_ctx(
            {"grain": "asset", "namespace": "video.shots", "value": {"x": 1}},
            subject_asset_ids=["asset-subject-1"],
        )
        result = handler.__wrapped__(ctx, make_inputs({"asset_id": "asset-upstream"}))
        assert result.data["asset_id"] == "asset-upstream"

    def test_several_subjects_and_no_explicit_id_is_refused(self):
        # Writing one asset's metadata and reporting success is how the others
        # silently go unwritten.
        ctx = make_ctx(
            {"grain": "asset", "namespace": "video.shots", "value": {"x": 1}},
            subject_asset_ids=["asset-a", "asset-b"],
        )
        with pytest.raises(ValueError, match="several subject assets"):
            handler.__wrapped__(ctx, FakeNodeInput(data={}))

    def test_no_id_anywhere_says_so(self):
        ctx = make_ctx({"grain": "asset", "namespace": "video.shots", "value": {"x": 1}})
        with pytest.raises(ValueError, match="Missing asset_id"):
            handler.__wrapped__(ctx, FakeNodeInput(data={}))


# ---------------------------------------------------------------------------
# The declared output IS the emitted output
# ---------------------------------------------------------------------------
#
# This node's output_schema declared `segments_written.count` in 1.0.0, 1.1.0 and 2.0.0. No
# version ever emitted it — 1.1.0+ emit `segment_count`, and 1.0.0 has no segments grain at
# all — and nothing noticed, because gate G15 checks shipped references against the
# declaration and nothing checks the declaration against the handler. The picker offered a
# field that could never resolve. Asserted here against the real handler, for every grain
# and on both segments paths (a real write, and the gated empty-items no-op).

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    declared_output_paths,
    load_manifest,
)

_MANIFEST = load_manifest(os.path.join(os.path.dirname(__file__), "..", "node-manifest.json"))
_DECLARED = declared_output_paths(_MANIFEST)
#: Children of the segments outcome. All three grain keys are always PRESENT (null when
#: unused), so on the asset and representation grains only these nested paths are absent.
_SEGMENTS_CHILDREN = [p for p in _DECLARED if p.startswith("segments_written.")]


class TestTheDeclaredOutputIsTheEmittedOutput:
    def test_a_real_segments_write(self):
        result = handler.__wrapped__(_segments_ctx(), _segments_inputs())
        assert _SEGMENTS_CHILDREN, (
            "no segments_written paths declared — the lane consumer reads them"
        )
        assert_output_matches_manifest(result.data, _MANIFEST, label="segments")

    def test_the_gated_segments_no_op(self):
        ctx = _segments_ctx(skipIfEmpty=True)
        result = handler.__wrapped__(ctx, _segments_inputs(items=[]))
        assert_output_matches_manifest(result.data, _MANIFEST, label="segments no-op")

    def test_an_asset_write(self):
        ctx = make_ctx(
            {"assetId": "asset-aaa", "grain": "asset", "namespace": "rights", "metadata": {"a": 1}}
        )
        result = handler.__wrapped__(ctx, make_inputs())
        assert_output_matches_manifest(
            result.data, _MANIFEST, absent_ok=_SEGMENTS_CHILDREN, label="asset"
        )

    def test_a_representation_update(self):
        ctx = make_ctx(
            {
                "assetId": "asset-aaa",
                "grain": "representation",
                "representationId": "rep-abc",
                "technical": {"codec": "h264"},
            },
            assets=FakeAssetAccessor(),
        )
        result = handler.__wrapped__(ctx, make_inputs())
        assert_output_matches_manifest(
            result.data, _MANIFEST, absent_ok=_SEGMENTS_CHILDREN, label="representation"
        )

    def test_the_lane_version_a_consumer_pins_is_declared(self):
        """native-diarization-pipeline 1.4.0 reads segments_written.version and records it as
        speaker_turns_version — the exact lane a downstream consumer should read."""
        assert "segments_written.version" in _DECLARED

    def test_count_is_not_a_field_this_node_has(self):
        assert "segments_written.count" not in _DECLARED


# ---------------------------------------------------------------------------
# Generation contributions on the SEGMENTS grain (provenance contract)
# ---------------------------------------------------------------------------

_MODEL = {
    "kind": "model",
    "id": "mdl_pegasus",
    "coordinate": "twelvelabs/pegasus1.5",
    "nameAtWrite": "Pegasus 1.5",
}
_PROMPT = {
    "kind": "prompt",
    "id": "01M3DPF5QVE85DQ512P6KMSZPW",
    "version": 4,
    "coordinate": "news-segment-metadata",
    "nameAtWrite": "News Segment Metadata",
}
_UPSTREAM_CONTRIBUTION = {
    "role": "segmentation",
    "invocationId": "inv-123",
    "model": _MODEL,
    "prompt": _PROMPT,
    "enforcementMode": "tool",
    "hops": 0,
    "sourceStep": "analyze",
}
#: A Models response forwarded verbatim as a payload (its `generation` snapshot).
_AI_UPSTREAM = {
    "provider": {"id": "twelvelabs", "modelId": "pegasus1.5"},
    "diagnostics": {"invocationId": "inv-123", "promptVersion": 4},
    "generation": {
        "invocationId": "inv-123",
        "model": _MODEL,
        "prompt": _PROMPT,
        "enforcementMode": "tool",
    },
}


def _ai_segments_inputs() -> FakeNodeInput:
    inputs = _segments_inputs()
    inputs.generation = [_UPSTREAM_CONTRIBUTION]
    return inputs


def _contributions_of(call) -> list[dict]:
    return call["json"]["producedBy"]["contributions"]


class TestSegmentsContributions:
    def test_lane_write_carries_the_envelope_contributions(self):
        """A lane written from an AI step records the call that produced it — the
        contribution the envelope carried, one hop further."""
        http = FakeHttpClient(FakeHttpResponse(201, _segments_write_ok()))
        handler.__wrapped__(_segments_ctx(http=http), _ai_segments_inputs())
        produced_by = http.post_calls[0]["json"]["producedBy"]
        assert produced_by["runId"] == "nr-run-42"
        [c] = produced_by["contributions"]
        assert c["invocationId"] == "inv-123" and c["hops"] == 1
        assert c["prompt"]["nameAtWrite"] == "News Segment Metadata"
        assert c["sourceStep"] == "analyze" and c["assurance"] == "asserted"
        assert "generatedBy" not in produced_by and "modelId" not in produced_by

    def test_no_contributions_upstream_keeps_the_bare_run(self):
        http = FakeHttpClient(FakeHttpResponse(201, _segments_write_ok()))
        handler.__wrapped__(_segments_ctx(http=http), _segments_inputs())
        produced_by = http.post_calls[0]["json"]["producedBy"]
        assert "contributions" not in produced_by and "generatedBy" not in produced_by
        assert produced_by["runId"] == "nr-run-42"

    def test_fan_in_upstream_contributes_when_the_primary_carries_nothing(self):
        http = FakeHttpClient(FakeHttpResponse(201, _segments_write_ok()))
        inputs = _segments_inputs()
        inputs.inputs = {"analyze_collect": FakeNodeInput(data=dict(_AI_UPSTREAM))}
        handler.__wrapped__(_segments_ctx(http=http), inputs)
        [c] = _contributions_of(http.post_calls[0])
        assert c["prompt"]["id"] == "01M3DPF5QVE85DQ512P6KMSZPW"
        assert c["sourceStep"] == "analyze_collect"

    def test_two_prompts_feeding_one_write_are_both_recorded(self):
        """The lower-thirds case: naming one would be a lie; the list is the contract."""
        http = FakeHttpClient(FakeHttpResponse(201, _segments_write_ok()))
        other = {
            **_UPSTREAM_CONTRIBUTION,
            "invocationId": "inv-456",
            "prompt": {**_PROMPT, "id": "01M3OTHER"},
        }
        inputs = _segments_inputs()
        inputs.inputs = {
            "a": FakeNodeInput(generation=[_UPSTREAM_CONTRIBUTION]),
            "b": FakeNodeInput(generation=[other]),
        }
        handler.__wrapped__(_segments_ctx(http=http), inputs)
        contributions = _contributions_of(http.post_calls[0])
        assert sorted(c["prompt"]["id"] for c in contributions) == [
            "01M3DPF5QVE85DQ512P6KMSZPW",
            "01M3OTHER",
        ]

    def test_a_forwarded_models_response_is_one_hop_further(self):
        http = FakeHttpClient(FakeHttpResponse(201, _segments_write_ok()))
        inputs = _segments_inputs()
        inputs.data.update(_AI_UPSTREAM)
        handler.__wrapped__(_segments_ctx(http=http), inputs)
        [c] = _contributions_of(http.post_calls[0])
        assert (c["invocationId"], c["hops"]) == ("inv-123", 1)

    def test_every_assembly_call_carries_the_same_contributions(self):
        """Chunks and the commit all carry the list, so the version is attributed
        whichever call allocated it."""
        rows = _artifact_rows(SEGMENT_CHUNK_MAX_ITEMS + 5)
        s3, uri = _build_artifact(rows, items_per_part=400)
        http = FakeHttpClient(
            responses=[
                FakeHttpResponse(201, _segments_write_ok(version=9, alias="open", committed=False)),
                FakeHttpResponse(201, _segments_write_ok(version=9, alias="open", committed=False)),
                FakeHttpResponse(200, _commit_ok(version=9, count=len(rows))),
            ]
        )
        ctx = _artifact_ctx(s3, http=http, uri=uri)
        inputs = make_inputs({"asset_id": "asset-aaa"})
        inputs.generation = [_UPSTREAM_CONTRIBUTION]
        handler.__wrapped__(ctx, inputs)
        assert len(http.post_calls) == 3
        for call in http.post_calls:
            [c] = _contributions_of(call)
            assert c["invocationId"] == "inv-123"


# ---------------------------------------------------------------------------
# 3.1.0 — slice writes (a live producer publishing one window at a time)
# ---------------------------------------------------------------------------


def _cue(start: float, duration: float, label: str, rate: float = 1.0) -> dict:
    return {
        "timeRange": {
            "start_time": {"value": start * rate, "rate": rate},
            "duration": {"value": duration * rate, "rate": rate},
        },
        "payload": {"label": label},
    }


def _seconds(time_range: dict) -> tuple[float, float]:
    start = time_range["start_time"]["value"] / time_range["start_time"]["rate"]
    duration = time_range["duration"]["value"] / time_range["duration"]["rate"]
    return round(start, 6), round(start + duration, 6)


class TestSliceWrites:
    """Window cues are timed against the staged clip; the clip starts before the
    window (TAMS segments rarely align with it), so items are moved onto the asset
    timeline, clipped to the window, and the window alone is replaced."""

    def _slice_ctx(self, http, **overrides):
        config = {
            "timeOffsetSeconds": "118.5",
            "sliceStartSeconds": 120,
            "sliceEndSeconds": "180",
            **overrides,
        }
        return _segments_ctx(http=http, **config)

    def test_items_are_moved_clipped_and_sent_as_a_slice(self):
        http = FakeHttpClient(FakeHttpResponse(201, _segments_write_ok(version=4, count=3)))
        cues = [
            _cue(0.0, 1.0, "padding before the window"),  # 118.5-119.5: outside
            _cue(1.0, 2.0, "straddles the start"),  # 119.5-121.5 -> 120-121.5
            _cue(10.0, 2.0, "inside"),  # 128.5-130.5
            _cue(61.0, 1.0, "straddles the end"),  # 179.5-180.5 -> 179.5-180
            _cue(62.0, 1.0, "padding after"),  # 180.5-181.5: outside
        ]
        result = handler.__wrapped__(self._slice_ctx(http), _segments_inputs(cues))

        body = http.post_calls[0]["json"]
        assert body["replaceRange"] == {"startSeconds": 120.0, "endSeconds": 180.0}
        assert body["commit"] is True
        assert [_seconds(i["timeRange"]) for i in body["items"]] == [
            (120.0, 121.5),
            (128.5, 130.5),
            (179.5, 180.0),
        ]
        assert [i["payload"]["label"] for i in body["items"]] == [
            "straddles the start",
            "inside",
            "straddles the end",
        ]
        written = result.data["segments_written"]
        assert written["version"] == 4
        assert written["slice"] == {
            "start_seconds": 120.0,
            "end_seconds": 180.0,
            "offset_seconds": 118.5,
            "items_written": 3,
        }

    def test_each_rational_keeps_its_rate(self):
        http = FakeHttpClient(FakeHttpResponse(201, _segments_write_ok()))
        handler.__wrapped__(
            self._slice_ctx(http, timeOffsetSeconds="120"),
            _segments_inputs([_cue(2.0, 0.5, "frame timed", rate=25.0)]),
        )
        [item] = http.post_calls[0]["json"]["items"]
        assert item["timeRange"]["start_time"] == {"value": 3050.0, "rate": 25.0}
        assert item["timeRange"]["duration"] == {"value": 12.5, "rate": 25.0}

    def test_an_empty_slice_is_still_written_so_a_rerun_clears_it(self):
        """skipIfEmpty is for whole-lane writes; an empty slice is a real answer."""
        http = FakeHttpClient(FakeHttpResponse(201, _segments_write_ok(count=0)))
        result = handler.__wrapped__(
            self._slice_ctx(http, skipIfEmpty=True), _segments_inputs([_cue(0.0, 1.0, "pad")])
        )
        body = http.post_calls[0]["json"]
        assert body["items"] == []
        assert body["replaceRange"] == {"startSeconds": 120.0, "endSeconds": 180.0}
        assert result.data["segments_written"]["slice"]["items_written"] == 0

    def test_an_offset_alone_shifts_a_whole_lane_write(self):
        http = FakeHttpClient(FakeHttpResponse(201, _segments_write_ok()))
        handler.__wrapped__(
            _segments_ctx(http=http, timeOffsetSeconds=30), _segments_inputs([_cue(1.0, 1.0, "a")])
        )
        body = http.post_calls[0]["json"]
        assert "replaceRange" not in body
        assert _seconds(body["items"][0]["timeRange"]) == (31.0, 32.0)

    @pytest.mark.parametrize(
        "overrides",
        [
            {"sliceEndSeconds": ""},
            {"sliceStartSeconds": "-1"},
            {"sliceStartSeconds": "200"},
            {"timeOffsetSeconds": "soon"},
            {"timeOffsetSeconds": True},
            {"publishMode": "propose"},
            {"commit": False},
        ],
    )
    def test_a_malformed_or_unpublishable_slice_is_a_named_error(self, overrides):
        http = FakeHttpClient(FakeHttpResponse(201, _segments_write_ok()))
        with pytest.raises(ValueError):
            handler.__wrapped__(self._slice_ctx(http, **overrides), _segments_inputs())
        assert http.post_calls == []

    def test_a_slice_over_the_item_cap_is_refused_before_any_call(self):
        http = FakeHttpClient(FakeHttpResponse(201, _segments_write_ok()))
        cues = [_cue(1.5 + i * 0.05, 0.01, f"c{i}") for i in range(SEGMENT_CHUNK_MAX_ITEMS + 1)]
        with pytest.raises(ValueError, match="at most"):
            handler.__wrapped__(self._slice_ctx(http), _segments_inputs(cues))
        assert http.post_calls == []


# ---------------------------------------------------------------------------
# 3.2.0 — passThroughInput (steps after a lane write read the data before it)
# ---------------------------------------------------------------------------


class TestPassThroughInput:
    def _inputs(self) -> FakeNodeInput:
        inputs = _segments_inputs()
        inputs.data.update({"story_lane_items": [], "vectors": [{"id": "v1"}], "grain": "x"})
        return inputs

    def test_off_by_default_the_output_is_the_write_result_only(self):
        result = handler.__wrapped__(_segments_ctx(), self._inputs())
        assert set(result.data) == {
            "asset_id",
            "grain",
            "asset_updated",
            "segments_written",
            "representation_updated",
        }

    @pytest.mark.parametrize("flag", [True, "true"])
    def test_on_the_input_data_rides_under_the_write_result(self, flag):
        result = handler.__wrapped__(_segments_ctx(passThroughInput=flag), self._inputs())
        assert result.data["story_lane_items"] == []
        assert result.data["vectors"] == [{"id": "v1"}]
        assert result.data["segments"][0]["payload"] == {"label": "line 0"}
        # The write result wins a shared key: it is this step's documented output.
        assert result.data["grain"] == "segments"
        assert result.data["segments_written"]["segment_count"] == 2

    def test_on_with_an_empty_skipped_write_still_passes_the_input_on(self):
        result = handler.__wrapped__(
            _segments_ctx(passThroughInput=True, skipIfEmpty=True), _segments_inputs([])
        )
        assert result.data["segments"] == []
        assert result.data["segments_written"]["gate_reason"] == "skipped_empty_items"

    def test_false_text_keeps_the_write_result_only(self):
        result = handler.__wrapped__(_segments_ctx(passThroughInput="false"), self._inputs())
        assert "vectors" not in result.data
