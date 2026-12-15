"""Unit tests for SfnGetHistorySource (GetExecutionHistory → step entries)."""

from __future__ import annotations

from datetime import UTC, datetime

from infra.sfn_history import SfnGetHistorySource


class _FakePaginator:
    def __init__(self, pages):
        self._pages = pages

    def paginate(self, **_kwargs):
        return iter(self._pages)


class _FakeSfnClient:
    def __init__(self, pages):
        self._pages = pages
        self.calls = []

    def get_paginator(self, name):
        self.calls.append(name)
        return _FakePaginator(self._pages)


def _events(*events):
    return [{"events": list(events)}]


def test_reduces_history_to_one_entry_per_state():
    ts = datetime(2026, 7, 6, 5, 0, 0, tzinfo=UTC)
    client = _FakeSfnClient(
        _events(
            {
                "type": "TaskStateEntered",
                "timestamp": ts,
                "stateEnteredEventDetails": {"name": "n_media_info"},
            },
            {"type": "TaskSucceeded", "timestamp": ts},
            {
                "type": "TaskStateExited",
                "timestamp": ts,
                "stateExitedEventDetails": {"name": "n_media_info"},
            },
            {
                "type": "TaskStateEntered",
                "timestamp": ts,
                "stateEnteredEventDetails": {"name": "n_submit"},
            },
            {
                "type": "TaskStateExited",
                "timestamp": ts,
                "stateExitedEventDetails": {"name": "n_submit"},
            },
        )
    )
    src = SfnGetHistorySource(client=client)
    out = {e["step_name"]: e for e in src.get_step_states("arn:...:exec-1")}
    assert set(out) == {"n_media_info", "n_submit"}
    assert out["n_media_info"]["status"] == "TaskSucceeded"
    assert out["n_media_info"]["start_time"] is not None
    assert out["n_media_info"]["end_time"] is not None
    # start == end here → duration 0ms (present, non-negative).
    assert out["n_media_info"]["duration_ms"] == 0


def test_failure_carries_error_detail_and_wins_rank():
    ts = datetime(2026, 7, 6, 5, 0, 0, tzinfo=UTC)
    client = _FakeSfnClient(
        _events(
            {
                "type": "TaskStateEntered",
                "timestamp": ts,
                "stateEnteredEventDetails": {"name": "transcode"},
            },
            {
                "type": "TaskFailed",
                "timestamp": ts,
                "taskFailedEventDetails": {"error": "States.TaskFailed", "cause": "boom"},
            },
        )
    )
    src = SfnGetHistorySource(client=client)
    [entry] = src.get_step_states("arn:...:exec-2")
    assert entry["step_name"] == "transcode"
    assert entry["status"] == "TaskFailed"
    assert entry["error_type"] == "States.TaskFailed"
    assert entry["error_message"] == "boom"


def test_empty_arn_returns_empty():
    assert SfnGetHistorySource(client=_FakeSfnClient([])).get_step_states("") == []


def test_history_api_error_is_swallowed():
    class _Boom:
        def get_paginator(self, _name):
            raise RuntimeError("throttled")

    assert SfnGetHistorySource(client=_Boom()).get_step_states("arn:...:e") == []


def test_scheduling_noise_ignored():
    ts = datetime(2026, 7, 6, 5, 0, 0, tzinfo=UTC)
    client = _FakeSfnClient(
        _events(
            {"type": "TaskScheduled", "timestamp": ts},
            {"type": "TaskStarted", "timestamp": ts},
        )
    )
    # No *StateEntered with a name → nothing attributable.
    assert SfnGetHistorySource(client=client).get_step_states("arn:...:e") == []


