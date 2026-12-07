"""Shared submit/collect helpers for nodes that queue a Models Service job."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from medialake_node_core.models_jobs import (
    MODELS_EVENT_SOURCE,
    ModelsJobError,
    incoming_models_job,
    models_job_handle,
    read_finished_job,
    read_job_result,
)


class FakeModels:
    def __init__(self, job: dict) -> None:
        self.job = job
        self.calls: list[str] = []

    def get_job(self, job_id: str) -> dict:
        self.calls.append(job_id)
        return self.job


def test_handle_puts_event_source_and_job_id_at_the_top_and_keeps_metadata():
    handle = models_job_handle(
        {"jobId": "j-1", "status": "queued", "estimatedCompletionSeconds": 30},
        metadata={"prompt": "p"},
        asset_id="a-1",
    )
    assert handle == {
        "event_source": MODELS_EVENT_SOURCE,
        "job_id": "j-1",
        "metadata": {"prompt": "p", "job_id": "j-1"},
        "status": "queued",
        "async": True,
        "estimated_completion_seconds": 30,
        "asset_id": "a-1",
    }


def test_handle_refuses_a_submission_without_a_job_id():
    with pytest.raises(ModelsJobError, match="without returning a jobId"):
        models_job_handle({"status": "queued"})


def test_incoming_handle_only_for_models_jobs():
    ours = {"event_source": MODELS_EVENT_SOURCE, "job_id": "j-1"}
    assert incoming_models_job({"job_handle": ours}) is ours
    assert incoming_models_job({"job_handle": {"event_source": "aws.mediaconvert"}}) is None
    assert incoming_models_job({"subject": "x"}) is None
    assert incoming_models_job(None) is None


def test_read_finished_job_reads_the_named_job():
    models = FakeModels({"status": "succeeded", "result": {"x": 1}})
    job = read_finished_job(
        models, {"event_source": MODELS_EVENT_SOURCE, "metadata": {"job_id": "j-2"}}
    )
    assert job["result"] == {"x": 1}
    assert models.calls == ["j-2"]


@pytest.mark.parametrize(
    ("job", "match"),
    [
        ({"status": "failed", "error": {"code": "C", "message": "blocked"}}, "C: blocked"),
        ({"status": "failed", "result": {"error": {"message": "nested"}}}, "nested"),
        ({"status": "processing"}, "not finished"),
        ({}, "not finished"),
    ],
)
def test_read_finished_job_refuses_failed_and_unfinished_jobs(job, match):
    with pytest.raises(ModelsJobError, match=match):
        read_finished_job(FakeModels(job), {"job_id": "j-1"})


def test_read_finished_job_needs_a_job_id():
    with pytest.raises(ModelsJobError, match="no job_id"):
        read_finished_job(FakeModels({}), {"metadata": {}})


def test_result_inline_or_downloaded():
    assert read_job_result(None, {"result": {"a": 1}}) == {"a": 1}

    http = SimpleNamespace(
        get=lambda url: SimpleNamespace(status_code=200, json=lambda: {"big": True}),
    )
    assert read_job_result(http, {"result": {}, "resultRef": {"url": "https://s3/x"}}) == {
        "big": True
    }


@pytest.mark.parametrize(
    ("http", "job", "match"),
    [
        (None, {"status": "succeeded"}, "neither"),
        (None, {"resultRef": {"url": "https://s3/x"}}, "ctx.http is not wired"),
        (
            SimpleNamespace(get=lambda url: SimpleNamespace(status_code=403, json=dict)),
            {"resultRef": {"url": "https://s3/x"}},
            "status 403",
        ),
        (
            SimpleNamespace(get=lambda url: SimpleNamespace(status_code=200, json=lambda: [1])),
            {"resultRef": {"url": "https://s3/x"}},
            "not a JSON object",
        ),
    ],
)
def test_result_failures_are_named(http, job, match):
    with pytest.raises(ModelsJobError, match=match):
        read_job_result(http, job)
