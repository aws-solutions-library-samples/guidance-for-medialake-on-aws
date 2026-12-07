"""The node's contract: what it submits, in how many requests, and what it hands over.

`test_batching.py` covers the arithmetic. What matters here is that a 441-utterance asset — the
case that could not be voiceprinted at all — becomes two requests, that every batch is queued
before any is awaited, and that the handover carries exactly what ``voice-embed`` reads.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import handler as h
import pytest
from node_middleware import NodeContractError, NodeInput

_run = h.handler.__wrapped__

AUDIO = "s3://bucket/derived/asset/asr.wav"


class FakeModels:
    """Records every invoke and answers each poll as succeeded, echoing the ids it was sent."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.order: list[str] = []

    def invoke(self, model: Any, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        self.calls.append({"model": model, "payload": payload, **kwargs})
        self.order.append(f"submit:{kwargs['metadata']['batchIndex']}")
        return {"jobId": f"job-{len(self.calls)}", "status": "queued"}

    def get_job(self, job_id: str) -> dict[str, Any]:
        self.order.append(f"poll:{job_id}")
        index = int(job_id.rsplit("-", 1)[1]) - 1
        sent = self.calls[index]["payload"]["regions"]
        return {
            "status": "succeeded",
            "result": {
                "items": [{"id": r["id"], "embedding": [0.1] * 256} for r in sent],
            },
        }


class FakeS3:
    def __init__(self) -> None:
        self.client = MagicMock()


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    models: Any = None
    s3: Any = field(default_factory=FakeS3)
    data_bucket: str = "bucket"
    tenant_id: str = "default"
    node_run_id: str = "run-1"
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "corr-1"
    node_id: str = "voice-embed-batches"
    instance_id: str = "n_embed"
    version: str = "1.0.0"
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0


def _utterances(count: int, *, length: float = 2.0) -> list[dict[str, Any]]:
    """`count` well-spaced utterances, all comfortably in the high tier."""
    return [
        {"id": i, "start": i * (length + 1.0), "end": i * (length + 1.0) + length}
        for i in range(count)
    ]


def _data(count: int, **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "audio_uri": AUDIO,
        "sentences": _utterances(count),
        "overlap_regions": [],
    }
    data.update(overrides)
    return data


def _run_with(config: dict[str, Any], data: dict[str, Any], models: Any = None):
    return _run(FakeCtx(config=config, models=models), NodeInput(data=data))


@pytest.fixture(autouse=True)
def _stub_artifact(monkeypatch: pytest.MonkeyPatch):
    """Capture what would be written rather than reaching S3."""
    written: dict[str, Any] = {}

    class Ref:
        uri = "s3://bucket/artifacts/voiceprint-batches/items.jsonl"

        def to_payload(self) -> dict[str, Any]:
            return {"uri": self.uri, "count": len(written.get("items", []))}

    def fake_write_artifact(client, *, bucket, tenant_id, run_id, stage, items, producer):
        written.update(stage=stage, items=list(items), producer=producer, bucket=bucket)
        return Ref()

    monkeypatch.setattr(h, "write_artifact", fake_write_artifact)
    return written


class TestTheCaseThatCouldNotBeVoiceprinted:
    def test_441_utterances_become_three_requests(self, _stub_artifact) -> None:
        """The 61-minute asset. Before this node it was refused outright at the cap.

        Three requests, not two: the binding cap is the Models Service's 200, not the serving
        image's 256 — a 256-region batch is rejected at the REST boundary with "Invalid request
        body", which is exactly how the difference was found.
        """
        models = FakeModels()
        out = _run_with({}, _data(441), models)

        assert out.data["batch_count"] == 3
        assert [len(c["payload"]["regions"]) for c in models.calls] == [200, 200, 41]
        assert out.data["embedded_items"] == 441

    def test_no_request_ever_exceeds_what_the_api_accepts(self) -> None:
        """The property, not just the arithmetic: nothing this node sends can be rejected for
        size, at any asset length."""
        for count in (199, 200, 201, 441, 1000):
            models = FakeModels()
            _run_with({}, _data(count), models)
            sizes = [len(c["payload"]["regions"]) for c in models.calls]
            assert max(sizes) <= h.MAX_REGIONS_PER_REQUEST, f"{count} utterances -> {sizes}"

    def test_every_utterance_reaches_exactly_one_request(self) -> None:
        models = FakeModels()
        _run_with({}, _data(441), models)

        sent = [r["id"] for c in models.calls for r in c["payload"]["regions"]]
        assert sent == list(range(441)), "ids must be contiguous, in order, and unique"

    def test_the_handover_carries_every_vector(self, _stub_artifact) -> None:
        _run_with({}, _data(441), FakeModels())
        assert len(_stub_artifact["items"]) == 441
        assert _stub_artifact["stage"] == h.ARTIFACT_STAGE

    def test_a_short_asset_still_takes_one_request(self) -> None:
        models = FakeModels()
        out = _run_with({}, _data(40), models)
        assert out.data["batch_count"] == 1 and len(models.calls) == 1

    def test_the_cap_is_the_apis(self) -> None:
        """Stated here too, because the batch sizes above only make sense against it."""
        assert h.MAX_REGIONS_PER_REQUEST == 200


class TestEveryBatchIsQueuedBeforeAnyIsAwaited:
    def test_all_submits_precede_all_polls(self) -> None:
        """Otherwise the batches run one after another and the wall becomes the sum."""
        models = FakeModels()
        _run_with({}, _data(700), models)

        submits = [i for i, e in enumerate(models.order) if e.startswith("submit:")]
        polls = [i for i, e in enumerate(models.order) if e.startswith("poll:")]
        assert len(submits) == 4
        assert max(submits) < min(polls), f"a poll preceded the last submit: {models.order}"


class TestWhatItSendsToTheModel:
    def test_it_references_wespeaker_by_provider_pair(self) -> None:
        models = FakeModels()
        _run_with({}, _data(10), models)
        assert models.calls[0]["model"] == {
            "providerId": "internal",
            "providerModelId": "wespeaker-voxceleb-resnet34-lm-onnx",
        }
        assert models.calls[0]["mode"] == "audio-embed"
        assert models.calls[0]["async_"] is True

    def test_it_forwards_the_SOFT_floor(self) -> None:
        """Passing the high floor would make the image reject every low-tier region this
        node just decided to embed — the model's judgement blamed for our arithmetic."""
        models = FakeModels()
        _run_with({}, _data(10), models)
        assert models.calls[0]["payload"]["minDurationSec"] == 0.30

    def test_only_id_and_spans_go_to_the_model(self) -> None:
        models = FakeModels()
        _run_with({}, _data(10), models)
        assert all(set(r) == {"id", "spans"} for r in models.calls[0]["payload"]["regions"])

    def test_every_batch_gets_the_same_audio(self) -> None:
        models = FakeModels()
        _run_with({}, _data(441), models)
        assert {c["payload"]["audioUri"] for c in models.calls} == {AUDIO}


class TestTheHandoverVoiceEmbedReads:
    def test_it_carries_the_metadata_the_collector_needs(self) -> None:
        out = _run_with({}, _data(300), FakeModels())
        meta = out.data["metadata"]
        assert len(meta["embeddable_ids"]) == 300
        assert len(meta["utterance_times"]) == 300
        assert len(meta["utterance_quality"]) == 300
        assert meta["model"] == "wespeaker-voxceleb-resnet34-lm-onnx"

    def test_times_and_tiers_are_keyed_by_id_as_strings(self) -> None:
        out = _run_with({}, _data(3), FakeModels())
        meta = out.data["metadata"]
        assert meta["utterance_times"]["0"] == [0.0, 2.0]
        assert meta["utterance_quality"]["0"] == "high"

    def test_the_vectors_are_by_reference_not_inline(self) -> None:
        """441 vectors is over a megabyte; voice-embed records that the inline form
        overflowed a Step Functions payload at about 200 seconds of audio."""
        out = _run_with({}, _data(441), FakeModels())
        assert isinstance(out.data["items_artifact"], dict)
        assert "embedding" not in str(out.data)

    def test_skips_ride_along_so_the_transcript_keeps_the_words(self) -> None:
        data = _data(3)
        data["sentences"].append({"id": 99, "start": 500.0, "end": 500.1})
        out = _run_with({}, data, FakeModels())
        assert [s["id"] for s in out.data["skipped"]] == [99]
        assert "below the" in out.data["skipped"][0]["reason"]

    def test_the_reported_wait_is_the_slowest_batch_not_the_sum(self) -> None:
        """Published so a regression to serial waiting shows up in the output, not just as
        slowness.

        Asserted as "below one poll interval" rather than exactly 0.0: this reads a real
        monotonic clock, so an exact equality is a flake waiting for a slow test run. Every
        batch here resolves on its FIRST poll, so no sleep is needed — and if the handler
        ever waited per batch instead of together, it would sleep between them and this would
        exceed the interval.
        """
        from batching import DEFAULT_POLL_INTERVAL_SECONDS

        out = _run_with({}, _data(441), FakeModels())
        waited = out.data["waited_seconds"]
        assert isinstance(waited, float)
        assert waited < DEFAULT_POLL_INTERVAL_SECONDS


class TestWhatItRefuses:
    def test_an_unresolved_overlap_template_is_refused(self) -> None:
        """The overlap timeline arrives as a whole-value template, which the resolver returns
        as the literal STRING when it does not resolve. That used to fall through to the
        payload path, get ``None``, and be coerced to "no overlap to exclude" — a successful
        run whose every voiceprint sits across the overlap it was supposed to exclude
        (measured 0.0876 → 0.0075 cosine). Refusing is the only outcome that is visible.
        """
        with pytest.raises(NodeContractError, match="overlapRegions did not resolve"):
            _run_with(
                {"overlapRegions": "{{nodes.segment.output.overlap_regions}}"},
                _data(3),
                FakeModels(),
            )

    def test_a_configured_overlap_path_that_carries_nothing_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="overlapPath"):
            _run_with({"overlapPath": "vad.overlap"}, _data(3), FakeModels())

    def test_no_overlap_declared_at_all_is_still_allowed(self) -> None:
        """Absence with nothing declared is legitimate — utterances may have no overlap
        timeline — so it must not become an error alongside the guard above."""
        data = _data(3)
        del data["overlap_regions"]
        out = _run_with({}, data, FakeModels())
        assert out.data["batch_count"] == 1

    def test_nothing_embeddable_returns_a_null_handover_rather_than_submitting(self) -> None:
        """An empty request is refused by the image, so it must never be sent."""
        models = FakeModels()
        data = _data(0, sentences=[{"id": 0, "start": 1.0, "end": 1.05}])
        out = _run_with({}, data, models)

        assert models.calls == []
        assert out.data["items_artifact"] is None
        assert out.data["batch_count"] == 0
        assert len(out.data["skipped"]) == 1

    def test_a_missing_audio_uri_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="no s3:// audio URI"):
            _run_with({}, _data(3, audio_uri=""), FakeModels())

    def test_an_unresolved_audio_template_is_refused(self) -> None:
        with pytest.raises(NodeContractError, match="unresolved variable"):
            _run_with({"audioUri": "{{nodes.x.output.y}}"}, _data(3), FakeModels())

    def test_no_utterances_surfaces_as_a_contract_error(self) -> None:
        with pytest.raises(NodeContractError, match="no utterances"):
            _run_with({}, _data(0, sentences=[]), FakeModels())

    def test_inverted_floors_are_refused(self) -> None:
        with pytest.raises(NodeContractError, match="soft_embedding_min_sec"):
            _run_with(
                {"min_embedding_duration_sec": 0.3, "soft_embedding_min_sec": 0.75},
                _data(3),
                FakeModels(),
            )

    def test_a_duplicate_id_across_batches_is_refused_not_merged(self) -> None:
        """One utterance with two different voiceprints is worse than a failure."""

        class Echoing(FakeModels):
            def get_job(self, job_id: str) -> dict[str, Any]:
                # Every batch echoes id 0, which no disjoint slicing could produce.
                return {"status": "succeeded", "result": {"items": [{"id": 0}]}}

        with pytest.raises(NodeContractError, match="more than one batch"):
            _run_with({}, _data(441), Echoing())

    def test_a_response_without_a_job_id_is_refused(self) -> None:
        class NoJob(FakeModels):
            def invoke(self, model: Any, payload: dict[str, Any], **kwargs: Any):
                self.calls.append({"model": model, "payload": payload, **kwargs})
                return {"status": "completed"}

        with pytest.raises(NodeContractError, match="Nothing can wait on it"):
            _run_with({}, _data(10), NoJob())

    def test_no_models_client_is_a_clear_runtime_error(self) -> None:
        with pytest.raises(RuntimeError, match="ctx.models is not configured"):
            _run_with({}, _data(10), None)