def test_evidence_ids_stamped_from_highest_ranked_transition():
    """Ordering evidence: the reduced entry carries the history event id (and
    predecessor) of the last highest-ranked observation — the named terminal
    transition the vended-log ingest also projects. Regression: history-filled
    rows (native Map state: no NodeRun pre-creates the row) were written
    evidence-less, so coverage could never chain-verify a map run and
    every one sat at coverage=partial."""
    ts = datetime(2026, 7, 6, 5, 0, 0, tzinfo=UTC)
    client = _FakeSfnClient(
        _events(
            {
                "id": 12,
                "previousEventId": 11,
                "type": "MapStateEntered",
                "timestamp": ts,
                "stateEnteredEventDetails": {"name": "fan_out__map"},
            },
            {"id": 49, "previousEventId": 48, "type": "MapStateSucceeded", "timestamp": ts},
            {
                "id": 50,
                "previousEventId": 49,
                "type": "MapStateExited",
                "timestamp": ts,
                "stateExitedEventDetails": {"name": "fan_out__map"},
            },
        )
    )
    src = SfnGetHistorySource(client=client)
    out = {e["step_name"]: e for e in src.get_step_states("arn:...:exec-1")}
    entry = out["fan_out__map"]
    assert entry["status"] == "TaskSucceeded"
    # The equal-rank LATER event (the named Exited transition — the one the
    # vended ingest projects) refreshes the evidence id.
    assert entry["source_event_id"] == "50"
    assert entry["previous_source_event_id"] == "49"


def test_evidence_ids_not_regressed_by_late_lower_rank_event():
    """A late Entered observation must not overwrite terminal evidence."""
    ts = datetime(2026, 7, 6, 5, 0, 0, tzinfo=UTC)
    client = _FakeSfnClient(
        _events(
            {
                "id": 5,
                "type": "TaskStateEntered",
                "timestamp": ts,
                "stateEnteredEventDetails": {"name": "n_task"},
            },
            {
                "id": 9,
                "previousEventId": 8,
                "type": "TaskFailed",
                "timestamp": ts,
                "taskFailedEventDetails": {"name": "n_task", "error": "Boom"},
            },
            {
                "id": 10,
                "type": "TaskStateEntered",
                "timestamp": ts,
                "stateEnteredEventDetails": {"name": "n_task"},
            },
        )
    )
    src = SfnGetHistorySource(client=client)
    out = {e["step_name"]: e for e in src.get_step_states("arn:...:exec-1")}
    assert out["n_task"]["status"] == "TaskFailed"
    assert out["n_task"]["source_event_id"] == "9"


def test_a_parallel_branch_failure_is_recorded_on_its_own_branch():
    """The live history from a dev account (join with all_success): branch a fails
    while branch b was entered after it. "The last state entered" put a's TaskFailed
    on b; previousEventId traces it back to a."""
    ts = datetime(2026, 11, 1, 18, 0, 0, tzinfo=UTC)

    def ev(i, prev, type_, name=None, **detail):
        e = {"id": i, "previousEventId": prev, "type": type_, "timestamp": ts}
        if name or detail:
            e["stateEventDetails"] = {**({"name": name} if name else {}), **detail}
        return e

    client = _FakeSfnClient(
        _events(
            ev(2, 0, "ParallelStateEntered", "Wave_0"),
            ev(3, 2, "ParallelStateStarted"),
            ev(4, 3, "TaskStateEntered", "a"),
            ev(5, 4, "TaskScheduled"),
            ev(6, 3, "TaskStateEntered", "b"),
            ev(7, 6, "TaskScheduled"),
            ev(8, 7, "TaskStarted"),
            ev(9, 5, "TaskStarted"),
            ev(10, 9, "TaskFailed", error="NodeContractError", cause="a broke"),
            ev(11, 10, "TaskStateExited", "a"),
            ev(12, 11, "FailStateEntered", "Handle_n_a_Error"),
        )
    )
    out = {e["step_name"]: e for e in SfnGetHistorySource(client=client).get_step_states("arn:x")}
    assert out["a"]["status"] == "TaskFailed"
    assert out["a"]["error_type"] == "NodeContractError"
    assert out["b"]["status"] == "TaskStateEntered"
    assert "error_type" not in out["b"]


