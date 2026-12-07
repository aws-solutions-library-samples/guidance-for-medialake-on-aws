"""Coverage for every SFN state type the terminal history fill writes.

Regression: the history fill (``infra/sfn_history.py``) writes a step row for
Pass, Succeed and Fail states and stamps it with the SFN event id as ordering
evidence, but the vended-log path (subscription filter + ``sfn_events_ingest``)
never projected a canonical event for those types. The coverage reconciler
then found terminal rows whose evidence event could never arrive, and scored
every such run ``partial`` for good — which the canvas showed as "Live —
recording catching up / Partial recording" with no way into Playback.
"""

from __future__ import annotations

import fnmatch
import json
import re

import pytest
from domain.playback_coverage import compute_coverage
from infra.provisioner import SFN_LOG_SUBSCRIPTION_FILTER_PATTERN
from infra.sfn_history import _LIFECYCLE_EVENT_TYPES

TENANT = "tenant-a"
EXEC = "pipe-abc-0001"
ARN = f"arn:aws:states:us-east-1:111122223333:execution:pipe-abc:{EXEC}"


def _filter_globs() -> list[str]:
    return re.findall(r'\$\.type = "([^"]+)"', SFN_LOG_SUBSCRIPTION_FILTER_PATTERN)


def _vended(event_id: int, previous: int, ev_type: str, name: str | None = None) -> str:
    """One vended-log (CloudWatch) SFN history message."""
    entry = {
        "id": str(event_id),
        "previous_event_id": str(previous),
        "type": ev_type,
        "event_timestamp": str(1_786_000_000_000 + event_id * 1000),
        "execution_arn": ARN,
        "redrive_count": "0",
        "details": {"name": name} if name else {},
    }
    return json.dumps(entry)


@pytest.mark.parametrize("history_type", sorted(_LIFECYCLE_EVENT_TYPES))
def test_every_history_filled_type_is_ingested_and_delivered(history_type):
    """A type the history fill writes a row for must reach the ingest as well."""
    from pipelines.workers.sfn_events_ingest.handler import _HISTORY_TYPE_STATUS

    assert history_type in _HISTORY_TYPE_STATUS, (
        f"{history_type} gets a step row from the history fill but is not ingested, "
        "so its evidence event never exists and coverage is stuck at partial"
    )
    assert any(fnmatch.fnmatchcase(history_type, g) for g in _filter_globs()), (
        f"{history_type} is ingested but the subscription filter never delivers it"
    )


@pytest.mark.parametrize(
    ("history_type", "event_type", "status"),
    [
        ("PassStateEntered", "step.started", "running"),
        ("PassStateExited", "step.completed", "succeeded"),
        ("SucceedStateEntered", "step.started", "running"),
        ("SucceedStateExited", "step.completed", "succeeded"),
        # Entering a Fail state IS its failure; it has no Exited event.
        ("FailStateEntered", "step.failed", "failed"),
    ],
)
def test_native_state_types_yield_canonical_events(history_type, event_type, status):
    from pipelines.workers.sfn_events_ingest.handler import (
        canonical_event_for_parsed,
        parse_history_message,
    )

    parsed = parse_history_message(_vended(12, 11, history_type, "flow_step"))
    assert parsed is not None
    assert parsed["status"].value == status
    # Timing rides the row write: an Entered observation starts the step and a
    # terminal one ends it. A Fail state is both at once.
    assert ("start_time" in parsed) == history_type.endswith("StateEntered")
    assert ("end_time" in parsed) == (status != "running")
    event = canonical_event_for_parsed(parsed, TENANT)
    assert event is not None
    assert event["event_type"] == event_type
    assert event["status"] == status
    assert event["source_identity"] == "12"
    assert event["step_name"] == "flow_step"


def test_pass_and_fail_run_verifies_complete():
    """End to end over the pure pieces: history-filled rows + ingested events.

    The run passes through a Pass state, then a Task fails into its Fail
    handler. Before the fix the Pass and Fail rows carried evidence ids no
    event had, and coverage came back ``partial`` with ``sfn_history`` missing.
    """
    from infra.sfn_history import SfnGetHistorySource

    from pipelines.workers.sfn_events_ingest.handler import (
        canonical_event_for_parsed,
        parse_history_message,
    )

    history = [
        (2, 0, "PassStateEntered", "shape_input"),
        (3, 2, "PassStateExited", "shape_input"),
        (4, 3, "TaskStateEntered", "transcode"),
        (5, 4, "TaskScheduled", None),
        (6, 5, "TaskStarted", None),
        (7, 6, "TaskFailed", None),
        (8, 7, "TaskStateExited", "transcode"),
        (9, 8, "FailStateEntered", "Handle_n_transcode_Error"),
    ]

    # Vended-log ingest → canonical events (what the reconciler reads back).
    events = [{"event_type": "execution.started"}, {"event_type": "execution.failed"}]
    for event_id, previous, ev_type, name in history:
        parsed = parse_history_message(_vended(event_id, previous, ev_type, name))
        canonical = canonical_event_for_parsed(parsed, TENANT) if parsed else None
        if canonical is not None:
            events.append(canonical)

    # Terminal history fill → step rows with ordering evidence.
    class _Client:
        def get_paginator(self, _name):
            class _P:
                def paginate(self, **_kw):
                    return iter(
                        [
                            {
                                "events": [
                                    {
                                        "id": i,
                                        "previousEventId": p,
                                        "type": t,
                                        "timestamp": None,
                                        **({"stateEventDetails": {"name": n}} if n else {}),
                                    }
                                    for i, p, t, n in history
                                ]
                            }
                        ]
                    )

            return _P()

    status_by_token = {
        "TaskStateEntered": "running",
        "TaskStateExited": "succeeded",
        "TaskSucceeded": "succeeded",
        "TaskFailed": "failed",
    }
    rows = [
        {
            "step_name": e["step_name"],
            "attempt": 0,
            "status": status_by_token[e["status"]],
            "source_event_id": e.get("source_event_id"),
        }
        for e in SfnGetHistorySource(client=_Client()).get_step_states(ARN)
    ]
    assert {r["step_name"] for r in rows} == {
        "shape_input",
        "transcode",
        "Handle_n_transcode_Error",
    }

    coverage = compute_coverage(
        status="failed",
        end_time="2026-08-08T22:03:20.000Z",
        events=events,
        step_rows=rows,
        verified_at="2026-08-08T22:04:00.000Z",
    )
    assert coverage["missing_sources"] == []
    assert coverage["coverage"] == "complete"
