"""generate-video 1.0.0: the cap guard, the run limit mid-step, the retry key, dry run, sources, modes."""

from __future__ import annotations

import base64
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import handler as h  # noqa: E402
from medialake_node_core.models import (  # noqa: E402
    IDEMPOTENCY_HEADER,
    GenerationLimitReached,
    ModelInvocationError,
    ModelsClient,
)
from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)
from medialake_node_core.tenant_settings import PipelineGuards  # noqa: E402
from node_middleware import NodeContext, NodeInput, NodePermanentError  # noqa: E402

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")
_FILE_ROWS = tuple(
    f"files[].{k}"
    for k in ("artifact_uri", "job_id", "content_type", "duration_seconds", "provider", "model")
)
_MODEL = {"kind": "alias", "aliasId": "video-cheap"}
_MP4 = b"ftyp-fake-video"


def _done(job_id: str) -> dict[str, Any]:
    return {
        "jobId": job_id,
        "status": "succeeded",
        "provider": "fal",
        "providerModelId": "ltx-video",
        "mediaOutputs": [{"base64": base64.b64encode(_MP4).decode(), "contentType": "video/mp4"}],
    }


class _Models:
    """Fake ``ctx.models``: numbered jobs, an optional refusal at call ``fail_at``."""

    def __init__(self, *, fail_at: int | None = None, error: Exception | None = None) -> None:
        self.fail_at = fail_at
        self.error = error
        self.submits: list[dict[str, Any]] = []
        self.gets: list[str] = []

    def generate_video(self, model, prompt=None, **kwargs):
        if self.fail_at is not None and len(self.submits) == self.fail_at:
            raise self.error
        self.submits.append({"model": model, "prompt": prompt, **kwargs})
        return {"jobId": f"job-{len(self.submits)}", "status": "queued"}

    def get_job(self, job_id):
        self.gets.append(job_id)
        return _done(job_id)


class _S3:
    def __init__(self) -> None:
        self.puts: list[dict[str, Any]] = []

    def put_bytes(self, uri, data, content_type):
        self.puts.append({"uri": uri, "data": data, "content_type": content_type})


def _ctx(models: Any, **config: Any) -> NodeContext:
    ctx = NodeContext(
        tenant_id="t1",
        pipeline_id="p-1",
        execution_id="exec-1",
        instance_id="n_video",
        correlation_id="c1",
        node_id="generate-video",
        version="1.0.0",
        config={"prompt": "Show {{name}}", "model": _MODEL, "async": False, **config},
        s3=_S3(),
        models=models,
        logger=logging.getLogger("test-generate-video"),
        data_bucket="data",
        execution_prefix="executions/t1/p-1/exec-1/",
    )
    return ctx


def _guards(cap: int = 5) -> PipelineGuards:
    return PipelineGuards(
        share_links_enabled=False,
        max_share_link_hours=168,
        max_generations_per_run=cap,
        max_vision_items_per_step=100,
    )


def _run(ctx: NodeContext, data: dict[str, Any] | None = None, *, cap: int = 5):
    with patch.object(h, "read_pipeline_guards", return_value=_guards(cap)) as guards:
        out = h.handler.__wrapped__(
            ctx, NodeInput(data=data if data is not None else {"name": "hi"})
        )
    guards.assert_called_once_with(ctx.http, ctx.tenant_id)
    return out


# --- the cap guard -----------------------------------------------------------------


def test_count_over_the_run_cap_fails_before_any_call() -> None:
    models = _Models()
    with pytest.raises(NodePermanentError, match="GENERATION_COUNT_OVER_CAP") as caught:
        _run(_ctx(models, count=3), cap=2)
    assert "Nothing was submitted" in str(caught.value)
    assert models.submits == [] and models.gets == []


def test_count_at_the_cap_runs() -> None:
    models = _Models()
    out = _run(_ctx(models, count=2), cap=2)
    assert len(models.submits) == 2
    assert out.data["count"] == 2


@pytest.mark.parametrize(
    "config",
    [
        {"count": 0},
        {"count": 51},
        {"count": 1.5},
        {"count": True},
        {"duration_seconds": 61},
        {"duration_seconds": 0},
        {"prompt": ""},
        {"prompt": "{{missing}}"},
        {"prompt": "", "source_asset_id": "a-1", "image_url": "https://x/f.png"},
        {"image_url": "http://x/f.png"},
        {"image_url": "s3://b/f.png"},
        {"model": None},
        {"async": True, "count": 2},
    ],
)
def test_bad_settings_fail_before_any_call(config: dict[str, Any]) -> None:
    models = _Models()
    with (
        patch.object(h, "read_pipeline_guards", return_value=_guards()) as guards,
        pytest.raises(NodePermanentError),
    ):
        h.handler.__wrapped__(_ctx(models, **config), NodeInput(data={}))
    guards.assert_not_called()
    assert models.submits == []


