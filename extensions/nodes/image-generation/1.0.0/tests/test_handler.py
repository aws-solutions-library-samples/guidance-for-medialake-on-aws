"""Unit tests for the image-generation node handler.

Verifies the node delegates image generation to the **Models Service**
(``ctx.models``): it submits a job with the stored tagged model reference,
polls the job to completion, decodes the returned image, and persists it as a
PNG artifact — and never imports a provider SDK (no ``boto3`` Bedrock).
"""

from __future__ import annotations

import base64
import json
import logging
from pathlib import Path
from typing import Any

import handler as handler_module
import pytest
from handler import _wait_for_job, execute
from node_middleware import NodeContext, NodeInput

_PNG_BYTES = b"\x89PNG\r\n\x1a\n-fake-image-bytes"
_PNG_B64 = base64.b64encode(_PNG_BYTES).decode()


class FakeModels:
    """Stub Models client recording calls and replaying job statuses."""

    def __init__(self, job_results: list[dict[str, Any]]) -> None:
        self._job_results = list(job_results)
        self.generate_calls: list[dict[str, Any]] = []
        self.get_job_calls: list[str] = []

    def generate_image(
        self, *, model: Any, prompt: str, config: dict[str, Any], **edit: Any
    ) -> dict[str, Any]:
        self.generate_calls.append({"model": model, "prompt": prompt, "config": config, **edit})
        return {"jobId": "job-123", "status": "queued"}

    def get_job(self, job_id: str) -> dict[str, Any]:
        self.get_job_calls.append(job_id)
        return self._job_results.pop(0)


class FakeS3:
    """Stub S3 helper recording ``put_bytes`` calls (backs ctx.save_artifact)."""

    def __init__(self) -> None:
        self.put_calls: list[dict[str, Any]] = []

    def put_bytes(self, uri: str, data: bytes, content_type: str) -> None:
        self.put_calls.append({"uri": uri, "data": data, "content_type": content_type})


_DIRECT_REF = {
    "kind": "providerModel",
    "providerId": "bedrock",
    "providerModelId": "amazon.nova-canvas-v1:0",
}


def _make_ctx(
    models: FakeModels, s3: FakeS3, *, config_overrides: dict[str, Any] | None = None
) -> NodeContext:
    config: dict[str, Any] = {
        "prompt": "a {{subject}} in space",
        "model": dict(_DIRECT_REF),
        "width": 512,
        "height": 768,
    }
    if config_overrides:
        config.update(config_overrides)
    return NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="image-generation",
        instance_id="inst-1",
        version="1.4.0",
        config=config,
        s3=s3,
        models=models,
        logger=logging.getLogger("test-image-generation"),
        data_bucket="bucket-1",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
    )


def test_submits_stored_ref_polls_and_saves_artifact() -> None:
    models = FakeModels(
        [
            {
                "status": "succeeded",
                "provider": "bedrock",
                "providerModelId": "amazon.nova-canvas-v1:0",
                "mediaOutputs": [{"base64": _PNG_B64}],
            },
        ],
    )
    s3 = FakeS3()
    ctx = _make_ctx(models, s3)

    out = execute.__wrapped__(ctx, NodeInput(data={"subject": "cat"}))

    # Submitted once with the stored tagged ref, the interpolated prompt, and size.
    assert len(models.generate_calls) == 1
    call = models.generate_calls[0]
    assert call["model"] == _DIRECT_REF
    assert call["prompt"] == "a cat in space"
    assert call["config"] == {"size": "512x768"}

    # Polled the returned job.
    assert models.get_job_calls == ["job-123"]

    # Decoded image saved as a PNG artifact via ctx.save_artifact → s3.put_bytes.
    assert len(s3.put_calls) == 1
    assert s3.put_calls[0]["data"] == _PNG_BYTES
    assert s3.put_calls[0]["content_type"] == "image/png"
    assert s3.put_calls[0]["uri"].endswith(".png")

    # Output reports the artifact and the provider/model the service resolved.
    assert out.data["artifact_uri"] == s3.put_calls[0]["uri"]
    assert out.data["job_id"] == "job-123"
    assert out.data["provider"] == "bedrock"
    assert out.data["model"] == "amazon.nova-canvas-v1:0"
    assert out.data["width"] == 512
    assert out.data["height"] == 768
    assert len(out.artifacts) == 1


