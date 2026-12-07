"""Lineage publish must notice a rejected PutEvents entry.

``PutEvents`` reports a rejected entry as ``FailedEntryCount > 0`` on an HTTP
200. ``EventPublisher.publish_lineage`` discarded the response, so a dropped
``NodeRunCompleted`` — the ONLY transport for a step's metered units — read as
success, and the decorator logged the (never-reached) exception at DEBUG.

The publisher now retries a rejection or transport error with jitter and
raises ``LineagePublishError`` once the budget is spent; the decorator logs
that at ERROR with the EventBridge ``ErrorCode``. The node run itself is still
not failed — the posture the Java and Rust middlewares already take.
"""

from __future__ import annotations

import logging
from typing import Any
from unittest.mock import patch

import pytest
from medialake_node_core import events as events_mod
from medialake_node_core.events import (
    LINEAGE_PUBLISH_ATTEMPTS,
    EventPublisher,
    LineagePublishError,
    NodeRunStarted,
    build_pipeline_identity,
)


def _event() -> NodeRunStarted:
    return NodeRunStarted(
        tenant_id="t-1",
        node_run_id="nr-1",
        node_instance_id="ni-1",
        pipeline_run_id="pr-1",
        node_id="send-email",
        node_version="1.0.0",
        pipeline=build_pipeline_identity("pipe-1", pipeline_version=1),
        started_at="2026-07-13T10:00:00.000Z",
    )


class _ScriptedClient:
    """Returns the scripted responses in order; a BaseException instance is raised."""

    def __init__(self, *responses: Any) -> None:
        self._responses = list(responses)
        self.calls: list[list[dict[str, Any]]] = []

    def put_events(self, Entries: list[dict[str, Any]]) -> Any:  # noqa: N803
        self.calls.append(Entries)
        response = self._responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


_ACCEPTED = {"FailedEntryCount": 0, "Entries": [{"EventId": "eb-1"}]}
_REJECTED = {
    "FailedEntryCount": 1,
    "Entries": [{"ErrorCode": "ThrottlingException", "ErrorMessage": "slow down"}],
}


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(events_mod.time, "sleep", lambda _s: None)


def _publisher(client: _ScriptedClient) -> EventPublisher:
    return EventPublisher(event_bus_name="bus-1", correlation_id="corr-1", events_client=client)


class TestPublishLineageChecksTheVerdict:
    def test_rejected_entry_is_retried_then_raised_with_error_code(self) -> None:
        client = _ScriptedClient(*([_REJECTED] * LINEAGE_PUBLISH_ATTEMPTS))

        with pytest.raises(LineagePublishError) as exc:
            _publisher(client).publish_lineage(_event())

        assert len(client.calls) == LINEAGE_PUBLISH_ATTEMPTS
        assert exc.value.error_code == "ThrottlingException"
        assert "NodeRunStarted" in str(exc.value)

    def test_rejection_followed_by_acceptance_succeeds(self) -> None:
        client = _ScriptedClient(_REJECTED, _ACCEPTED)

        _publisher(client).publish_lineage(_event())

        assert len(client.calls) == 2
        # The same entry is re-sent, not a re-serialised variant.
        assert client.calls[0] == client.calls[1]

    def test_transport_error_is_retried(self) -> None:
        client = _ScriptedClient(ConnectionError("reset"), _ACCEPTED)

        _publisher(client).publish_lineage(_event())

        assert len(client.calls) == 2

    def test_accepted_first_try_makes_one_call(self) -> None:
        client = _ScriptedClient(_ACCEPTED)

        _publisher(client).publish_lineage(_event())

        assert len(client.calls) == 1

    def test_non_dict_response_is_treated_as_accepted(self) -> None:
        """Existing fakes return ``None``; they must not read as a rejection."""
        client = _ScriptedClient(None)

        _publisher(client).publish_lineage(_event())

        assert len(client.calls) == 1


class TestDecoratorSurfacesTheLoss:
    def test_publish_failure_is_logged_at_error_with_code(self, caplog) -> None:
        from node_middleware import decorator

        class _Ctx:
            events = _publisher(_ScriptedClient(*([_REJECTED] * LINEAGE_PUBLISH_ATTEMPTS)))

        with caplog.at_level(logging.ERROR, logger="node_middleware"):
            decorator._publish_lineage_event(_Ctx(), _event())  # never raises

        record = next(r for r in caplog.records if "Lineage event publish failed" in r.getMessage())
        assert record.levelno == logging.ERROR
        assert record.error_code == "ThrottlingException"
        assert record.detail_type == "NodeRunStarted"
        assert record.node_run_id == "nr-1"

    def test_no_debug_only_swallow_remains(self) -> None:
        """Guardrail: the DEBUG swallow that hid every failure is gone."""
        import inspect

        from node_middleware import decorator

        src = inspect.getsource(decorator._publish_lineage_event)
        assert "logger.debug" not in src
        assert "logger.error" in src

    def test_previous_behaviour_would_have_missed_it(self) -> None:
        """Documentary: with the verdict ignored, the rejected call 'succeeded'."""
        client = _ScriptedClient(_REJECTED)
        with patch.object(
            EventPublisher,
            "_put_entry_checked",
            lambda self, entry: client.put_events(Entries=[entry]),
        ):
            _publisher(client).publish_lineage(_event())  # no error — the old world
        assert len(client.calls) == 1