def test_async_takes_count_one() -> None:
    models = _Models()
    with pytest.raises(NodePermanentError, match="ASYNC_TAKES_ONE"):
        _run(_ctx(models, count=2, **{"async": True}))
    assert models.submits == []


# --- the run limit mid-step ----------------------------------------------------------


def test_run_limit_mid_step_lists_what_was_submitted() -> None:
    limit = GenerationLimitReached(
        "run used 5 of 5", code="RUN_GENERATION_LIMIT", status_code=429, limit=5, used=5
    )
    models = _Models(fail_at=2, error=limit)
    with pytest.raises(NodePermanentError) as caught:
        _run(_ctx(models, count=3))
    text = str(caught.value)
    assert text.startswith("RUN_GENERATION_LIMIT")
    assert "used 5 of 5" in text
    assert "2 job(s) (job-1, job-2)" in text
    assert "keep running" in text
    assert models.gets == []  # nothing is waited on or saved


def test_run_limit_on_the_first_call_says_nothing_was_submitted() -> None:
    limit = GenerationLimitReached("cap", code="RUN_GENERATION_LIMIT", status_code=429)
    models = _Models(fail_at=0, error=limit)
    with pytest.raises(NodePermanentError, match="Nothing was submitted") as caught:
        _run(_ctx(models, count=2))
    assert "used ? of ?" in str(caught.value)


def test_a_server_error_mid_step_is_retryable_and_lists_what_was_submitted() -> None:
    models = _Models(fail_at=1, error=ModelInvocationError("boom", status_code=502))
    with pytest.raises(RuntimeError) as caught:
        _run(_ctx(models, count=2))
    assert not isinstance(caught.value, NodePermanentError)
    assert "1 job(s) (job-1)" in str(caught.value)


def test_a_client_refusal_is_permanent() -> None:
    models = _Models(fail_at=0, error=ModelInvocationError("no", code="POLICY", status_code=403))
    with pytest.raises(NodePermanentError, match="Nothing was submitted"):
        _run(_ctx(models))


# --- the retry key ---------------------------------------------------------------------


class _Resp:
    def __init__(self, status: int, body: dict[str, Any]) -> None:
        self.status_code = status
        self._body = body
        self.text = json.dumps(body)
        self.headers: dict[str, str] = {}

    def json(self) -> dict[str, Any]:
        return self._body


def _real_client(fail_get: bool) -> tuple[ModelsClient, list[dict[str, Any]]]:
    calls: list[dict[str, Any]] = []

    def request_fn(method, url, **kwargs):
        calls.append({"method": method, "url": url, **kwargs})
        if method == "POST":
            n = sum(1 for c in calls if c["method"] == "POST")
            return _Resp(202, {"data": {"jobId": f"job-{n}", "status": "queued"}})
        if fail_get:
            return _Resp(503, {"error": {"code": "UNAVAILABLE", "message": "down"}})
        return _Resp(200, {"data": _done(url.rsplit("/", 1)[-1])})

    client = ModelsClient(
        base_url="https://api.example.com",
        tenant_id="t1",
        correlation_id="c1",
        request_fn=request_fn,
        credentials_provider=lambda: None,
        caller_context={
            "pipeline_id": "p-1",
            "node_id": "generate-video",
            "execution_id": "exec-1",
            "instance_id": "n_video",
        },
    )
    return client, calls


def _post_keys(calls: list[dict[str, Any]]) -> list[str]:
    return [c["headers"][IDEMPOTENCY_HEADER] for c in calls if c["method"] == "POST"]


def test_the_idempotency_key_is_stable_across_a_retry() -> None:
    first, first_calls = _real_client(fail_get=True)
    with pytest.raises(Exception):  # noqa: B017 - the wait fails, the step is retried
        _run(_ctx(first, count=3))

    retry, retry_calls = _real_client(fail_get=False)
    out = _run(_ctx(retry, count=3))

    keys = _post_keys(first_calls)
    assert len(keys) == 3 and len(set(keys)) == 3 and all(keys)
    assert _post_keys(retry_calls) == keys
    # Every submit goes out before the first wait, so the order cannot shift the keys.
    methods = [c["method"] for c in retry_calls]
    assert methods[:3] == ["POST"] * 3 and set(methods[3:]) == {"GET"}
    assert out.data["job_ids"] == ["job-1", "job-2", "job-3"]


# --- dry run ---------------------------------------------------------------------------