def test_passes_string_model_reference_through() -> None:
    models = FakeModels([{"status": "succeeded", "mediaOutputs": [{"base64": _PNG_B64}]}])
    ctx = _make_ctx(
        models,
        FakeS3(),
        config_overrides={"model": "default-image", "prompt": "static"},
    )

    execute.__wrapped__(ctx, NodeInput(data={}))

    assert models.generate_calls[0]["model"] == "default-image"
    assert models.generate_calls[0]["prompt"] == "static"


def test_missing_prompt_raises() -> None:
    models = FakeModels([])
    ctx = _make_ctx(models, FakeS3(), config_overrides={"prompt": ""})

    with pytest.raises(ValueError, match="prompt"):
        execute.__wrapped__(ctx, NodeInput(data={}))
    assert models.generate_calls == []


def test_missing_model_raises() -> None:
    models = FakeModels([])
    ctx = _make_ctx(models, FakeS3(), config_overrides={"model": "", "prompt": "x"})

    with pytest.raises(ValueError, match="model"):
        execute.__wrapped__(ctx, NodeInput(data={}))
    assert models.generate_calls == []


# ── _wait_for_job polling semantics ──────────────────────────────────────


def _clock(values: list[float]):
    it = iter(values)
    return lambda: next(it)


def test_wait_for_job_polls_until_succeeded() -> None:
    models = FakeModels(
        [
            {"status": "processing"},
            {"status": "queued"},
            {"status": "succeeded", "mediaOutputs": [{"base64": _PNG_B64}]},
        ],
    )
    ctx = _make_ctx(models, FakeS3())
    sleeps: list[float] = []

    job = _wait_for_job(
        ctx,
        "job-x",
        interval_seconds=0,
        max_wait_seconds=1000,
        sleep_fn=sleeps.append,
        monotonic_fn=_clock([0.0, 1.0, 2.0]),
    )

    assert job["status"] == "succeeded"
    assert models.get_job_calls == ["job-x", "job-x", "job-x"]
    assert sleeps == [0, 0]  # slept between the three polls


def test_wait_for_job_failed_raises() -> None:
    models = FakeModels([{"status": "failed", "result": {"error": {"message": "provider boom"}}}])
    ctx = _make_ctx(models, FakeS3())

    with pytest.raises(RuntimeError, match="provider boom"):
        _wait_for_job(ctx, "job-x", monotonic_fn=_clock([0.0]))


def test_wait_for_job_times_out() -> None:
    models = FakeModels([{"status": "processing"}])
    ctx = _make_ctx(models, FakeS3())

    with pytest.raises(TimeoutError, match="did not complete"):
        _wait_for_job(
            ctx,
            "job-x",
            interval_seconds=0,
            max_wait_seconds=10,
            sleep_fn=lambda _s: None,
            monotonic_fn=_clock([0.0, 100.0]),
        )


def test_handler_has_no_bedrock_sdk_usage() -> None:
    """The node must route through the Models Service, not a provider SDK."""
    source = (Path(__file__).resolve().parents[1] / "src" / "handler.py").read_text()
    assert "boto3" not in source
    assert "bedrock" not in source.lower()


# ── Regressions found by deployed validation on a test deployment ──────────────


def test_lambda_entry_point_is_handler() -> None:
    # Node Lambdas invoke ``handler.handler``. A handler that defines only ``execute``
    # fails every step with Runtime.HandlerNotFound before running any code.
    assert callable(getattr(handler_module, "handler", None))
    assert handler_module.execute is handler_module.handler


class _FakeResponse:
    def __init__(self, data: bytes, content_type: str) -> None:
        self._data = data

        class _Headers:
            @staticmethod
            def get_content_type() -> str:
                return content_type

        self.headers = _Headers()

    def read(self) -> bytes:
        return self._data

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *exc: Any) -> None:
        return None


def test_reads_image_from_presigned_url_when_no_base64(monkeypatch: pytest.MonkeyPatch) -> None:
    # The job worker now stores images in S3 and returns a presigned ``url``
    # instead of inline base64; a reader that expects base64 fails every such job.
    jpeg = b"\xff\xd8\xff-fake-jpeg"
    opened: list[str] = []

    def fake_urlopen(url: str, timeout: float) -> _FakeResponse:
        opened.append(url)
        return _FakeResponse(jpeg, "image/jpeg")

    monkeypatch.setattr(handler_module.urllib.request, "urlopen", fake_urlopen)
    models = FakeModels(
        [
            {
                "status": "succeeded",
                "provider": "higgsfield",
                "providerModelId": "higgsfield-ai/soul/v2/standard",
                "mediaOutputs": [
                    {
                        "s3Uri": "s3://out/tenants/t-1/jobs/job-123/media/image-0.jpg",
                        "url": "https://out.s3.amazonaws.com/image-0.jpg?X-Amz-Signature=x",
                        "contentType": "image/jpeg",
                    }
                ],
            }
        ]
    )
    s3 = FakeS3()
    out = execute.__wrapped__(_make_ctx(models, s3), NodeInput(data={"subject": "cat"}))

    assert opened == ["https://out.s3.amazonaws.com/image-0.jpg?X-Amz-Signature=x"]
    assert s3.put_calls[0]["data"] == jpeg
    assert s3.put_calls[0]["content_type"] == "image/jpeg"
    assert s3.put_calls[0]["uri"].endswith(".jpg")
    assert out.data["provider"] == "higgsfield"


