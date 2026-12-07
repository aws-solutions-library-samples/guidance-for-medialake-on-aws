"""Tests for the class-routed step-failure DLQ (domain + publisher)."""

from __future__ import annotations

import json

import pytest
from domain.step_dlq import (
    Disposition,
    build_step_failure_record,
    disposition_for_class,
)
from infra.step_dlq import send_step_failures


class TestDisposition:
    @pytest.mark.parametrize(
        ("error_class", "expected"),
        [
            ("throttled", Disposition.AUTO_REDRIVE),
            ("transient", Disposition.AUTO_REDRIVE),
            ("timeout", Disposition.HUMAN_REVIEW),
            ("permanent", Disposition.HUMAN_REVIEW),
            ("contract", Disposition.HUMAN_REVIEW),
            ("credential", Disposition.HUMAN_REVIEW),
            ("stopped", Disposition.HUMAN_REVIEW),
            (None, Disposition.HUMAN_REVIEW),
            ("nonsense", Disposition.HUMAN_REVIEW),
        ],
    )
    def test_disposition_routing(self, error_class, expected):
        assert disposition_for_class(error_class) == expected


class TestBuildRecord:
    def test_classifies_and_routes_contract_error(self):
        rec = build_step_failure_record(
            tenant_id="t1",
            pipeline_id="pl-1",
            execution_id="ex-1",
            step_name="transcode",
            error_type="NodeContractError",
            error_message="bad input",
            node_type="proxy",
            node_version="1.0.0",
            attempt=0,
        )
        assert rec.error_class == "contract"
        assert rec.disposition == Disposition.HUMAN_REVIEW
        assert rec.message_group_id() == "ex-1:transcode"

    def test_throttle_is_auto_redrive(self):
        rec = build_step_failure_record(
            tenant_id="t1",
            pipeline_id="pl-1",
            execution_id="ex-1",
            step_name="s",
            error_type="ThrottlingException",
            error_message="429",
        )
        assert rec.error_class == "throttled"
        assert rec.disposition == Disposition.AUTO_REDRIVE

    def test_unrecognized_defaults_to_human_review(self):
        rec = build_step_failure_record(
            tenant_id="t1",
            pipeline_id="pl-1",
            execution_id="ex-1",
            step_name="s",
            error_type="SomeWeirdError",
            error_message="?",
        )
        assert rec.error_class == "unrecognized"
        assert rec.disposition == Disposition.HUMAN_REVIEW

    def test_message_body_is_json_serialisable(self):
        rec = build_step_failure_record(
            tenant_id="t1",
            pipeline_id="pl-1",
            execution_id="ex-1",
            step_name="s",
            error_type="NodeTimeoutError",
            error_message="deadline",
        )
        body = rec.to_message()
        json.dumps(body)  # must not raise
        assert body["disposition"] == "human_review"
        assert body["error_class"] == "timeout"


class _FakeSqs:
    def __init__(self):
        self.batches = []

    def send_message_batch(self, QueueUrl, Entries):  # noqa: N803 — boto3 kwarg names
        self.batches.append((QueueUrl, Entries))
        return {"Failed": []}


