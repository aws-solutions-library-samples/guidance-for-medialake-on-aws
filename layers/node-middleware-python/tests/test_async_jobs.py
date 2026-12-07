"""Unit tests for ``medialake_node_core.async_jobs``.

Covers:
- record shape parity with the router/sweeper expectations (PK/SK/GSI1)
- task-token requirement (only task_token nodes can submit)
- conditional-write dedup for duplicate submits (NFR-P2-4/6)
- input validation (job_type/external_ref/timeout_s)
"""

from __future__ import annotations

import time
from unittest.mock import MagicMock

import pytest
from medialake_node_core.async_jobs import (
    AsyncJobRegistration,
    DuplicateAsyncJobError,
    MissingTaskTokenError,
    build_pending_job_item,
    submit_async_job,
)
from medialake_node_core.context import NodeContext


def _ctx(**overrides) -> NodeContext:
    defaults = dict(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="tenant-1",
        node_id="invoke-pipeline",
        instance_id="node_a",
        version="1.0.0",
        node_run_id="run-abc",
        task_token="token-xyz",
        data_bucket="data-bucket",
        execution_prefix="executions/tenant-1/pipe-1/exec-1/",
    )
    defaults.update(overrides)
    return NodeContext(**defaults)


class _CondFailedError(Exception):
    def __init__(self):
        self.response = {"Error": {"Code": "ConditionalCheckFailedException"}}


class TestBuildPendingJobItem:
    def test_key_schema_matches_router_lookup(self):
        """PK/SK/GSI1 shape must match async_job_router._get_pending_job and
        the sweeper's GSI1 STATUS#pending query."""
        item = build_pending_job_item(
            tenant_id="t1",
            event_source="media-lake.nodes",
            job_id="child-123",
            task_token="tok",
            pipeline_id="p1",
            execution_id="e1",
            instance_id="n1",
            node_run_id="r1",
            correlation_id="c1",
            data_bucket="b",
            execution_prefix="executions/t1/p1/e1/",
            timeout_s=600,
        )
        assert item["PK"] == {"S": "TENANT#t1"}
        assert item["SK"] == {"S": "JOB#media-lake.nodes#child-123"}
        assert item["GSI1PK"] == {"S": "STATUS#pending"}
        assert item["status"] == {"S": "pending"}
        assert item["task_token"] == {"S": "tok"}
        assert item["output_prefix"] == {"S": "executions/t1/p1/e1/nodes/n1/"}
        # timeout_at ~ now + 600
        timeout_at = int(item["timeout_at"]["N"])
        assert abs(timeout_at - (int(time.time()) + 600)) <= 2
        assert item["GSI1SK"]["N"] == item["timeout_at"]["N"]

    def test_metadata_serialized_as_json_string(self):
        item = build_pending_job_item(
            tenant_id="t1",
            event_source="media-lake.nodes",
            job_id="j",
            task_token="tok",
            pipeline_id="p",
            execution_id="e",
            instance_id="n",
            node_run_id="r",
            correlation_id="c",
            data_bucket="b",
            execution_prefix="pfx/",
            timeout_s=60,
            metadata={"child_execution_id": "child-1"},
        )
        assert "child-1" in item["metadata"]["S"]


