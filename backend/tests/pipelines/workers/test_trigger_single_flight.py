"""Single flight: one execution per pipeline-state group at a time (T-A11)."""

from __future__ import annotations

import json
import random
from unittest.mock import MagicMock, patch

import boto3
import pytest
from domain.single_flight import (
    Decision,
    WaiterAction,
    deadline_after,
    decide,
    hold_delay_seconds,
    is_expired,
    waiter_after_claim,
    waiter_decision,
)
from moto import mock_aws

REGION = "us-east-1"
TABLE = "mlake-test-trigger-state"
TENANT, PIPELINE = "tenant-a", "pipe-sf"
SM_ARN = f"arn:aws:states:{REGION}:123456789012:stateMachine:mlake-test-pipeline-{PIPELINE}"
GRACE = 60


# -- the decision table, row by row -----------------------------------------


@pytest.mark.parametrize(
    ("row", "status", "age", "expected"),
    [
        ("", None, 0, Decision.FREE),  # no row
        ("exec-a", "RUNNING", 10_000, Decision.HELD),
        ("exec-a", "PENDING_REDRIVE", 1, Decision.HELD),
        ("exec-a", "SUCCEEDED", 1, Decision.FREE),
        ("exec-a", "FAILED", 1, Decision.FREE),
        ("exec-a", "TIMED_OUT", 1, Decision.FREE),
        ("exec-a", "ABORTED", 1, Decision.FREE),
        ("exec-a", None, GRACE - 1, Decision.HELD),  # start race
        ("exec-a", None, GRACE, Decision.FREE),  # failed start
        ("exec-a", "SOMETHING_NEW", 1, Decision.HELD),  # unknown status never frees
    ],
)
def test_decision_table(row, status, age, expected):
    assert (
        decide(
            row_execution=row,
            own_execution="exec-b",
            status=status,
            age_seconds=age,
            grace_seconds=GRACE,
        )
        is expected
    )


def test_own_row_is_free():
    """A redelivery of the start that wrote the row must not wait out its own grace."""
    assert (
        decide(
            row_execution="exec-b",
            own_execution="exec-b",
            status=None,
            age_seconds=0,
            grace_seconds=GRACE,
        )
        is Decision.FREE
    )


def test_hold_delay_is_flat_ten_to_fifteen_seconds():
    rng = random.Random(7)
    delays = {hold_delay_seconds(15, rng) for _ in range(200)}
    assert min(delays) >= 10 and max(delays) <= 15


def test_expiry():
    assert not is_expired(now=99, deadline=100)
    assert is_expired(now=100, deadline=100)


# -- the worker gate against the table --------------------------------------


