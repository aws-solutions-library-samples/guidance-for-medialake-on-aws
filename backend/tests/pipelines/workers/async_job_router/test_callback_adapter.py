"""Webhook callbacks resume a parked step through the normal media-lake.nodes path."""

from __future__ import annotations

import json

from pipelines.workers.async_job_router.callback_adapter import adapt_webhook_callback

from . import test_router_handler as router_tests
from .test_router_handler import _make_pending_job, _make_sqs_record


def _callback_event(
    status="completed", output=None, error=None, kind="callback", tenant="t-abc123"
):
    fields = {"status": status}
    if output is not None:
        fields["output"] = output
    if error is not None:
        fields["error"] = error
    return {
        "source": "media-lake.webhooks",
        "detail-type": "WebhookReceived",
        "detail": {
            "tenant_id": tenant,
            "endpoint_id": "whk_abcdefghijklmnopqrstuvwxyz234567",
            "kind": kind,
            "delivery_id": "dlv_x",
            "event_source": "media-lake.nodes",
            "job_id": "custom-job-202",
            "fields": fields,
            "body": {
                "bucket": "b",
                "key": "webhooks/k",
                "content_type": "application/json",
                "size": 1,
                "sha256": "x",
            },
        },
    }


class TestAdapter:
    def test_translates_callback_to_custom_completion(self):
        adapted = adapt_webhook_callback(_callback_event(output={"k": 1}))
        assert adapted["source"] == "media-lake.nodes"
        assert adapted["detail-type"] == "NodeExternalJobCompleted"
        assert adapted["detail"]["job_id"] == "custom-job-202"
        assert adapted["detail"]["tenant_id"] == "t-abc123"
        assert adapted["detail"]["status"] == "completed"
        assert adapted["detail"]["output"] == {"k": 1}

    def test_non_callback_kinds_and_other_sources_pass_through(self):
        trigger = _callback_event(kind="trigger")
        assert adapt_webhook_callback(trigger) is trigger
        other = {"source": "aws.mediaconvert", "detail": {}}
        assert adapt_webhook_callback(other) is other

    def test_identity_comes_from_the_endpoint_not_the_body(self):
        event = _callback_event(output={"job_id": "someone-elses-job", "tenant_id": "t-other"})
        adapted = adapt_webhook_callback(event)
        assert adapted["detail"]["job_id"] == "custom-job-202"
        assert adapted["detail"]["tenant_id"] == "t-abc123"


class TestRouterResumesFromCallback:
    """Reuses the router's mocked AWS harness (not its tests) for the callback cases."""

    _setup_mocks = router_tests.TestProcessRecord._setup_mocks
    _import_process_record = router_tests.TestProcessRecord._import_process_record

    def _pending(self):
        return _make_pending_job(event_source="media-lake.nodes", job_id="custom-job-202")

    def test_success_resumes_the_parked_step(self):
        process = self._import_process_record()
        self.mock_table.get_item.return_value = {"Item": self._pending()}
        process(_make_sqs_record(_callback_event(output={"result": "ok"})))
        self.mock_sfn.send_task_success.assert_called_once()
        assert json.loads(self.mock_sfn.send_task_success.call_args[1]["output"])["status"] == (
            "completed"
        )

    def test_failure_fails_the_parked_step(self):
        process = self._import_process_record()
        self.mock_table.get_item.return_value = {"Item": self._pending()}
        process(_make_sqs_record(_callback_event(status="failed", error="upstream exploded")))
        self.mock_sfn.send_task_failure.assert_called_once()

    def test_wrong_tenant_cannot_resume(self):
        process = self._import_process_record()
        self.mock_table.get_item.return_value = {"Item": self._pending()}
        process(_make_sqs_record(_callback_event(tenant="t-intruder")))
        self.mock_sfn.send_task_success.assert_not_called()
        self.mock_sfn.send_task_failure.assert_not_called()