def test_a_parallel_branch_step_functions_cancels_reads_as_aborted():
    """Branch a fails; Step Functions cancels branch b (TaskStateAborted, nameless,
    traced to b through previousEventId). b is aborted with no error of its own."""
    ts = datetime(2026, 11, 2, 18, 0, 0, tzinfo=UTC)

    def ev(i, prev, type_, name=None, **detail):
        e = {"id": i, "previousEventId": prev, "type": type_, "timestamp": ts}
        if name or detail:
            e["stateEventDetails"] = {**({"name": name} if name else {}), **detail}
        return e

    client = _FakeSfnClient(
        _events(
            ev(2, 0, "ParallelStateEntered", "Wave_0"),
            ev(3, 2, "ParallelStateStarted"),
            ev(4, 3, "TaskStateEntered", "a"),
            ev(5, 4, "TaskScheduled"),
            ev(6, 3, "TaskStateEntered", "b"),
            ev(7, 6, "TaskScheduled"),
            ev(8, 7, "TaskStarted"),
            ev(9, 5, "TaskStarted"),
            ev(10, 9, "TaskFailed", error="NodeContractError", cause="a broke"),
            ev(11, 10, "TaskStateExited", "a"),
            ev(12, 11, "FailStateEntered", "Handle_n_a_Error"),
            ev(13, 8, "TaskStateAborted"),
            ev(14, 12, "ParallelStateFailed"),
        )
    )
    out = {e["step_name"]: e for e in SfnGetHistorySource(client=client).get_step_states("arn:x")}
    assert out["a"]["status"] == "TaskFailed"
    assert out["b"]["status"] == "TaskAborted"
    assert "error_type" not in out["b"]
    assert "error_message" not in out["b"]


def test_cancelled_parallel_branches_read_as_aborted_as_step_functions_writes_them():
    """The history of a real failed run on dev4 (Default-Image-Pipeline, 2026-12-11).

    image_proxy fails; Step Functions cancels its two siblings. Both
    TaskStateAborted events, and the ParallelStateFailed, point at the failing
    branch's FailStateEntered (id 20), not at the cancelled states. Following
    previousEventId put all three on Handle_n_proxy_Error, the siblings stayed
    "entered", and the terminal sweep showed them Failed with image_proxy's
    error. Each cancelled sibling is aborted with no error, and the wave fails.
    """
    ts = datetime(2026, 12, 11, 2, 18, 2, tzinfo=UTC)

    def ev(i, prev, type_, name=None, **detail):
        e = {"id": i, "previousEventId": prev, "type": type_, "timestamp": ts}
        if name or detail:
            e["stateEventDetails"] = {**({"name": name} if name else {}), **detail}
        return e

    client = _FakeSfnClient(
        _events(
            ev(7, 6, "ParallelStateEntered", "Wave_1"),
            ev(8, 7, "ParallelStateStarted"),
            ev(9, 8, "TaskStateEntered", "image_proxy"),
            ev(10, 9, "TaskScheduled"),
            ev(11, 8, "TaskStateEntered", "write_technical_metadata"),
            ev(12, 11, "TaskScheduled"),
            ev(13, 8, "TaskStateEntered", "write_descriptive_metadata"),
            ev(14, 13, "TaskScheduled"),
            ev(15, 14, "TaskStarted"),
            ev(16, 12, "TaskStarted"),
            ev(17, 10, "TaskStarted"),
            ev(18, 17, "TaskFailed", error="NodePermanentError", cause="No decoder"),
            ev(19, 18, "TaskStateExited", "image_proxy"),
            ev(20, 19, "FailStateEntered", "Handle_n_proxy_Error"),
            ev(21, 20, "TaskStateAborted"),
            ev(22, 20, "TaskStateAborted"),
            ev(23, 20, "ParallelStateFailed"),
        )
    )
    out = {e["step_name"]: e for e in SfnGetHistorySource(client=client).get_step_states("arn:x")}
    assert out["image_proxy"]["status"] == "TaskFailed"
    assert out["image_proxy"]["error_type"] == "NodePermanentError"
    for sibling in ("write_technical_metadata", "write_descriptive_metadata"):
        assert out[sibling]["status"] == "TaskAborted"
        assert "error_type" not in out[sibling]
        assert "error_message" not in out[sibling]
    assert out["Wave_1"]["status"] == "TaskFailed"
    assert out["Handle_n_proxy_Error"]["status"] == "TaskFailed"
    assert "_kind" not in out["Wave_1"]


