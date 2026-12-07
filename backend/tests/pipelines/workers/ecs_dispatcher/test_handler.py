"""Unit tests for the ECS Fargate node dispatcher worker.

The dispatcher's contract: given the SFN ``{context, taskToken}`` event, it
writes dispatch.json inside the execution prefix, derives the task family
from (pipeline_id, alias) with the shared naming helper, and starts exactly
one Fargate task — idempotently across SFN retries of the invoke itself.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

import pipelines.workers.ecs_dispatcher.handler as h
from shared_utilities.resource_naming import build_ecs_task_family_name

PIPELINE_ID = "dc3840c9-1111-2222-3333-444444444444"
EXECUTION_ID = "exec-777"
INSTANCE_ID = "n_stem_proxy"
ALIAS = "stem_proxy"
DATA_BUCKET = "pipeline-data"
PREFIX = f"executions/t-1/{PIPELINE_ID}/{EXECUTION_ID}/"


class _StubEcs:
    def __init__(self) -> None:
        self.run_task_calls: list[dict[str, Any]] = []
        self.live_task_arns: list[str] = []
        self.run_task_failures: list[dict[str, str]] = []
        self.run_task_error: Exception | None = None

    def list_tasks(self, **kwargs: Any) -> dict[str, Any]:
        if kwargs.get("desiredStatus") == "RUNNING" and self.live_task_arns:
            return {"taskArns": self.live_task_arns}
        return {"taskArns": []}

    def run_task(self, **kwargs: Any) -> dict[str, Any]:
        if self.run_task_error is not None:
            raise self.run_task_error
        self.run_task_calls.append(kwargs)
        if self.run_task_failures:
            return {"tasks": [], "failures": self.run_task_failures}
        return {"tasks": [{"taskArn": "arn:aws:ecs:us-east-1:1:task/x"}], "failures": []}


class _StubS3:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, **_: Any) -> None:  # noqa: N803
        self.objects[f"s3://{Bucket}/{Key}"] = Body


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setattr(h, "ECS_CLUSTER_ARN", "arn:aws:ecs:us-east-1:1:cluster/ml2-dev-nodes")
    monkeypatch.setattr(h, "ECS_SUBNET_IDS", "subnet-a,subnet-b")
    monkeypatch.setattr(h, "ECS_SECURITY_GROUP_ID", "sg-1")
    monkeypatch.setattr(h, "RESOURCE_PREFIX", "ml2")
    monkeypatch.setattr(h, "ENVIRONMENT", "dev")


def _event(**config: Any) -> dict[str, Any]:
    return {
        "taskToken": "tok-1",
        "context": {
            "pipeline_id": PIPELINE_ID,
            "execution_id": EXECUTION_ID,
            "tenant_id": "t-1",
            "node_id": "audio-proxy",
            "instance_id": INSTANCE_ID,
            "version": "2.0.0",
            "step_name": ALIAS,
            "data_bucket": DATA_BUCKET,
            "execution_prefix": PREFIX,
            "config": config,
        },
    }


def _invoke(event: dict[str, Any], ecs: _StubEcs, s3: _StubS3) -> dict[str, Any]:
    return h.handler.__wrapped__(event, None, clients={"ecs": ecs, "s3": s3})


class TestDispatch:
    def test_starts_task_with_family_and_dispatch_uri(self):
        ecs, s3 = _StubEcs(), _StubS3()
        result = _invoke(_event(), ecs, s3)

        assert result["dispatched"] is True
        call = ecs.run_task_calls[0]
        expected_family = build_ecs_task_family_name("ml2", "dev", "pipe", PIPELINE_ID[:8], ALIAS)
        assert call["taskDefinition"] == expected_family
        assert call["launchType"] == "FARGATE"
        assert call["networkConfiguration"]["awsvpcConfiguration"]["subnets"] == [
            "subnet-a",
            "subnet-b",
        ]
        assert call["networkConfiguration"]["awsvpcConfiguration"]["assignPublicIp"] == "DISABLED"

        env = {
            e["name"]: e["value"] for e in call["overrides"]["containerOverrides"][0]["environment"]
        }
        dispatch_uri = env["NODE_DISPATCH_URI"]
        assert dispatch_uri == f"s3://{DATA_BUCKET}/{PREFIX}nodes/{INSTANCE_ID}/dispatch.json"
        # The bulky context block is what needs the S3 indirection.
        stored = json.loads(s3.objects[dispatch_uri])
        assert stored["context"]["instance_id"] == INSTANCE_ID

    def test_task_token_is_never_persisted_to_s3(self):
        """The token travels in the override, not in dispatch.json.

        A task token is a capability: whoever holds it can SendTaskSuccess and
        forge this step's outcome. dispatch.json lives under the pipeline-data
        bucket's executions/* prefix, which the API role can read and the
        step-documents route serves — and it is kept deliberately after the run,
        so persisting the token would leave a live forgery credential behind an
        ordinary read path, outliving the state it unlocks.
        """
        ecs, s3 = _StubEcs(), _StubS3()
        _invoke(_event(), ecs, s3)

        call = ecs.run_task_calls[0]
        env = {
            e["name"]: e["value"] for e in call["overrides"]["containerOverrides"][0]["environment"]
        }
        # Delivered out-of-band, where nothing persists it.
        assert env["NODE_TASK_TOKEN"] == "tok-1"

        stored_raw = s3.objects[env["NODE_DISPATCH_URI"]]
        stored = json.loads(stored_raw)
        assert "taskToken" not in stored
        # Belt to that braces: the token must not survive anywhere in the blob,
        # including nested inside the context.
        assert b"tok-1" not in stored_raw
        # Everything the adapter actually needs is still there.
        assert stored["context"]["instance_id"] == INSTANCE_ID

    def test_timeout_config_becomes_soft_deadline_with_margin(self):
        ecs, s3 = _StubEcs(), _StubS3()
        _invoke(_event(timeout_seconds=7200), ecs, s3)
        env = {
            e["name"]: e["value"]
            for e in ecs.run_task_calls[0]["overrides"]["containerOverrides"][0]["environment"]
        }
        assert env["NODE_TIMEOUT_SECONDS"] == str(7200 - 60)

    def test_no_timeout_config_means_no_deadline_env(self):
        ecs, s3 = _StubEcs(), _StubS3()
        _invoke(_event(), ecs, s3)
        names = [
            e["name"]
            for e in ecs.run_task_calls[0]["overrides"]["containerOverrides"][0]["environment"]
        ]
        assert "NODE_TIMEOUT_SECONDS" not in names

    def test_live_task_suppresses_double_dispatch(self):
        ecs, s3 = _StubEcs(), _StubS3()
        ecs.live_task_arns = ["arn:aws:ecs:us-east-1:1:task/already"]
        result = _invoke(_event(), ecs, s3)
        assert result["dispatched"] is False
        assert result["task_arn"] == "arn:aws:ecs:us-east-1:1:task/already"
        assert ecs.run_task_calls == []
        assert s3.objects == {}  # no second dispatch.json write either

    def test_started_by_marker_is_deterministic_and_bounded(self):
        m1 = h.started_by_marker(EXECUTION_ID, INSTANCE_ID)
        m2 = h.started_by_marker(EXECUTION_ID, INSTANCE_ID)
        assert m1 == m2
        assert len(m1) <= 36
        assert h.started_by_marker(EXECUTION_ID, "other") != m1


class TestDispatchFailures:
    def test_missing_task_token_is_contract_error(self):
        with pytest.raises(h.NodeContractError, match="taskToken"):
            _invoke({"context": {}}, _StubEcs(), _StubS3())

    def test_missing_context_field_is_contract_error(self):
        event = _event()
        del event["context"]["step_name"]
        with pytest.raises(h.NodeContractError, match="step_name"):
            _invoke(event, _StubEcs(), _StubS3())

    def test_capacity_failures_raise_transient(self):
        ecs, s3 = _StubEcs(), _StubS3()
        ecs.run_task_failures = [{"reason": "RESOURCE:MEMORY", "detail": ""}]
        with pytest.raises(h.NodeTransientError, match="RESOURCE:MEMORY"):
            _invoke(_event(), ecs, s3)

    def test_unknown_family_raises_contract_error(self):
        ecs, s3 = _StubEcs(), _StubS3()
        ecs.run_task_error = Exception("TaskDefinition not found.")
        with pytest.raises(h.NodeContractError, match="task definition"):
            _invoke(_event(), ecs, s3)

    def test_other_run_task_errors_raise_transient(self):
        ecs, s3 = _StubEcs(), _StubS3()
        ecs.run_task_error = Exception("Rate exceeded")
        with pytest.raises(h.NodeTransientError, match="Rate exceeded"):
            _invoke(_event(), ecs, s3)

    def test_missing_ecs_wiring_is_transient(self, monkeypatch):
        monkeypatch.setattr(h, "ECS_CLUSTER_ARN", "")
        with pytest.raises(h.NodeTransientError, match="ECS_CLUSTER_ARN"):
            _invoke(_event(), _StubEcs(), _StubS3())


# ---------------------------------------------------------------------------
# AWS Batch GPU tier (compute=aws_batch)
# ---------------------------------------------------------------------------


class _StubBatch:
    def __init__(self) -> None:
        self.submit_calls: list[dict[str, Any]] = []
        self.live_jobs: list[dict[str, str]] = []
        self.submit_error: Exception | None = None

    def list_jobs(self, **kwargs: Any) -> dict[str, Any]:
        wanted = kwargs["filters"][0]["values"][0]
        return {"jobSummaryList": [j for j in self.live_jobs if j["jobName"] == wanted]}

    def submit_job(self, **kwargs: Any) -> dict[str, Any]:
        if self.submit_error is not None:
            raise self.submit_error
        self.submit_calls.append(kwargs)
        return {"jobId": "job-123", "jobName": kwargs["jobName"]}


QUEUE = "arn:aws:batch:us-east-1:1:job-queue/ml2-dev-pipeline-node-gpu"


def _batch_event(**config: Any) -> dict[str, Any]:
    event = _event(**config)
    event["context"]["compute"] = "aws_batch"
    event["context"]["node_id"] = "red-raw-mezzanine"
    return event


def _invoke_batch(event, batch: _StubBatch, s3: _StubS3, ecs: _StubEcs | None = None):
    return h.handler.__wrapped__(
        event, None, clients={"ecs": ecs or _StubEcs(), "s3": s3, "batch": batch}
    )


class TestBatchDispatch:
    @pytest.fixture(autouse=True)
    def _queue(self, monkeypatch):
        monkeypatch.setattr(h, "BATCH_JOB_QUEUE_ARN", QUEUE)

    def test_submits_job_by_shared_name_with_token_in_env(self):
        batch, s3, ecs = _StubBatch(), _StubS3(), _StubEcs()
        result = _invoke_batch(_batch_event(timeout_seconds=7200), batch, s3, ecs)

        assert result["dispatched"] is True and result["job_id"] == "job-123"
        assert ecs.run_task_calls == []  # never RunTask for a Batch node
        assert len(batch.submit_calls) == 1
        call = batch.submit_calls[0]
        # Same name the Fargate path uses as a task family — one naming helper.
        assert call["jobDefinition"] == build_ecs_task_family_name(
            "ml2", "dev", "pipe", PIPELINE_ID[:8], ALIAS
        )
        assert call["jobQueue"] == QUEUE
        assert call["jobName"] == h.started_by_marker(EXECUTION_ID, INSTANCE_ID)
        env = {e["name"]: e["value"] for e in call["containerOverrides"]["environment"]}
        assert env["NODE_TASK_TOKEN"] == "tok-1"
        assert (
            env["NODE_DISPATCH_URI"]
            == f"s3://{DATA_BUCKET}/{PREFIX}nodes/{INSTANCE_ID}/dispatch.json"
        )
        assert env["NODE_TIMEOUT_SECONDS"] == str(7200 - 60)
        # dispatch.json persisted without the token, same as the ECS path.
        body = json.loads(next(iter(s3.objects.values())))
        assert "taskToken" not in body

    def test_live_job_suppresses_double_submit(self):
        batch, s3 = _StubBatch(), _StubS3()
        marker = h.started_by_marker(EXECUTION_ID, INSTANCE_ID)
        batch.live_jobs = [{"jobName": marker, "jobId": "job-old", "status": "RUNNING"}]
        result = _invoke_batch(_batch_event(), batch, s3)
        assert result == {"dispatched": False, "job_id": "job-old", "job_name": marker}
        assert batch.submit_calls == []

    def test_finished_job_with_same_name_does_not_suppress(self):
        batch, s3 = _StubBatch(), _StubS3()
        marker = h.started_by_marker(EXECUTION_ID, INSTANCE_ID)
        batch.live_jobs = [{"jobName": marker, "jobId": "job-old", "status": "FAILED"}]
        result = _invoke_batch(_batch_event(), batch, s3)
        assert result["dispatched"] is True

    def test_missing_queue_is_a_contract_error(self, monkeypatch):
        monkeypatch.setattr(h, "BATCH_JOB_QUEUE_ARN", "")
        with pytest.raises(h.NodeContractError, match="BATCH_JOB_QUEUE_ARN"):
            _invoke_batch(_batch_event(), _StubBatch(), _StubS3())

    def test_missing_ecs_wiring_does_not_block_a_batch_dispatch(self, monkeypatch):
        monkeypatch.setattr(h, "ECS_CLUSTER_ARN", "")
        batch = _StubBatch()
        assert _invoke_batch(_batch_event(), batch, _StubS3())["dispatched"] is True

    def test_unknown_job_definition_is_a_contract_error(self):
        batch = _StubBatch()
        batch.submit_error = RuntimeError("ClientException: JobDefinition ml2-dev-pipe-x not found")
        with pytest.raises(h.NodeContractError, match="job definition"):
            _invoke_batch(_batch_event(), batch, _StubS3())

    def test_other_submit_errors_are_transient(self):
        batch = _StubBatch()
        batch.submit_error = RuntimeError("TooManyRequestsException")
        with pytest.raises(h.NodeTransientError):
            _invoke_batch(_batch_event(), batch, _StubS3())

    def test_ecs_node_without_compute_marker_still_uses_run_task(self):
        ecs, s3 = _StubEcs(), _StubS3()
        _invoke(_event(), ecs, s3)
        assert len(ecs.run_task_calls) == 1