class TestPublisher:
    def _rec(self, **over):
        base = {
            "tenant_id": "t1",
            "pipeline_id": "pl-1",
            "execution_id": "ex-1",
            "step_name": "s",
            "error_type": "NodeThrottledError",
            "error_message": "429",
        }
        base.update(over)
        return build_step_failure_record(**base)

    def test_no_queue_url_is_noop(self):
        fake = _FakeSqs()
        sent = send_step_failures([self._rec()], queue_url="", sqs_client=fake)
        assert sent == 0
        assert fake.batches == []

    def test_sends_with_disposition_attribute(self):
        fake = _FakeSqs()
        sent = send_step_failures([self._rec()], queue_url="https://sqs/x.fifo", sqs_client=fake)
        assert sent == 1
        _url, entries = fake.batches[0]
        attrs = entries[0]["MessageAttributes"]
        assert attrs["disposition"]["StringValue"] == "auto_redrive"
        assert attrs["error_class"]["StringValue"] == "throttled"
        assert entries[0]["MessageGroupId"] == "ex-1:s"

    def test_standard_queue_omits_fifo_fields(self):
        """A Standard (non-.fifo) queue URL must NOT get FIFO-only fields.

        SQS rejects MessageGroupId/MessageDeduplicationId on a Standard queue.
        The per-pipeline step DLQ is Standard, so those fields must be absent.
        """
        fake = _FakeSqs()
        send_step_failures([self._rec()], queue_url="https://sqs/x-step-dlq", sqs_client=fake)
        _url, entries = fake.batches[0]
        assert "MessageGroupId" not in entries[0]
        assert "MessageDeduplicationId" not in entries[0]
        # Attributes still travel for class-based routing.
        assert entries[0]["MessageAttributes"]["disposition"]["StringValue"] == "auto_redrive"

    def test_batches_over_ten(self):
        fake = _FakeSqs()
        recs = [self._rec(step_name=f"s{i}") for i in range(23)]
        sent = send_step_failures(recs, queue_url="https://sqs/x.fifo", sqs_client=fake)
        assert sent == 23
        assert len(fake.batches) == 3  # 10 + 10 + 3

    def test_empty_records_noop(self):
        fake = _FakeSqs()
        assert send_step_failures([], queue_url="https://sqs/x.fifo", sqs_client=fake) == 0


class TestIntentionalStop:
    """A fail-execution step ends the run with ``PipelineStopped``: never dead-lettered."""

    def test_recognised(self):
        from domain.step_dlq import is_intentional_stop

        assert is_intentional_stop("PipelineStopped")
        assert not is_intentional_stop("NodePermanentError")
        assert not is_intentional_stop(None)

    def test_classified_as_stopped(self):
        from domain.error_classes import classify_error_type

        assert classify_error_type("PipelineStopped") == ("stopped", True)

    def test_processor_skips_it(self, monkeypatch):
        from types import SimpleNamespace

        import infra.step_dlq as infra_dlq
        from domain.models import NodeStatus

        from pipelines.workers.execution_event_processor import handler as processor

        sent: list = []
        monkeypatch.setattr(processor, "_resolve_pipeline_step_dlq_url", lambda *_: "https://q")
        monkeypatch.setattr(
            infra_dlq, "send_step_failures", lambda records, queue_url: sent.extend(records)
        )

        def step(name, error_type):
            return SimpleNamespace(
                status=NodeStatus.FAILED, step_name=name, error_type=error_type, error_message="m"
            )

        repo = SimpleNamespace(
            list_step_executions=lambda *_: [
                step("stop", "PipelineStopped"),
                step("wave_1", None),  # the wave's Parallel row: the run's error
                step("real", "NodePermanentError"),
            ]
        )
        processor._dead_letter_failed_steps(
            repo,
            tenant_id="t",
            execution_id="e",
            pipeline_id="p",
            fallback_error_type="PipelineStopped",
            fallback_error_message="NO_MATCH: nothing",
        )
        assert [r.step_name for r in sent] == ["real"]