def test_a_cancellation_with_no_open_state_is_dropped():
    """A nameless cancellation that matches no open state is not guessed onto one."""
    ts = datetime(2026, 12, 11, 2, 18, 2, tzinfo=UTC)
    client = _FakeSfnClient(
        _events(
            {
                "id": 2,
                "previousEventId": 1,
                "type": "TaskStateEntered",
                "timestamp": ts,
                "stateEnteredEventDetails": {"name": "a"},
            },
            {
                "id": 3,
                "previousEventId": 2,
                "type": "TaskStateExited",
                "timestamp": ts,
                "stateExitedEventDetails": {"name": "a"},
            },
            {"id": 4, "previousEventId": 3, "type": "TaskStateAborted", "timestamp": ts},
        )
    )
    out = {e["step_name"]: e for e in SfnGetHistorySource(client=client).get_step_states("arn:x")}
    assert out["a"]["status"] == "TaskStateExited"


def test_a_resume_yields_one_entry_per_state_and_epoch():
    """A Resume (RedriveExecution) appends to the same history behind an
    ``ExecutionRedriven`` event. Step rows are keyed by that epoch, so a state
    that failed in epoch 0 and succeeded in epoch 1 is two entries, each citing
    evidence from its own epoch — folding them into one epoch-0 entry made the
    fill cite an epoch-1 event under epoch 0, which coverage can never match."""
    ts = datetime(2026, 11, 7, 12, 0, 0, tzinfo=UTC)

    def ev(i, prev, type_, name=None, **detail):
        e = {"id": i, "previousEventId": prev, "type": type_, "timestamp": ts}
        if name or detail:
            e["stateEventDetails"] = {**({"name": name} if name else {}), **detail}
        return e

    client = _FakeSfnClient(
        _events(
            ev(2, 0, "TaskStateEntered", "a"),
            ev(3, 2, "TaskStateExited", "a"),
            ev(4, 3, "TaskStateEntered", "b"),
            ev(5, 4, "TaskScheduled"),
            ev(6, 5, "TaskFailed", error="Boom", cause="b broke"),
            ev(7, 6, "ExecutionFailed"),
            {
                "id": 8,
                "previousEventId": 7,
                "type": "ExecutionRedriven",
                "timestamp": ts,
                "executionRedrivenEventDetails": {"redriveCount": 1},
            },
            ev(9, 8, "TaskStateEntered", "b"),
            ev(10, 9, "TaskScheduled"),
            ev(11, 10, "TaskSucceeded"),
            ev(12, 11, "TaskStateExited", "b"),
            ev(13, 12, "TaskStateEntered", "c"),
            ev(14, 13, "TaskStateExited", "c"),
        )
    )
    out = {
        (e["step_name"], e["epoch"]): e
        for e in SfnGetHistorySource(client=client).get_step_states("arn:x")
    }
    assert set(out) == {("a", 0), ("b", 0), ("b", 1), ("c", 1)}
    assert out[("b", 0)]["status"] == "TaskFailed"
    assert out[("b", 0)]["error_type"] == "Boom"
    # Evidence stays inside the epoch: the first attempt cites its own Entered
    # (its TaskFailed is nameless), the redriven attempt its own Exited.
    assert out[("b", 0)]["source_event_id"] == "4"
    assert out[("b", 1)]["status"] == "TaskSucceeded"
    assert out[("b", 1)]["source_event_id"] == "12"
    assert "error_type" not in out[("b", 1)]
    assert out[("c", 1)]["source_event_id"] == "14"


def test_a_redriven_event_without_a_count_still_advances_the_epoch():
    ts = datetime(2026, 11, 7, 12, 0, 0, tzinfo=UTC)
    client = _FakeSfnClient(
        _events(
            {
                "id": 2,
                "type": "TaskStateEntered",
                "timestamp": ts,
                "stateEnteredEventDetails": {"name": "a"},
            },
            {"id": 3, "previousEventId": 2, "type": "ExecutionRedriven", "timestamp": ts},
            {
                "id": 4,
                "previousEventId": 3,
                "type": "TaskStateEntered",
                "timestamp": ts,
                "stateEnteredEventDetails": {"name": "a"},
            },
        )
    )
    epochs = sorted(e["epoch"] for e in SfnGetHistorySource(client=client).get_step_states("arn:x"))
    assert epochs == [0, 1]