def _table():
    ddb = boto3.resource("dynamodb", region_name=REGION)
    ddb.create_table(
        TableName=TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    return ddb


def _sfn(statuses: dict[str, str]) -> MagicMock:
    """A Step Functions stub answering DescribeExecution from ``statuses``."""
    from botocore.exceptions import ClientError

    client = MagicMock()

    def describe(executionArn: str):  # noqa: N803 — boto3 keyword
        name = executionArn.rsplit(":", 1)[-1]
        if name not in statuses:
            raise ClientError(
                {"Error": {"Code": "ExecutionDoesNotExist", "Message": "no"}}, "DescribeExecution"
            )
        return {"status": statuses[name]}

    client.describe_execution.side_effect = describe
    return client


def _gate(h, sfn, name: str, now: float, *, detail_type: str = "", was_held: bool = False):
    with patch.object(h, "_epoch_now", return_value=now):
        h._single_flight_gate(
            sfn,
            state_machine_arn=SM_ARN,
            tenant_id=TENANT,
            pipeline_id=PIPELINE,
            state_group="01a1d51f5cab_9b7c045a44bd",
            execution_name=name,
            detail_type=detail_type,
            was_held=was_held,
        )


@pytest.fixture
def worker():
    import pipelines.workers.trigger.handler as h

    with mock_aws():
        ddb = _table()
        from infra.trigger_state_repository import TriggerStateRepository

        repo = TriggerStateRepository(TABLE, dynamodb_resource=ddb)
        state = {"single_flight": True, "hold_budget_seconds": 2100}
        with (
            patch.object(h, "_trigger_state_repo", repo),
            patch.object(h, "PIPELINE_STATE_RAW", json.dumps(state)),
            patch.object(h, "_pipeline_state_cache", None),
        ):
            yield h, repo


def test_free_group_is_claimed(worker):
    h, repo = worker
    _gate(h, _sfn({}), "exec-a", now=1_000)
    row = repo.get_single_flight(TENANT, PIPELINE, "01a1d51f5cab_9b7c045a44bd")
    assert (row.execution_name, row.started_at) == ("exec-a", 1_000)


def test_running_holder_holds_the_next_start(worker):
    h, _repo = worker
    _gate(h, _sfn({}), "exec-a", now=1_000)
    with pytest.raises(h.SingleFlightHeld) as held:
        _gate(h, _sfn({"exec-a": "RUNNING"}), "exec-b", now=1_100)
    assert held.value.holder == "exec-a"
    assert held.value.hold_budget_seconds == 2100


def test_finished_holder_frees_the_group(worker):
    h, repo = worker
    _gate(h, _sfn({}), "exec-a", now=1_000)
    _gate(h, _sfn({"exec-a": "SUCCEEDED"}), "exec-b", now=1_100)
    assert repo.get_single_flight(TENANT, PIPELINE, "01a1d51f5cab_9b7c045a44bd").execution_name == (
        "exec-b"
    )


def test_start_race_holds_the_loser_until_the_grace_passes(worker):
    """Worker A wins the SF# put; B re-evaluates before A's StartExecution and is held."""
    h, repo = worker
    _gate(h, _sfn({}), "exec-a", now=1_000)  # A claimed, has not started yet
    with pytest.raises(h.SingleFlightHeld):
        _gate(h, _sfn({}), "exec-b", now=1_000 + GRACE - 1)
    # A's start failed for good: past the grace the group is free again.
    _gate(h, _sfn({}), "exec-b", now=1_000 + GRACE)
    assert repo.get_single_flight(TENANT, PIPELINE, "01a1d51f5cab_9b7c045a44bd").execution_name == (
        "exec-b"
    )


def test_a_redelivered_start_passes_its_own_claim(worker):
    h, _repo = worker
    _gate(h, _sfn({}), "exec-a", now=1_000)
    _gate(h, _sfn({}), "exec-a", now=1_001)  # does not raise


def test_a_start_held_for_more_than_sixteen_repolls_runs_when_the_holder_ends(worker):
    """Held, the holder finishes, the held start runs, however many re-polls it took.

    The worker side of the test deployment hour-complete loss: the gate itself never gives up
    a start before its deadline. What dropped the 17th re-poll was Lambda's
    recursive-loop detection, which the provisioner now switches to Allow on the
    trigger Lambda (``test_trigger_recursive_loop.py``).
    """
    h, repo = worker
    _gate(h, _sfn({}), "exec-a", now=1_000)
    for poll in range(20):  # 20 re-polls at ~5 s: past Lambda's 16-hop limit
        with pytest.raises(h.SingleFlightHeld):
            _gate(h, _sfn({"exec-a": "RUNNING"}), "exec-b", now=1_005 + 5 * poll)
    _gate(h, _sfn({"exec-a": "SUCCEEDED"}), "exec-b", now=1_110)
    assert repo.get_single_flight(TENANT, PIPELINE, "01a1d51f5cab_9b7c045a44bd").execution_name == (
        "exec-b"
    )


# -- the held re-queue: its own deadline, not the attempt budget -------------


def _held_record(deadline: float | None, attempt: int = 1) -> dict:
    attrs = {"TriggerRetryAttempt": {"stringValue": str(attempt)}}
    if deadline is not None:
        attrs["TriggerSingleFlightDeadline"] = {"stringValue": str(int(deadline))}
    return {
        "body": json.dumps({"detail": {"tenant_id": TENANT, "pipeline_id": PIPELINE}}),
        "messageId": "m-1",
        "eventSourceARN": f"arn:aws:sqs:{REGION}:123456789012:mlake-test-pipe-{PIPELINE}",
        "messageAttributes": attrs,
    }


def test_a_hold_longer_than_twelve_and_a_half_minutes_keeps_waiting():
    """50 attempts x 15 s is 12.5 minutes, shorter than a 30-minute run: holds must
    not spend the shared attempt counter, only their own deadline."""
    import pipelines.workers.trigger.handler as h

    held = h.SingleFlightHeld(PIPELINE, "g", "exec-a", hold_budget_seconds=2100)
    sqs = MagicMock()
    first_hold = 10_000.0
    deadline = first_hold + 2100
    # 20 minutes in, attempt counter already at the throttle ceiling.
    with (
        patch.object(h, "_epoch_now", return_value=first_hold + 20 * 60),
        patch.object(h, "_get_sqs_client", return_value=sqs),
        patch.object(h, "_publish_trigger_rejected") as rejected,
    ):
        assert h._requeue_single_flight_hold(
            _held_record(deadline, attempt=h.TRIGGER_MAX_RETRY_ATTEMPTS), held
        )
    rejected.assert_not_called()
    sent = sqs.send_message.call_args.kwargs
    # The flat hold re-poll: 4-6 s at the default TRIGGER_SINGLE_FLIGHT_DELAY_SECONDS of 6.
    assert 4 <= sent["DelaySeconds"] <= 6
    attrs = sent["MessageAttributes"]
    assert attrs["TriggerSingleFlightDeadline"]["StringValue"] == str(int(deadline))
    assert attrs["TriggerRetryAttempt"]["StringValue"] == str(h.TRIGGER_MAX_RETRY_ATTEMPTS)


def test_first_hold_stamps_the_deadline():
    import pipelines.workers.trigger.handler as h

    held = h.SingleFlightHeld(PIPELINE, "g", "exec-a", hold_budget_seconds=2100)
    sqs = MagicMock()
    with (
        patch.object(h, "_epoch_now", return_value=5_000.0),
        patch.object(h, "_get_sqs_client", return_value=sqs),
    ):
        assert h._requeue_single_flight_hold(_held_record(None), held)
    attrs = sqs.send_message.call_args.kwargs["MessageAttributes"]
    assert attrs["TriggerSingleFlightDeadline"]["StringValue"] == str(5_000 + 2100)


def test_a_hold_past_its_deadline_is_rejected_not_dropped():
    import pipelines.workers.trigger.handler as h

    held = h.SingleFlightHeld(PIPELINE, "g", "exec-a", hold_budget_seconds=2100)
    sqs = MagicMock()
    with (
        patch.object(h, "_epoch_now", return_value=20_000.0),
        patch.object(h, "_get_sqs_client", return_value=sqs),
        patch.object(h, "_publish_trigger_rejected") as rejected,
    ):
        assert h._requeue_single_flight_hold(_held_record(19_999), held)
    sqs.send_message.assert_not_called()
    assert rejected.call_args.args[1] == "single_flight_expired"


class _Ctx:
    function_name = "trigger"
    memory_limit_in_mb = 256
    invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:trigger"
    aws_request_id = "req-1"

    def get_remaining_time_in_millis(self) -> int:
        return 60_000


def test_the_batch_handler_routes_a_hold_to_its_own_requeue():
    import pipelines.workers.trigger.handler as h

    held = h.SingleFlightHeld(PIPELINE, "g", "exec-a", hold_budget_seconds=2100)
    with (
        patch.object(h, "_forward_ordered", return_value=False),
        patch.object(h, "_process_record", side_effect=held),
        patch.object(h, "_requeue_single_flight_hold", return_value=True) as requeue,
        patch.object(h, "_requeue_with_backoff") as backoff,
    ):
        out = h.handler({"Records": [_held_record(None)]}, _Ctx())
    assert out == {"batchItemFailures": []}
    requeue.assert_called_once()
    backoff.assert_not_called()


# -- streaming pipelines: one waiter per group (settings.state.coalesce) ------

WINDOW = "AssetMetadataUpdated"
GROUP = "01a1d51f5cab_9b7c045a44bd"


@pytest.mark.parametrize(
    ("free", "coalescible", "was_held", "waiter", "sticky", "expected"),
    [
        # Free group.
        (True, True, False, "", False, WaiterAction.CLAIM),
        (True, True, True, "me", False, WaiterAction.CLAIM),
        (True, True, True, "newer", False, WaiterAction.SUPERSEDED),
        (True, True, False, "older", False, WaiterAction.CLAIM),  # a fresh start claims
        (True, False, True, "newer", True, WaiterAction.SUPERSEDED),
        # Held group.
        (False, True, False, "", False, WaiterAction.WAIT),
        (False, True, False, "older", False, WaiterAction.WAIT),  # newer replaces older
        (False, True, True, "me", False, WaiterAction.WAIT),
        (False, True, True, "newer", False, WaiterAction.SUPERSEDED),
        (False, True, False, "sticky", True, WaiterAction.SUPERSEDED),  # sticky stays
        (False, False, False, "sticky", True, WaiterAction.WAIT),  # sticky replaces anything
        (False, False, False, "older", False, WaiterAction.WAIT),
    ],
)
def test_waiter_decision_table(free, coalescible, was_held, waiter, sticky, expected):
    assert (
        waiter_decision(
            free=free,
            own_execution="me",
            coalescible=coalescible,
            was_held=was_held,
            waiter_execution=waiter,
            waiter_sticky=sticky,
        )
        is expected
    )


def test_claim_hands_a_coalescible_waiter_slot_to_the_claimer():
    assert waiter_after_claim(own_execution="me", waiter_execution="", waiter_sticky=False) == (
        "",
        False,
    )
    assert waiter_after_claim(own_execution="me", waiter_execution="me", waiter_sticky=True) == (
        "",
        False,
    )
    assert waiter_after_claim(own_execution="me", waiter_execution="old", waiter_sticky=False) == (
        "me",
        False,
    )
    assert waiter_after_claim(own_execution="me", waiter_execution="hour", waiter_sticky=True) == (
        "hour",
        True,
    )


def test_a_new_holder_restarts_the_deadline():
    assert deadline_after(previous_holder="a", holder="b", deadline=100, now=90, budget=50) == 140
    assert (
        deadline_after(previous_holder="a", holder="(contended)", deadline=100, now=90, budget=50)
        == 140
    )
    assert deadline_after(previous_holder="a", holder="a", deadline=100, now=90, budget=50) == 100
    assert deadline_after(previous_holder="", holder="a", deadline=100, now=90, budget=50) == 100


@pytest.fixture
def streaming_worker():
    import pipelines.workers.trigger.handler as h

    with mock_aws():
        ddb = _table()
        from infra.trigger_state_repository import TriggerStateRepository

        repo = TriggerStateRepository(TABLE, dynamodb_resource=ddb)
        state = {
            "single_flight": True,
            "hold_budget_seconds": 2100,
            "coalesce_event_types": [WINDOW],
        }
        with (
            patch.object(h, "_trigger_state_repo", repo),
            patch.object(h, "PIPELINE_STATE_RAW", json.dumps(state)),
            patch.object(h, "_pipeline_state_cache", None),
        ):
            yield h, repo


def test_a_newer_window_start_replaces_the_older_waiter(streaming_worker):
    h, repo = streaming_worker
    running = _sfn({"exec-a": "RUNNING"})
    _gate(h, _sfn({}), "exec-a", now=1_000, detail_type=WINDOW)
    with pytest.raises(h.SingleFlightHeld):
        _gate(h, running, "exec-b", now=1_010, detail_type=WINDOW)
    with pytest.raises(h.SingleFlightHeld):
        _gate(h, running, "exec-c", now=1_020, detail_type=WINDOW)
    assert repo.get_single_flight(TENANT, PIPELINE, GROUP).waiter_execution == "exec-c"
    # b's re-poll: c replaced it.
    with pytest.raises(h.SingleFlightCoalesced):
        _gate(h, running, "exec-b", now=1_025, detail_type=WINDOW, was_held=True)
    # a ends: c claims and the slot is clear.
    _gate(h, _sfn({"exec-a": "SUCCEEDED"}), "exec-c", now=1_030, detail_type=WINDOW, was_held=True)
    row = repo.get_single_flight(TENANT, PIPELINE, GROUP)
    assert (row.execution_name, row.waiter_execution) == ("exec-c", "")


def test_a_sticky_waiter_is_never_displaced_by_a_window_start(streaming_worker):
    h, repo = streaming_worker
    running = _sfn({"exec-a": "RUNNING"})
    _gate(h, _sfn({}), "exec-a", now=1_000, detail_type=WINDOW)
    with pytest.raises(h.SingleFlightHeld):
        _gate(h, running, "exec-hour", now=1_010, detail_type="AssetIngestCompleted")
    with pytest.raises(h.SingleFlightCoalesced):
        _gate(h, running, "exec-w", now=1_020, detail_type=WINDOW)
    row = repo.get_single_flight(TENANT, PIPELINE, GROUP)
    assert (row.waiter_execution, row.waiter_sticky) == ("exec-hour", True)


def test_a_pipeline_without_coalesce_keeps_every_held_start(worker):
    h, repo = worker
    running = _sfn({"exec-a": "RUNNING"})
    _gate(h, _sfn({}), "exec-a", now=1_000, detail_type=WINDOW)
    for name in ("exec-b", "exec-c"):
        with pytest.raises(h.SingleFlightHeld):
            _gate(h, running, name, now=1_010, detail_type=WINDOW)
    with pytest.raises(h.SingleFlightHeld):
        _gate(h, running, "exec-b", now=1_020, detail_type=WINDOW, was_held=True)
    assert repo.get_single_flight(TENANT, PIPELINE, GROUP).waiter_execution == ""


def _held_record_with_holder(deadline: float, holder: str) -> dict:
    record = _held_record(deadline)
    record["messageAttributes"]["TriggerSingleFlightHolder"] = {"stringValue": holder}
    return record


def test_a_changed_holder_restarts_the_hold_deadline():
    import pipelines.workers.trigger.handler as h

    held = h.SingleFlightHeld(PIPELINE, "g", "exec-b", hold_budget_seconds=2100)
    sqs = MagicMock()
    with (
        patch.object(h, "_epoch_now", return_value=20_000.0),
        patch.object(h, "_get_sqs_client", return_value=sqs),
        patch.object(h, "_publish_trigger_rejected") as rejected,
    ):
        # Past the old deadline, but the group changed holder since the last poll.
        assert h._requeue_single_flight_hold(_held_record_with_holder(19_999, "exec-a"), held)
    rejected.assert_not_called()
    attrs = sqs.send_message.call_args.kwargs["MessageAttributes"]
    assert attrs["TriggerSingleFlightDeadline"]["StringValue"] == str(20_000 + 2100)
    assert attrs["TriggerSingleFlightHolder"]["StringValue"] == "exec-b"


def test_a_streaming_hold_past_its_deadline_publishes_no_rejection():
    import pipelines.workers.trigger.handler as h

    held = h.SingleFlightHeld(
        PIPELINE, "g", "exec-a", hold_budget_seconds=2100, execution_name="exec-b", streaming=True
    )
    with (
        patch.object(h, "_epoch_now", return_value=20_000.0),
        patch.object(h, "_get_sqs_client", return_value=MagicMock()),
        patch.object(h, "_publish_trigger_rejected") as rejected,
        patch.object(h, "_clear_own_waiter") as cleared,
    ):
        assert h._requeue_single_flight_hold(_held_record_with_holder(19_999, "exec-a"), held)
    rejected.assert_not_called()
    cleared.assert_called_once_with(held)


def test_the_batch_handler_acks_a_coalesced_start_without_a_rejection():
    import pipelines.workers.trigger.handler as h

    coalesced = h.SingleFlightCoalesced(PIPELINE, "g", "exec-b", "exec-c")
    with (
        patch.object(h, "_forward_ordered", return_value=False),
        patch.object(h, "_process_record", side_effect=coalesced),
        patch.object(h, "_publish_trigger_rejected") as rejected,
        patch.object(h, "_requeue_single_flight_hold") as requeue,
    ):
        out = h.handler({"Records": [_held_record(None)]}, _Ctx())
    assert out == {"batchItemFailures": []}
    rejected.assert_not_called()
    requeue.assert_not_called()