class TestSubmitAsyncJob:
    def test_writes_conditional_put(self):
        client = MagicMock()
        reg = submit_async_job(
            _ctx(),
            job_type="media-lake.nodes",
            external_ref="child-9",
            timeout_s=900,
            dynamodb_client=client,
            table_name="pending-jobs-test",
        )
        assert isinstance(reg, AsyncJobRegistration)
        assert reg.job_id == "child-9"
        kwargs = client.put_item.call_args.kwargs
        assert kwargs["TableName"] == "pending-jobs-test"
        assert kwargs["ConditionExpression"] == "attribute_not_exists(PK)"
        assert kwargs["Item"]["SK"]["S"] == "JOB#media-lake.nodes#child-9"
        assert kwargs["Item"]["node_run_id"]["S"] == "run-abc"

    def test_duplicate_submit_raises_dedup_error(self):
        client = MagicMock()
        client.put_item.side_effect = _CondFailedError()
        with pytest.raises(DuplicateAsyncJobError):
            submit_async_job(
                _ctx(),
                job_type="media-lake.nodes",
                external_ref="child-9",
                timeout_s=900,
                dynamodb_client=client,
                table_name="t",
            )

    def test_missing_task_token_rejected(self):
        with pytest.raises(MissingTaskTokenError):
            submit_async_job(
                _ctx(task_token=""),
                job_type="media-lake.nodes",
                external_ref="x",
                timeout_s=60,
                dynamodb_client=MagicMock(),
                table_name="t",
            )

    @pytest.mark.parametrize(
        ("job_type", "external_ref", "timeout_s"),
        [
            ("", "x", 60),
            ("media-lake.nodes", "", 60),
            ("media-lake.nodes", "x", 0),
            ("media-lake.nodes", "x", -5),
        ],
    )
    def test_invalid_inputs_rejected(self, job_type, external_ref, timeout_s):
        with pytest.raises(ValueError):
            submit_async_job(
                _ctx(),
                job_type=job_type,
                external_ref=external_ref,
                timeout_s=timeout_s,
                dynamodb_client=MagicMock(),
                table_name="t",
            )

    def test_other_dynamo_errors_propagate(self):
        client = MagicMock()
        client.put_item.side_effect = RuntimeError("boom")
        with pytest.raises(RuntimeError):
            submit_async_job(
                _ctx(),
                job_type="media-lake.nodes",
                external_ref="x",
                timeout_s=60,
                dynamodb_client=client,
                table_name="t",
            )


class _Response:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload

    def json(self):
        return self._payload


class _Http:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.response


class TestCallbackUrls:
    @pytest.fixture(autouse=True)
    def _base_url(self, monkeypatch):
        from medialake_node_core import service_urls

        monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example.com/v1")
        service_urls.reset_cache()
        yield
        service_urls.reset_cache()

    def _ctx_with(self, http):
        return _ctx(http=http)

    def test_mints_callback_before_parking(self):
        http = _Http(
            _Response(
                201,
                {
                    "data": {
                        "endpointId": "whk_x",
                        "url": "https://hooks.example.com/hooks/whk_x",
                        "expiresAt": 1,
                    }
                },
            )
        )
        ddb = MagicMock()
        reg = submit_async_job(
            self._ctx_with(http),
            job_type="media-lake.nodes",
            external_ref="child-1",
            timeout_s=900,
            dynamodb_client=ddb,
            table_name="pending",
            callback=True,
        )
        assert reg.callback_url == "https://hooks.example.com/hooks/whk_x"
        assert reg.callback_secret is None
        url, kwargs = http.calls[0]
        assert url == "https://api.example.com/v1/webhooks/callbacks"
        assert kwargs["json"]["jobId"] == "child-1"
        assert kwargs["json"]["expiresInSeconds"] == 900
        ddb.put_item.assert_called_once()

    def test_signed_callback_returns_the_secret_once(self):
        http = _Http(
            _Response(
                201,
                {
                    "data": {
                        "url": "https://h/hooks/whk_y",
                        "revealedSecrets": {"signing": "whsec_x"},
                    }
                },
            )
        )
        reg = submit_async_job(
            self._ctx_with(http),
            job_type="media-lake.nodes",
            external_ref="child-2",
            timeout_s=60,
            dynamodb_client=MagicMock(),
            table_name="pending",
            callback=True,
            callback_signed=True,
        )
        assert reg.callback_secret == "whsec_x"

    def test_mint_failure_parks_nothing(self):
        from medialake_node_core.async_jobs import CallbackUnavailableError

        ddb = MagicMock()
        with pytest.raises(CallbackUnavailableError):
            submit_async_job(
                self._ctx_with(_Http(_Response(403, {"error": "forbidden"}))),
                job_type="media-lake.nodes",
                external_ref="child-3",
                timeout_s=60,
                dynamodb_client=ddb,
                table_name="pending",
                callback=True,
            )
        ddb.put_item.assert_not_called()

    def test_callbacks_only_for_custom_completions(self):
        with pytest.raises(ValueError):
            submit_async_job(
                self._ctx_with(_Http(_Response(201, {}))),
                job_type="aws.mediaconvert",
                external_ref="mc-1",
                timeout_s=60,
                dynamodb_client=MagicMock(),
                table_name="pending",
                callback=True,
            )