class TestGenericPublishChecksTheVerdict:
    """Domain events use the same bounded checked path as lineage events."""

    def test_rejected_generic_event_is_retried_then_raised(self) -> None:
        client = _ScriptedClient(*([_REJECTED] * LINEAGE_PUBLISH_ATTEMPTS))

        with pytest.raises(LineagePublishError) as exc:
            _publisher(client).publish("EmbeddedMetadataExtracted", {"asset_id": "a-1"})

        assert len(client.calls) == LINEAGE_PUBLISH_ATTEMPTS
        assert exc.value.error_code == "ThrottlingException"
        assert "EmbeddedMetadataExtracted" in str(exc.value)

    def test_generic_transport_error_then_acceptance_succeeds(self) -> None:
        client = _ScriptedClient(ConnectionError("reset"), _ACCEPTED)

        _publisher(client).publish("EmbeddedMetadataExtracted", {"asset_id": "a-1"})

        assert len(client.calls) == 2
        detail = client.calls[0][0]["Detail"]
        assert '"correlation_id": "corr-1"' in detail


class _ScriptedV2Client:
    """An ``eventbridgev2`` stand-in: records ``EventBusArn`` and entries."""

    def __init__(self, *responses: Any) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def put_events(self, *, EventBusArn: str, Entries: list[dict[str, Any]]) -> Any:  # noqa: N803
        self.calls.append({"EventBusArn": EventBusArn, "Entries": Entries})
        response = self._responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


_V2_ARN = "arn:aws:events:us-east-1:123456789012:event-busv2/bus-1/abcdefghijklmnopqrstuvwxy"


class TestEventsV2Transport:
    """EVENT_BUS_ARN routes lineage to EventsV2 with group and dedup keys."""

    def _publisher(self, v2: _ScriptedV2Client) -> EventPublisher:
        return EventPublisher(
            event_bus_name="bus-1",
            correlation_id="corr-1",
            event_bus_arn=_V2_ARN,
            events_v2_client=v2,
        )

    def test_lineage_goes_to_v2_grouped_by_pipeline_run(self) -> None:
        v2 = _ScriptedV2Client({"Entries": [{"SuccessCode": "PUBLISHED"}]})
        self._publisher(v2).publish_lineage(_event())
        (call,) = v2.calls
        assert call["EventBusArn"] == _V2_ARN
        (entry,) = call["Entries"]
        assert "EventBusName" not in entry
        meta = entry["SystemMetadata"]
        assert meta["EventGroupId"] == "t-1:pipeline_run:pr-1"
        assert len(meta["DeduplicationId"]) == 64

    def test_started_and_completed_have_different_dedup_keys(self) -> None:
        from medialake_node_core.events import _v2_entry

        base = {"Source": "media-lake.pipelines", "Detail": '{"node_run_id": "nr-1"}'}
        started = _v2_entry({**base, "DetailType": "NodeRunStarted"})
        completed = _v2_entry({**base, "DetailType": "NodeRunCompleted"})
        assert (
            started["SystemMetadata"]["DeduplicationId"]
            != completed["SystemMetadata"]["DeduplicationId"]
        )

    def test_deduplicated_is_accepted(self) -> None:
        v2 = _ScriptedV2Client({"Entries": [{"SuccessCode": "DEDUPLICATED"}]})
        self._publisher(v2).publish_lineage(_event())
        assert len(v2.calls) == 1

    def test_v2_rejection_is_retried_then_raised(self) -> None:
        rejected = {"Entries": [{"ErrorCode": "ThrottlingException", "ErrorMessage": "slow"}]}
        v2 = _ScriptedV2Client(*([rejected] * LINEAGE_PUBLISH_ATTEMPTS))
        with pytest.raises(LineagePublishError) as exc:
            self._publisher(v2).publish_lineage(_event())
        assert exc.value.error_code == "ThrottlingException"
        assert len(v2.calls) == LINEAGE_PUBLISH_ATTEMPTS

    def test_injected_classic_client_stays_classic(self, monkeypatch) -> None:
        monkeypatch.setenv("EVENT_BUS_ARN", _V2_ARN)
        client = _ScriptedClient(_ACCEPTED)
        _publisher(client).publish_lineage(_event())
        assert client.calls[0][0]["EventBusName"] == "bus-1"