class TestSyntheticFailureRows:
    """The compiler's handler states re-state a node's failure; they must not become
    a second DLQ record (seen deployed: `boom` and `Handle_n_boom_Error` both
    dead-lettered, and a second redrive that could only fail)."""

    def test_handler_named_by_instance_id_is_synthetic_when_its_node_failed(self):
        from domain.step_dlq import is_synthetic_failure_row

        failed = [("boom", "n_boom"), ("Handle_n_boom_Error", None)]
        assert is_synthetic_failure_row("Handle_n_boom_Error", failed)
        assert not is_synthetic_failure_row("boom", failed)

    def test_handler_without_a_failed_owner_is_kept(self):
        """Nothing else records that failure, so it stays."""
        from domain.step_dlq import is_synthetic_failure_row

        assert not is_synthetic_failure_row("Handle_n_boom_Error", [("Handle_n_boom_Error", None)])
        # The owner row exists but did not fail (e.g. its exit was read as success).
        assert not is_synthetic_failure_row("Handle_n_boom_Error", [("other", "n_other")])

    def test_routed_failure_and_timeout_states_follow_their_state_name(self):
        from domain.step_dlq import is_synthetic_failure_row

        failed = [("boom", "n_boom"), ("boom__failed", None), ("slow__timed_out", None)]
        assert is_synthetic_failure_row("boom__failed", failed)
        assert not is_synthetic_failure_row("slow__timed_out", failed)  # `slow` itself did not fail

    def test_authored_names_are_never_synthetic(self):
        from domain.step_dlq import is_synthetic_failure_row

        failed = [("handle_errors", "n_1"), ("retry__step", "n_2")]
        assert not is_synthetic_failure_row("handle_errors", failed)
        assert not is_synthetic_failure_row("retry__step", failed)

    def test_processor_sends_one_record_per_failure(self, monkeypatch):
        from types import SimpleNamespace

        import infra.step_dlq as infra_dlq
        from domain.models import NodeStatus

        from pipelines.workers.execution_event_processor import handler as processor

        sent: list = []
        monkeypatch.setattr(processor, "_resolve_pipeline_step_dlq_url", lambda *_: "https://q")
        monkeypatch.setattr(
            infra_dlq, "send_step_failures", lambda records, queue_url: sent.extend(records)
        )

        def step(name, instance_id, error_type):
            return SimpleNamespace(
                status=NodeStatus.FAILED,
                step_name=name,
                node_instance_id=instance_id,
                error_type=error_type,
                error_message="m",
            )

        repo = SimpleNamespace(
            list_step_executions=lambda *_: [
                step("boom", "n_boom", "NodePermanentError"),
                step("Handle_n_boom_Error", None, "NodePermanentError"),
                # A handler whose node is NOT among the failed rows is kept.
                step("Handle_n_ghost_Error", None, "States.Runtime"),
            ]
        )
        processor._dead_letter_failed_steps(
            repo,
            tenant_id="t",
            execution_id="e",
            pipeline_id="p",
            fallback_error_type="NodeExecutionFailed",
            fallback_error_message="run failed",
        )
        assert sorted(r.step_name for r in sent) == ["Handle_n_ghost_Error", "boom"]


class TestResolveStepDlqUrl:
    """The resolver must call a method the repository actually has.

    It called `get_pipeline` on a `PipelineRepository` that only has `get`; the
    AttributeError was swallowed at DEBUG and every deployed run resolved to "",
    so the per-step dead-letter path never fired anywhere. The other tests mock
    the resolver, which is why this one drives it against the real repository
    class surface.
    """

    def test_reads_the_manifest_url_through_the_real_repository_method(self, monkeypatch):
        from types import SimpleNamespace

        from infra.repositories import PipelineRepository

        from pipelines.workers.execution_event_processor import handler as processor

        class _Repo(PipelineRepository):
            def __init__(self):  # noqa: D107 — no table needed
                pass

            def get(self, tenant_id, pipeline_id):
                assert (tenant_id, pipeline_id) == ("t", "p")
                return SimpleNamespace(resource_manifest={"step_dlq_url": "https://q/step-dlq"})

        monkeypatch.setattr(processor, "_get_pipeline_repository", lambda: _Repo())
        assert processor._resolve_pipeline_step_dlq_url("t", "p") == "https://q/step-dlq"

    def test_missing_pipeline_or_manifest_resolves_to_empty(self, monkeypatch):
        from types import SimpleNamespace

        from pipelines.workers.execution_event_processor import handler as processor

        monkeypatch.setattr(
            processor, "_get_pipeline_repository", lambda: SimpleNamespace(get=lambda *_: None)
        )
        assert processor._resolve_pipeline_step_dlq_url("t", "p") == ""
        monkeypatch.setattr(
            processor,
            "_get_pipeline_repository",
            lambda: SimpleNamespace(get=lambda *_: SimpleNamespace(resource_manifest=None)),
        )
        assert processor._resolve_pipeline_step_dlq_url("t", "p") == ""