class TestATransientBatchFailureIsRetried:
    SKEW = "Signature not yet current: 20260908T080646Z is still later than 20260908T080629Z"

    class FailFirst(FakeModels):
        def __init__(self, reason: str) -> None:
            super().__init__()
            self.reason = reason

        def get_job(self, job_id: str) -> dict[str, Any]:
            if job_id == "job-1":
                return {"status": "failed", "result": {"error": {"message": self.reason}}}
            return super().get_job(job_id)

    def test_a_signature_skew_resubmits_that_batch(self) -> None:
        models = self.FailFirst(self.SKEW)
        out = _run_with({}, _data(441), models)

        assert len(models.calls) == 4, "three batches plus one resubmission"
        assert out.data["batch_count"] == 3

    def test_the_resubmission_carries_the_SAME_regions(self) -> None:
        models = self.FailFirst(self.SKEW)
        _run_with({}, _data(441), models)

        original = [r["id"] for r in models.calls[0]["payload"]["regions"]]
        retry = [r["id"] for r in models.calls[-1]["payload"]["regions"]]
        assert original == retry
        assert models.calls[-1]["metadata"]["batchIndex"] == 0

    def test_a_real_failure_is_not_retried(self) -> None:
        models = self.FailFirst("Runtime.OutOfMemory")
        with pytest.raises(NodeContractError, match="Runtime.OutOfMemory"):
            _run_with({}, _data(441), models)
        assert len(models.calls) == 3, "no resubmission for a permanent failure"