class TestCallbackUrlIsNotRecorded:
    """The callback URL is a bearer credential: the Calls tab must not keep it."""

    @pytest.fixture(autouse=True)
    def _recording(self, monkeypatch):
        from medialake_node_core import call_recorder, service_urls

        monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example.com/v1")
        service_urls.reset_cache()
        call_recorder.start()
        yield
        call_recorder.stop()
        service_urls.reset_cache()

    def test_mint_response_and_later_calls_are_scrubbed(self):
        import json as _json

        from medialake_node_core import call_recorder

        url = "https://hooks.example.com/hooks/whk_secret_token_123"

        class _RecordingHttp(_Http):
            def post(self, target, **kwargs):
                call_recorder.record(
                    kind="http",
                    target=target,
                    operation="POST",
                    response={"body": {"data": {"url": url}}},
                    status=201,
                )
                return super().post(target, **kwargs)

        http = _RecordingHttp(_Response(201, {"data": {"url": url}}))
        submit_async_job(
            _ctx(http=http),
            job_type="media-lake.nodes",
            external_ref="cb-1",
            timeout_s=60,
            dynamodb_client=MagicMock(),
            table_name="pending",
            callback=True,
        )
        call_recorder.record(
            kind="http",
            target="https://receiver.example.com/",
            operation="POST",
            request={"body": {"callback_url": url}},
        )
        document = _json.dumps(call_recorder.stop())
        call_recorder.start()  # the fixture stops it again
        assert "whk_secret_token_123" not in document
        assert document.count("<callback url>") == 2


class TestCancelAsyncJob:
    def _registration(self):
        return AsyncJobRegistration(
            event_source="media-lake.nodes", job_id="cb-1", timeout_at=1, table_name="pending"
        )

    def test_conditional_transition_to_cancelled(self):
        from medialake_node_core.async_jobs import cancel_async_job

        ddb = MagicMock()
        assert cancel_async_job(
            _ctx(), self._registration(), reason="delivery failed", dynamodb_client=ddb
        )
        kwargs = ddb.update_item.call_args.kwargs
        assert kwargs["Key"] == {
            "PK": {"S": "TENANT#tenant-1"},
            "SK": {"S": "JOB#media-lake.nodes#cb-1"},
        }
        assert kwargs["ConditionExpression"] == "#status = :pending"
        assert "REMOVE GSI1PK, GSI1SK" in kwargs["UpdateExpression"]
        assert kwargs["ExpressionAttributeValues"][":cancelled"] == {"S": "cancelled"}

    def test_a_completed_job_is_left_alone(self):
        from medialake_node_core.async_jobs import cancel_async_job

        ddb = MagicMock()
        ddb.update_item.side_effect = _CondFailedError()
        assert not cancel_async_job(_ctx(), self._registration(), reason="x", dynamodb_client=ddb)

    def test_other_errors_propagate(self):
        from medialake_node_core.async_jobs import cancel_async_job

        ddb = MagicMock()
        ddb.update_item.side_effect = RuntimeError("boom")
        with pytest.raises(RuntimeError):
            cancel_async_job(_ctx(), self._registration(), reason="x", dynamodb_client=ddb)