def test_a_retry_that_recovers_reads_as_succeeded():
    """TaskFailed → TaskScheduled → TaskStarted → TaskSucceeded → TaskStateExited is a
    Retry that recovered; the state succeeded and its error is gone. Before, the
    higher-ranked TaskFailed stuck and the terminal fill corrected a succeeded
    retried step to Failed."""
    ts = datetime(2026, 11, 8, 12, 0, 0, tzinfo=UTC)

    def ev(i, prev, type_, name=None, **detail):
        e = {"id": i, "previousEventId": prev, "type": type_, "timestamp": ts}
        if name or detail:
            e["stateEventDetails"] = {**({"name": name} if name else {}), **detail}
        return e

    client = _FakeSfnClient(
        _events(
            ev(2, 0, "TaskStateEntered", "flaky"),
            ev(3, 2, "TaskScheduled"),
            ev(4, 3, "TaskStarted"),
            ev(5, 4, "TaskFailed", error="NodeTransientError", cause="try again"),
            ev(6, 5, "TaskScheduled"),
            ev(7, 6, "TaskStarted"),
            ev(8, 7, "TaskSucceeded"),
            ev(9, 8, "TaskStateExited", "flaky"),
        )
    )
    [entry] = SfnGetHistorySource(client=client).get_step_states("arn:x")
    assert entry["status"] == "TaskSucceeded"
    assert "error_type" not in entry and "error_message" not in entry
    # Evidence is the named exit the live ingest also projected.
    assert entry["source_event_id"] == "9"


def test_a_caught_failure_without_recovery_stays_failed():
    """TaskFailed → TaskStateExited (a Catch leaving the state) is still a failure."""
    ts = datetime(2026, 11, 8, 12, 0, 0, tzinfo=UTC)

    def ev(i, prev, type_, name=None, **detail):
        e = {"id": i, "previousEventId": prev, "type": type_, "timestamp": ts}
        if name or detail:
            e["stateEventDetails"] = {**({"name": name} if name else {}), **detail}
        return e

    client = _FakeSfnClient(
        _events(
            ev(2, 0, "TaskStateEntered", "boom"),
            ev(3, 2, "TaskScheduled"),
            ev(4, 3, "TaskStarted"),
            ev(5, 4, "TaskFailed", error="NodeContractError", cause="no source"),
            ev(6, 5, "TaskStateExited", "boom"),
        )
    )
    [entry] = SfnGetHistorySource(client=client).get_step_states("arn:x")
    assert entry["status"] == "TaskFailed"
    assert entry["error_type"] == "NodeContractError"
    assert entry["source_event_id"] == "6"


# ---------------------------------------------------------------------------
# Bounded / incremental reads (the 2026-11 redrive loop: 2,447 redrives, each
# terminal event re-reading a 5,115-event history in 100-event pages)
# ---------------------------------------------------------------------------


class _RecordingPaginator:
    """Serves the given events in pages, honouring ``reverseOrder``, and counts
    how many pages the caller actually pulled."""

    def __init__(self, events, page_size):
        self._events = events
        self._page_size = page_size
        self.kwargs = None
        self.pages_served = 0

    def paginate(self, **kwargs):
        self.kwargs = kwargs
        events = list(reversed(self._events)) if kwargs.get("reverseOrder") else self._events
        for start in range(0, len(events), self._page_size):
            self.pages_served += 1
            yield {"events": events[start : start + self._page_size]}


class _RecordingClient:
    def __init__(self, events, page_size=1000):
        self.paginator = _RecordingPaginator(events, page_size)

    def get_paginator(self, _name):
        return self.paginator