class TestTheArtifactStageIsOneTheMiddlewareAccepts:
    """``STAGES`` is a closed set, and writing outside it fails the run.

    The first version used ``voiceprint-batches`` and a 61-minute run died on
    "unknown artifact stage 'voiceprint-batches'" — after all 13 transcription windows and the
    alignment had succeeded. The stage is part of the S3 key, so the middleware refuses an
    unrecognised value rather than writing an artifact nothing looks for.

    Checked against the middleware's own set rather than against a literal, so the node cannot
    drift out of it again.
    """

    def test_the_stage_is_in_the_middlewares_closed_set(self) -> None:
        from medialake_node_core.artifact_io import STAGES

        assert h.ARTIFACT_STAGE in STAGES, (
            f"{h.ARTIFACT_STAGE!r} is not one of {sorted(STAGES)}; the write would be refused "
            "at the end of a long run, after every batch had already been paid for"
        )

    def test_the_handover_is_actually_written_under_that_stage(self, _stub_artifact) -> None:
        _run_with({}, _data(441), FakeModels())
        assert _stub_artifact["stage"] == h.ARTIFACT_STAGE

    def test_reusing_the_collectors_stage_cannot_collide_with_it(self) -> None:
        """Both write ``voiceprints``; the prefix is scoped by node_run_id, so they differ.

        This asserts the property the reuse depends on, rather than trusting the comment.
        """
        from medialake_node_core.artifact_io import artifact_prefix

        producer = artifact_prefix("default", "run-batches", h.ARTIFACT_STAGE)
        collector = artifact_prefix("default", "run-collect", h.ARTIFACT_STAGE)
        assert producer != collector