def test_refuses_non_https_media_url() -> None:
    models = FakeModels(
        [{"status": "succeeded", "mediaOutputs": [{"url": "http://example.com/x.png"}]}]
    )
    with pytest.raises(RuntimeError, match="non-HTTPS"):
        execute.__wrapped__(_make_ctx(models, FakeS3()), NodeInput(data={}))


def test_missing_both_base64_and_url_raises() -> None:
    models = FakeModels([{"status": "succeeded", "mediaOutputs": [{"contentType": "image/png"}]}])
    with pytest.raises(RuntimeError, match="neither base64 image data nor a url"):
        execute.__wrapped__(_make_ctx(models, FakeS3()), NodeInput(data={}))


# ---------------------------------------------------------------------------
# Asynchronous mode
# ---------------------------------------------------------------------------

_MANIFEST = json.loads((Path(__file__).resolve().parents[1] / "node-manifest.json").read_text())
_DONE = {
    "status": "succeeded",
    "provider": "fal",
    "providerModelId": "fal-ai/flux/schnell",
    "mediaOutputs": [{"base64": _PNG_B64, "contentType": "image/png"}],
}


def _resumed(job_id: str = "job-123", **metadata: Any) -> dict[str, Any]:
    """What Wait for Async Job hands the collect instance."""
    return {
        "job_handle": {
            "event_source": "media-lake.models",
            "job_id": job_id,
            "metadata": {
                "job_id": job_id,
                "prompt": "a cat in space",
                "width": 512,
                "height": 768,
                **metadata,
            },
        },
        "terminal_status": "COMPLETE",
    }


def test_async_submits_and_emits_a_handle_without_polling() -> None:
    models = FakeModels([])
    s3 = FakeS3()
    ctx = _make_ctx(models, s3, config_overrides={"async": True})

    out = execute.__wrapped__(ctx, NodeInput(data={"subject": "cat"}))

    assert len(models.generate_calls) == 1
    assert models.get_job_calls == []
    assert s3.put_calls == []
    assert out.data["event_source"] == "media-lake.models"
    assert out.data["job_id"] == "job-123"
    assert out.data["metadata"] == {
        "job_id": "job-123",
        "prompt": "a cat in space",
        "width": 512,
        "height": 768,
    }


def test_collect_reads_the_finished_job_and_stores_the_image_without_submitting() -> None:
    models = FakeModels([_DONE])
    s3 = FakeS3()
    ctx = _make_ctx(models, s3, config_overrides={"async": True})

    out = execute.__wrapped__(ctx, NodeInput(data=_resumed()))

    assert models.generate_calls == []
    assert models.get_job_calls == ["job-123"]
    assert s3.put_calls[0]["data"] == _PNG_BYTES
    assert out.data["async"] is True
    assert out.data["prompt"] == "a cat in space"
    assert out.data["provider"] == "fal"


def test_collect_reports_a_failed_job() -> None:
    failed = {"status": "failed", "result": {"error": {"message": "content policy"}}}
    ctx = _make_ctx(FakeModels([failed]), FakeS3())
    with pytest.raises(RuntimeError, match="content policy"):
        execute.__wrapped__(ctx, NodeInput(data=_resumed()))


def test_collect_refuses_a_job_that_is_not_finished() -> None:
    ctx = _make_ctx(FakeModels([{"status": "processing"}]), FakeS3())
    with pytest.raises(RuntimeError, match="not finished"):
        execute.__wrapped__(ctx, NodeInput(data=_resumed()))