def _redriven_history(redrives: int):
    """A run whose step ``p`` failed, then ``redrives`` no-op redrives, then one
    redrive that re-ran ``p`` and succeeded."""
    ts = datetime(2026, 11, 22, 22, 0, 0, tzinfo=UTC)
    events = [
        {"id": 1, "type": "ExecutionStarted", "timestamp": ts},
        {
            "id": 2,
            "previousEventId": 1,
            "type": "TaskStateEntered",
            "timestamp": ts,
            "stateEnteredEventDetails": {"name": "p"},
        },
        {
            "id": 3,
            "previousEventId": 2,
            "type": "TaskFailed",
            "timestamp": ts,
            "taskFailedEventDetails": {"error": "NodeTransientError"},
        },
        {"id": 4, "previousEventId": 3, "type": "ExecutionFailed", "timestamp": ts},
    ]
    next_id = 5
    for count in range(1, redrives + 2):
        events.append(
            {
                "id": next_id,
                "previousEventId": next_id - 1,
                "type": "ExecutionRedriven",
                "timestamp": ts,
                "executionRedrivenEventDetails": {"redriveCount": count},
            }
        )
        next_id += 1
        if count <= redrives:
            events.append(
                {
                    "id": next_id,
                    "previousEventId": next_id - 1,
                    "type": "ExecutionFailed",
                    "timestamp": ts,
                }
            )
            next_id += 1
    opener = next_id - 1
    events += [
        {
            "id": next_id,
            "previousEventId": opener,
            "type": "TaskStateEntered",
            "timestamp": ts,
            "stateEnteredEventDetails": {"name": "p"},
        },
        {
            "id": next_id + 1,
            "previousEventId": next_id,
            "type": "TaskStateExited",
            "timestamp": ts,
            "stateExitedEventDetails": {"name": "p"},
        },
    ]
    return events


def test_full_read_uses_the_maximum_page_size():
    client = _RecordingClient(_redriven_history(2))
    SfnGetHistorySource(client=client).get_step_states("arn:x")
    kwargs = client.paginator.kwargs
    assert kwargs["PaginationConfig"] == {"PageSize": 1000}
    assert "reverseOrder" not in kwargs


def test_a_latest_epoch_read_stops_at_the_current_epochs_opener():
    from infra.sfn_history import LATEST_EPOCH

    # 3,000 no-op redrives → ~6,000 events; small pages make the stop visible.
    client = _RecordingClient(_redriven_history(3000), page_size=100)
    src = SfnGetHistorySource(client=client)
    out = src.get_step_states("arn:x", since_epoch=LATEST_EPOCH)

    assert client.paginator.kwargs["reverseOrder"] is True
    # One page holds the whole current epoch; the paginator was not drained.
    assert client.paginator.pages_served == 1
    assert src.last_page_count == 1
    assert [(e["step_name"], e["epoch"], e["status"]) for e in out] == [
        ("p", 3001, "TaskStateExited")
    ]


def test_since_epoch_reads_back_to_that_epoch_and_keeps_later_ones():
    events = _redriven_history(0)  # epoch 0 fails p, epoch 1 re-runs it
    client = _RecordingClient(events)
    out = SfnGetHistorySource(client=client).get_step_states("arn:x", since_epoch=0)
    by_key = {(e["step_name"], e["epoch"]): e for e in out}
    assert set(by_key) == {("p", 0), ("p", 1)}
    assert by_key[("p", 0)]["status"] == "TaskFailed"
    assert by_key[("p", 1)]["status"] == "TaskStateExited"


def test_since_epoch_skips_earlier_epochs():
    client = _RecordingClient(_redriven_history(5))
    out = SfnGetHistorySource(client=client).get_step_states("arn:x", since_epoch=6)
    assert {(e["step_name"], e["epoch"]) for e in out} == {("p", 6)}


def test_the_page_cap_bounds_one_read():
    from infra.sfn_history import MAX_HISTORY_PAGES

    class _Endless:
        def __init__(self):
            self.pages_served = 0

        def paginate(self, **_kwargs):
            while True:
                self.pages_served += 1
                yield {"events": [{"type": "TaskScheduled"}]}

    endless = _Endless()

    class _Client:
        def get_paginator(self, _name):
            return endless

    src = SfnGetHistorySource(client=_Client())
    assert src.get_step_states("arn:x") == []
    assert endless.pages_served == MAX_HISTORY_PAGES
    assert src.last_page_count == MAX_HISTORY_PAGES


def test_an_incremental_read_without_an_epoch_opener_returns_nothing():
    """A truncated newest-first slice has no epoch: never guess epoch 0."""
    ts = datetime(2026, 11, 22, 22, 0, 0, tzinfo=UTC)
    client = _RecordingClient(
        [
            {
                "id": 9,
                "type": "TaskStateEntered",
                "timestamp": ts,
                "stateEnteredEventDetails": {"name": "p"},
            }
        ]
    )
    assert SfnGetHistorySource(client=client).get_step_states("arn:x", since_epoch=3) == []