def test_dry_run_calls_nothing_and_reports_the_estimate() -> None:
    models = _Models()
    ctx = _ctx(models, count=2, duration_seconds=5, dry_run=True)
    out = _run(ctx, cap=4)
    assert models.submits == [] and models.gets == [] and ctx.s3.puts == []
    assert out.data["dry_run"] is True
    assert out.data["files"] == [] and out.data["artifact_uri"] is None
    assert out.data["estimate"] == {
        "generations": 2,
        "video_seconds": 10,
        "max_generations_per_run": 4,
    }
    assert_output_matches_manifest(out.data, _MANIFEST, handle="video", absent_ok=_FILE_ROWS)


def test_dry_run_still_refuses_a_count_over_the_cap() -> None:
    models = _Models()
    with pytest.raises(NodePermanentError, match="GENERATION_COUNT_OVER_CAP"):
        _run(_ctx(models, count=6, dry_run=True))
    assert models.submits == []


# --- inline, async, collect --------------------------------------------------------------


def test_inline_saves_every_file() -> None:
    models = _Models()
    ctx = _ctx(models, count=2, duration_seconds=3)
    out = _run(ctx)
    assert models.submits[0] == {
        "model": _MODEL,
        "prompt": "Show hi",
        "image_url": None,
        "image": None,
        "duration_seconds": 3,
    }
    assert models.gets == ["job-1", "job-2"]
    assert [p["data"] for p in ctx.s3.puts] == [_MP4, _MP4]
    assert ctx.s3.puts[0]["uri"].endswith("video-job-1.mp4")
    assert out.data["job_ids"] == ["job-1", "job-2"]
    assert out.data["artifact_uri"] == ctx.s3.puts[0]["uri"]
    assert out.data["files"][1]["duration_seconds"] == 3
    assert out.data["estimate"]["video_seconds"] == 6
    assert len(out.artifacts) == 2
    assert_output_matches_manifest(out.data, _MANIFEST, handle="video")


def test_a_failed_job_fails_the_step() -> None:
    models = _Models()
    models.get_job = lambda job_id: {"status": "failed", "error": {"message": "bad frame"}}
    with pytest.raises(RuntimeError, match="bad frame"):
        _run(_ctx(models))


def test_async_emits_the_job_handle() -> None:
    models = _Models()
    out = _run(_ctx(models, duration_seconds=4, **{"async": True}))
    assert models.gets == []
    assert out.data["event_source"] == "media-lake.models"
    assert out.data["job_id"] == "job-1"
    assert out.data["metadata"]["duration_seconds"] == 4
    assert_output_matches_manifest(out.data, _MANIFEST, handle="job_handle")


def test_collect_reads_the_finished_job_without_the_cap_or_a_submit() -> None:
    models = _Models()
    ctx = _ctx(models)
    handle = {
        "event_source": "media-lake.models",
        "job_id": "job-9",
        "metadata": {"job_id": "job-9", "prompt": "Show hi", "duration_seconds": 4, "estimate": {}},
    }
    with patch.object(h, "read_pipeline_guards") as guards:
        out = h.handler.__wrapped__(ctx, NodeInput(data={"job_handle": handle}))
    guards.assert_not_called()
    assert models.submits == [] and models.gets == ["job-9"]
    assert out.data["async"] is True and out.data["job_id"] == "job-9"
    assert out.data["files"][0]["duration_seconds"] == 4


# --- sources and the default mode -----------------------------------------------------------


def test_a_source_asset_is_sent_as_a_media_reference() -> None:
    models = _Models()
    out = _run(_ctx(models, prompt="", source_asset_id="{{asset}}"), data={"asset": "a-7"})
    assert models.submits[0]["prompt"] is None
    assert models.submits[0]["image"] == {"kind": "asset", "assetId": "a-7"}
    assert models.submits[0]["image_url"] is None
    assert out.data["source_asset_id"] == "a-7"
    assert_output_matches_manifest(out.data, _MANIFEST, handle="video")


def test_an_image_url_is_passed_through() -> None:
    models = _Models()
    _run(_ctx(models, image_url="data:image/png;base64,AAAA"))
    assert models.submits[0]["image_url"] == "data:image/png;base64,AAAA"
    assert models.submits[0]["image"] is None


def test_asynchronous_is_the_default() -> None:
    models = _Models()
    ctx = _ctx(models)
    ctx.config.pop("async")
    out = _run(ctx)
    assert models.gets == []
    assert out.data["event_source"] == "media-lake.models"
    assert "source_asset_id" in out.data["metadata"]
    assert_output_matches_manifest(out.data, _MANIFEST, handle="job_handle")