def test_a_handle_from_another_source_is_ordinary_upstream_data() -> None:
    """A MediaConvert completion upstream must not be mistaken for an image job."""
    models = FakeModels([_DONE])
    data = {"job_handle": {"event_source": "aws.mediaconvert", "job_id": "mc-1"}, "subject": "x"}
    execute.__wrapped__(_make_ctx(models, FakeS3()), NodeInput(data=data))
    assert len(models.generate_calls) == 1


def test_inline_timeout_says_how_to_switch_to_async() -> None:
    clock = iter([0.0, 100.0])
    ctx = _make_ctx(FakeModels([{"status": "processing"}]), FakeS3())
    with pytest.raises(TimeoutError, match="Asynchronous"):
        _wait_for_job(ctx, "job-123", sleep_fn=lambda _s: None, monotonic_fn=lambda: next(clock))


class TestDeclaredOutputs:
    """Both declared outputs are held to what the handler returns."""

    def test_image_inline_and_collected(self) -> None:
        from medialake_node_core.output_contract import assert_output_matches_manifest

        inline = execute.__wrapped__(_make_ctx(FakeModels([_DONE]), FakeS3()), NodeInput(data={}))
        assert_output_matches_manifest(inline.data, _MANIFEST, handle="image", label="inline")
        collected = execute.__wrapped__(
            _make_ctx(FakeModels([_DONE]), FakeS3()), NodeInput(data=_resumed())
        )
        assert_output_matches_manifest(collected.data, _MANIFEST, handle="image", label="collect")

    def test_job_handle(self) -> None:
        from medialake_node_core.output_contract import assert_output_matches_manifest

        out = execute.__wrapped__(
            _make_ctx(FakeModels([]), FakeS3(), config_overrides={"async": True}),
            NodeInput(data={}),
        )
        assert_output_matches_manifest(
            out.data,
            _MANIFEST,
            handle="job_handle",
            label="submit",
        )


@pytest.mark.parametrize("status", ["cancelled", "timed_out", "error"])
def test_collect_names_a_cancelled_or_timed_out_job(status: str) -> None:
    """Not "not finished, resumed before the job completed": the job is over."""
    job = {"status": status, "error": {"code": "JOB_TIMEOUT", "message": "worker lost"}}
    ctx = _make_ctx(FakeModels([job]), FakeS3())
    with pytest.raises(RuntimeError, match=f"finished as '{status}'.*JOB_TIMEOUT: worker lost"):
        execute.__wrapped__(ctx, NodeInput(data=_resumed()))


# ── Image edit (image-to-image) ──────────────────────────────────────


def test_a_source_asset_sends_an_image_edit_with_its_strength() -> None:
    models = FakeModels([{"status": "succeeded", "mediaOutputs": [{"base64": _PNG_B64}]}])
    ctx = _make_ctx(
        models,
        FakeS3(),
        config_overrides={"source_asset_id": "{{asset}}", "strength": 0.4, "prompt": "at night"},
    )
    execute.__wrapped__(ctx, NodeInput(data={"asset": "asset-77"}))
    call = models.generate_calls[0]
    assert call["image"] == {"kind": "asset", "assetId": "asset-77"}
    assert call["options"] == {"strength": 0.4}


def test_without_a_source_asset_the_request_is_unchanged() -> None:
    models = FakeModels([{"status": "succeeded", "mediaOutputs": [{"base64": _PNG_B64}]}])
    execute.__wrapped__(_make_ctx(models, FakeS3()), NodeInput(data={"subject": "cat"}))
    assert "image" not in models.generate_calls[0] and "options" not in models.generate_calls[0]


def test_a_strength_out_of_range_is_refused() -> None:
    models = FakeModels([])
    ctx = _make_ctx(models, FakeS3(), config_overrides={"source_asset_id": "a-1", "strength": 2})
    with pytest.raises(ValueError, match="strength"):
        execute.__wrapped__(ctx, NodeInput(data={}))
    assert models.generate_calls == []


def test_the_async_handle_remembers_the_source_asset() -> None:
    models = FakeModels([])
    ctx = _make_ctx(models, FakeS3(), config_overrides={"source_asset_id": "a-1", "async": True})
    out = execute.__wrapped__(ctx, NodeInput(data={}))
    assert "a-1" in str(out.data)


def test_the_model_has_no_default() -> None:
    """No default model: Nova Canvas reached end of life."""
    import json
    from pathlib import Path

    manifest = json.loads((Path(__file__).resolve().parents[1] / "node-manifest.json").read_text())
    assert manifest["version"] == "1.0.0"
    model = next(p for p in manifest["parameters"] if p["name"] == "model")
    assert "default" not in model
    assert model["required"] is True
