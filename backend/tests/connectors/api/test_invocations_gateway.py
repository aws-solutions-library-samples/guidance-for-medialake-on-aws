"""InvocationsGateway — CloudWatch Logs Insights integration for the invocation stream (7.2)."""

from __future__ import annotations

from unittest.mock import MagicMock

from botocore.exceptions import ClientError

from connectors.api.invocations_gateway import InvocationsGateway

_CONNECTOR = {"connector_id": "conn-abcdef12"}


def _complete_results() -> dict:
    return {
        "status": "Complete",
        "results": [
            [
                {"field": "@timestamp", "value": "2026-07-08 10:00:00.000"},
                {"field": "invocation_object_key", "value": "videos/ok.mp4"},
                {"field": "invocation_origin", "value": "realtime"},
                {"field": "invocation_outcome", "value": "ingested"},
                {"field": "invocation_error_code", "value": ""},
                {"field": "invocation_duration_ms", "value": "10.0"},
            ],
            [
                {"field": "@timestamp", "value": "2026-07-08 09:00:00.000"},
                {"field": "invocation_object_key", "value": "videos/bad.mp4"},
                {"field": "invocation_origin", "value": "sync"},
                {"field": "invocation_outcome", "value": "failed"},
                {"field": "invocation_error_code", "value": "ACCESS_DENIED"},
                {"field": "invocation_duration_ms", "value": "5.0"},
            ],
        ],
    }


class TestGetRecentInvocations:
    def test_queries_connector_log_group_and_shapes_failure_first(self):
        logs = MagicMock()
        logs.start_query.return_value = {"queryId": "q1"}
        logs.get_query_results.return_value = _complete_results()
        gw = InvocationsGateway(logs_client=logs)

        out = gw.get_recent_invocations(_CONNECTOR, window="24h", limit=50)

        # Failure sorts first regardless of timestamp.
        assert out[0]["objectKey"] == "videos/bad.mp4"
        assert out[0]["errorClass"] == "delivery"
        assert len(out) == 2
        # Queried the connector's own Lambda log group.
        log_group = logs.start_query.call_args.kwargs["logGroupName"]
        assert log_group.startswith("/aws/lambda/")
        assert "conn-abc" in log_group

    def test_poll_connector_reads_its_poll_worker_log_group(self):
        # A poll connector's worker is `{base}-poll`; the ingest name would read a log
        # group that does not exist and leave Recent Failures empty.
        logs = MagicMock()
        logs.start_query.return_value = {"queryId": "q1"}
        logs.get_query_results.return_value = _complete_results()
        gw = InvocationsGateway(logs_client=logs)
        poll = {
            "connector_id": "conn-abcdef12",
            "lambda_function_name": "ml2-dev-conn-abcdef12-poll",
        }

        out = gw.get_recent_invocations(poll)

        assert logs.start_query.call_args.kwargs["logGroupName"] == (
            "/aws/lambda/ml2-dev-conn-abcdef12-poll"
        )
        assert len(out) == 2

    def test_connector_without_function_name_falls_back_to_ingest_log_group(self):
        logs = MagicMock()
        logs.start_query.return_value = {"queryId": "q1"}
        logs.get_query_results.return_value = _complete_results()
        gw = InvocationsGateway(logs_client=logs)

        gw.get_recent_invocations(_CONNECTOR)

        expected = f"/aws/lambda/{gw._names.ingest_lambda('conn-abcdef12')}"
        assert logs.start_query.call_args.kwargs["logGroupName"] == expected
        assert not expected.endswith("-poll")

    def test_filters_forwarded(self):
        logs = MagicMock()
        logs.start_query.return_value = {"queryId": "q1"}
        logs.get_query_results.return_value = _complete_results()
        gw = InvocationsGateway(logs_client=logs)

        out = gw.get_recent_invocations(_CONNECTOR, outcome="failed")
        assert len(out) == 1
        assert out[0]["outcome"] == "failed"

    def test_start_query_failure_degrades_to_empty(self):
        logs = MagicMock()
        logs.start_query.side_effect = ClientError(
            {"Error": {"Code": "ResourceNotFoundException"}}, "StartQuery"
        )
        gw = InvocationsGateway(logs_client=logs)
        assert gw.get_recent_invocations(_CONNECTOR) == []

    def test_query_failed_status_degrades_to_empty(self):
        logs = MagicMock()
        logs.start_query.return_value = {"queryId": "q1"}
        logs.get_query_results.return_value = {"status": "Failed", "results": []}
        gw = InvocationsGateway(logs_client=logs)
        assert gw.get_recent_invocations(_CONNECTOR) == []
