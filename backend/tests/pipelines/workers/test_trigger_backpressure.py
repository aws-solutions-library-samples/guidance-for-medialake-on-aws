"""Back-pressure behaviour of the trigger worker.

A connector sync enqueues one ``ObjectIngested`` per object, so a bucket sync is a
burst: 179 events in 18 seconds against a per-pipeline ceiling of 40. Hitting that
ceiling is the system working correctly. Losing the events is not.

That is what these tests pin, because it really happened. The trigger raised on the
ceiling, the batch handler caught every exception and returned ``None``, and Lambda
read ``None`` as total success — so SQS deleted the message. 132 of 179 assets were
dropped with no DLQ entry, no retry, and no failure metric on the queue; the only
trace was 132 ERROR log lines. Every test here would have failed against that code.

The properties, in the order they matter:

1. a throttled start is re-queued, never acked into oblivion;
2. an unexpected error is reported so SQS redelivers and eventually dead-letters it;
3. a message that cannot be re-queued is NOT acked either;
4. backoff grows and is jittered, so a burst spreads out instead of retrying in
   lockstep against the same ceiling;
5. a non-retryable message is still acked, so the DLQ does not fill with garbage no
   redrive can fix.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from pipelines.workers.trigger.handler import (
    RETRY_ATTEMPT_ATTRIBUTE,
    ExecutionThrottled,
    _queue_url_from_arn,
    _requeue_with_backoff,
    _retry_attempt_of,
    _retry_delay_seconds,
    handler,
)
from shared_utilities.trigger_envelope import OriginKind, build_envelope

QUEUE_ARN = "arn:aws:sqs:us-east-1:123456789012:ml2-dev-pipe-abc123-trigger"
QUEUE_URL = "https://sqs.us-east-1.amazonaws.com/123456789012/ml2-dev-pipe-abc123-trigger"

ENVELOPE = build_envelope(origin=OriginKind.MANUAL, subject_asset_ids=["a-1"])
EVENT_BODY = json.dumps(
    {
        "source": "media-lake.connectors",
        "detail-type": "ObjectIngested",
        "detail": {"tenant_id": "default", "pipeline_id": "pipe-abc", "envelope": ENVELOPE},
    }
)


def _record(message_id: str = "msg-1", attempt: int | None = None) -> dict:
    """One SQS record as Lambda delivers it."""
    record: dict = {
        "messageId": message_id,
        "body": EVENT_BODY,
        "eventSourceARN": QUEUE_ARN,
        "attributes": {"ApproximateReceiveCount": "1"},
    }
    if attempt is not None:
        record["messageAttributes"] = {
            RETRY_ATTEMPT_ATTRIBUTE: {"stringValue": str(attempt), "dataType": "Number"}
        }
    return record


def _ctx() -> MagicMock:
    ctx = MagicMock()
    ctx.function_name = "ml2-dev-pipe-abc123-trigger"
    ctx.aws_request_id = "req-1"
    return ctx


class TestAThrottledStartIsNeverLost:
    """The reported bug: back-pressure must not destroy the start."""

    @patch("pipelines.workers.trigger.handler._get_sqs_client")
    @patch("pipelines.workers.trigger.handler._process_record")
    def test_a_throttled_record_is_requeued_and_not_reported_as_failed(
        self, process, get_sqs
    ) -> None:
        process.side_effect = ExecutionThrottled("pipe-abc", 40)
        sqs = MagicMock()
        get_sqs.return_value = sqs

        result = handler({"Records": [_record()]}, _ctx())

        # Re-queued, so the start is still pending — just later.
        sqs.send_message.assert_called_once()
        # NOT a batch item failure: the copy carries the work now, and reporting the
        # original as failed too would process this start twice.
        assert result == {"batchItemFailures": []}

    @patch("pipelines.workers.trigger.handler._get_sqs_client")
    @patch("pipelines.workers.trigger.handler._process_record")
    def test_the_requeued_copy_carries_the_body_verbatim(self, process, get_sqs) -> None:
        """``_process_record`` reads only ``body``, so the copy must be byte-identical.

        Rebuilding or re-wrapping the event here would silently change what the
        pipeline runs on retry versus first attempt.
        """
        process.side_effect = ExecutionThrottled("pipe-abc", 40)
        sqs = MagicMock()
        get_sqs.return_value = sqs

        handler({"Records": [_record()]}, _ctx())

        sent = sqs.send_message.call_args[1]
        assert sent["MessageBody"] == EVENT_BODY
        assert sent["QueueUrl"] == QUEUE_URL
        assert 1 <= sent["DelaySeconds"] <= 900

    @patch("pipelines.workers.trigger.handler._get_sqs_client")
    @patch("pipelines.workers.trigger.handler._process_record")
    def test_the_attempt_counter_advances_so_backoff_can_grow(self, process, get_sqs) -> None:
        process.side_effect = ExecutionThrottled("pipe-abc", 40)
        sqs = MagicMock()
        get_sqs.return_value = sqs

        handler({"Records": [_record(attempt=3)]}, _ctx())

        attrs = sqs.send_message.call_args[1]["MessageAttributes"]
        assert attrs[RETRY_ATTEMPT_ATTRIBUTE]["StringValue"] == "4"

    @patch("pipelines.workers.trigger.handler._get_sqs_client")
    @patch("pipelines.workers.trigger.handler._process_record")
    def test_a_failed_requeue_is_reported_rather_than_acked(self, process, get_sqs) -> None:
        """If we could not reschedule it, SQS must still redeliver it.

        Acking here would be the original bug wearing a different hat: the throttle
        was handled, the reschedule was not, and the start would vanish.
        """
        process.side_effect = ExecutionThrottled("pipe-abc", 40)
        sqs = MagicMock()
        sqs.send_message.side_effect = RuntimeError("sqs unavailable")
        get_sqs.return_value = sqs

        result = handler({"Records": [_record("msg-x")]}, _ctx())

        assert result == {"batchItemFailures": [{"itemIdentifier": "msg-x"}]}

    @patch("pipelines.workers.trigger.handler._get_sqs_client")
    @patch("pipelines.workers.trigger.handler._process_record")
    def test_an_unusable_queue_arn_is_reported_rather_than_acked(self, process, get_sqs) -> None:
        process.side_effect = ExecutionThrottled("pipe-abc", 40)
        get_sqs.return_value = MagicMock()

        record = _record("msg-y")
        record["eventSourceARN"] = "not-an-arn"
        result = handler({"Records": [record]}, _ctx())

        assert result == {"batchItemFailures": [{"itemIdentifier": "msg-y"}]}

    @patch("pipelines.workers.trigger.handler.TRIGGER_MAX_RETRY_ATTEMPTS", 5)
    @patch("pipelines.workers.trigger.handler._get_sqs_client")
    @patch("pipelines.workers.trigger.handler._process_record")
    def test_retrying_is_bounded_and_ends_in_the_dlq_not_a_loop(self, process, get_sqs) -> None:
        """Exhaustion dead-letters rather than re-queueing forever.

        A pipeline still saturated after this many attempts is a capacity problem a
        human has to see, and the DLQ keeps the message redrivable — which is still
        strictly better than the silent delete this replaced.
        """
        process.side_effect = ExecutionThrottled("pipe-abc", 40)
        sqs = MagicMock()
        get_sqs.return_value = sqs

        result = handler({"Records": [_record("msg-z", attempt=5)]}, _ctx())

        sqs.send_message.assert_not_called()
        assert result == {"batchItemFailures": [{"itemIdentifier": "msg-z"}]}


class TestGenuineFailuresAreRetriedToo:
    """The other half of the swallow: unexpected errors were also being deleted."""

    @patch("pipelines.workers.trigger.handler._process_record")
    def test_an_unexpected_error_is_reported_for_redelivery(self, process) -> None:
        process.side_effect = RuntimeError("transient S3 failure")

        result = handler({"Records": [_record("msg-err")]}, _ctx())

        assert result == {"batchItemFailures": [{"itemIdentifier": "msg-err"}]}

    @patch("pipelines.workers.trigger.handler._process_record")
    def test_a_started_record_is_acked(self, process) -> None:
        process.return_value = None

        result = handler({"Records": [_record()]}, _ctx())

        assert result == {"batchItemFailures": []}

    @patch("pipelines.workers.trigger.handler._process_record")
    def test_one_bad_record_does_not_hold_up_its_batch(self, process) -> None:
        """Satellite pipelines use BatchSize=10, so partial reporting has to be exact.

        Reporting the whole batch would re-run the records that already started.
        """
        process.side_effect = [None, RuntimeError("boom"), None]

        result = handler({"Records": [_record("ok-1"), _record("bad-2"), _record("ok-3")]}, _ctx())

        assert result == {"batchItemFailures": [{"itemIdentifier": "bad-2"}]}

    def test_an_empty_batch_returns_the_partial_batch_shape(self) -> None:
        """Must not be ``None``: with ReportBatchItemFailures on, Lambda requires the
        documented shape, and returning None is what deleted messages before."""
        assert handler({"Records": []}, _ctx()) == {"batchItemFailures": []}


class TestBackoffSpreadsTheHerd:
    """A burst contends for one ceiling, so identical retry timing is self-defeating."""

    def test_the_window_grows_with_the_attempt(self) -> None:
        # Compare minimums: each attempt's floor is the previous window, so growth is
        # provable without depending on the random draw.
        floors = [min(_retry_delay_seconds(a) for _ in range(40)) for a in (1, 2, 3, 4)]
        assert floors == sorted(floors)
        assert floors[-1] > floors[0]

    def test_the_delay_is_jittered_rather_than_fixed(self) -> None:
        """Without jitter every message in a burst retries at the same instant, hits
        the same full ceiling, and re-queues in lockstep indefinitely."""
        draws = {_retry_delay_seconds(6) for _ in range(60)}
        assert len(draws) > 1

    def test_the_delay_never_leaves_the_range_sqs_accepts(self) -> None:
        """``DelaySeconds`` outside 0..900 is an InvalidParameterValue, which would
        turn a retry into the failure it exists to prevent."""
        for attempt in range(1, 60):
            for _ in range(20):
                assert 1 <= _retry_delay_seconds(attempt) <= 900

    def test_the_floor_is_never_zero(self) -> None:
        """A zero delay is an immediate re-poll of a pipeline that is still full."""
        with patch("pipelines.workers.trigger.handler.TRIGGER_RETRY_BASE_SECONDS", 0):
            assert _retry_delay_seconds(1) >= 1


class TestTheAttemptCounterIsOurOwn:
    """Deliberately not SQS's ApproximateReceiveCount."""

    def test_a_message_with_no_counter_starts_at_one(self) -> None:
        assert _retry_attempt_of(_record()) == 1

    def test_a_malformed_counter_starts_at_one_rather_than_dropping(self) -> None:
        record = _record()
        record["messageAttributes"] = {RETRY_ATTEMPT_ATTRIBUTE: {"stringValue": "not-a-number"}}
        assert _retry_attempt_of(record) == 1

    def test_a_counter_below_one_is_clamped(self) -> None:
        record = _record()
        record["messageAttributes"] = {RETRY_ATTEMPT_ATTRIBUTE: {"stringValue": "-5"}}
        assert _retry_attempt_of(record) == 1

    def test_the_counter_is_read_when_present(self) -> None:
        assert _retry_attempt_of(_record(attempt=7)) == 7

    @patch("pipelines.workers.trigger.handler._get_sqs_client")
    def test_requeueing_resets_sqs_receive_count_by_minting_a_new_message(self, get_sqs) -> None:
        """This is why throttling can never dead-letter.

        The queue's ``maxReceiveCount`` is 5 and is meant for broken messages. A burst
        can legitimately need dozens of attempts, so retrying in place would exhaust
        that budget and dead-letter work that was only early. Sending a NEW message
        resets the receive count, keeping the two budgets separate.
        """
        sqs = MagicMock()
        get_sqs.return_value = sqs

        assert _requeue_with_backoff(_record(attempt=30), 30) is True
        # A send, not a visibility change — the trigger role has sqs:SendMessage but
        # not sqs:ChangeMessageVisibility, so in-place retry would fail closed.
        sqs.send_message.assert_called_once()
        assert not sqs.change_message_visibility.called

    @patch("pipelines.workers.trigger.handler._get_sqs_client")
    def test_the_requeued_copy_keeps_its_body_counter_and_tenant(self, get_sqs) -> None:
        sqs = MagicMock()
        get_sqs.return_value = sqs
        record = _record(attempt=3)
        record["body"] = json.dumps({"detail": {"tenant_id": "t-5"}})

        assert _requeue_with_backoff(record, 3) is True

        kwargs = sqs.send_message.call_args.kwargs
        assert kwargs["MessageBody"] == record["body"]
        assert kwargs["MessageAttributes"][RETRY_ATTEMPT_ATTRIBUTE]["StringValue"] == "4"
        assert kwargs["MessageAttributes"]["tenant_id"]["StringValue"] == "t-5"
        assert 1 <= kwargs["DelaySeconds"] <= 900

    @patch("pipelines.workers.trigger.handler._get_sqs_client")
    def test_a_tenant_already_on_the_record_wins(self, get_sqs) -> None:
        sqs = MagicMock()
        get_sqs.return_value = sqs
        record = _record(attempt=3)
        record["messageAttributes"]["tenant_id"] = {"stringValue": "t-9", "dataType": "String"}

        assert _requeue_with_backoff(record, 3) is True

        stamped = sqs.send_message.call_args.kwargs["MessageAttributes"]["tenant_id"]
        assert stamped["StringValue"] == "t-9"


class TestQueueUrlDerivation:
    """Derived from the ARN because the role lacks ``sqs:GetQueueUrl``."""

    def test_it_builds_the_url_from_the_arn(self) -> None:
        assert _queue_url_from_arn(QUEUE_ARN) == QUEUE_URL

    @pytest.mark.parametrize(
        "bad",
        [
            "",
            "not-an-arn",
            "arn:aws:sns:us-east-1:123456789012:topic",
            "arn:aws:sqs:us-east-1:123456789012",
        ],
    )
    def test_it_refuses_anything_that_is_not_a_queue_arn(self, bad: str) -> None:
        with pytest.raises(ValueError):
            _queue_url_from_arn(bad)


# ---------------------------------------------------------------------------
# The cap holds under a burst (on a test deployment: Default-Video ran 43 against a cap of 40)
# ---------------------------------------------------------------------------

STATE_TABLE = "mlake-test-trigger-state"
SM_ARN = "arn:aws:states:us-east-1:123456789012:stateMachine:pipe-abc"
LEDGER_KEY = {"PK": "TENANT#default", "SK": "CONC#pipe-abc"}


class _LaggingSfn:
    """ListExecutions as it behaves under a burst: a start shows up a tick later.

    ``start`` records a run at the current tick; ``list_executions`` reports only runs
    started on an EARLIER tick that have not finished, so every admission inside one
    tick sees the same stale count.
    """

    def __init__(self) -> None:
        self.tick = 0
        self.started: dict[str, int] = {}
        self.finished: set[str] = set()

    def start(self, name: str) -> None:
        self.started[name] = self.tick

    def list_executions(self, *, stateMachineArn, statusFilter, maxResults):  # noqa: N803
        assert statusFilter == "RUNNING"
        listed = [
            {"name": n}
            for n, at in self.started.items()
            if at < self.tick and n not in self.finished
        ]
        return {"executions": listed[:maxResults]}


@pytest.fixture
def ledger(monkeypatch):
    """A moto table shaped like the trigger-state table, wired into the worker."""
    import boto3
    from moto import mock_aws

    import pipelines.workers.trigger.handler as h

    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
            TableName=STATE_TABLE,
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
        monkeypatch.setattr(h, "TRIGGER_STATE_TABLE", STATE_TABLE)
        monkeypatch.setattr(h, "_get_dynamodb_resource", lambda: ddb)
        yield table


def _admit(sfn: _LaggingSfn, name: str, max_concurrent: int = 40) -> bool:
    from pipelines.workers.trigger.handler import _admit_start

    admitted = _admit_start(
        sfn,
        SM_ARN,
        max_concurrent,
        tenant_id="default",
        pipeline_id="pipe-abc",
        execution_name=name,
    )
    if admitted:
        sfn.start(name)
    return admitted


class TestTheCapHoldsUnderABurst:
    """ListExecutions lags, so counting it alone let concurrent starts overshoot."""

    def test_a_burst_against_a_stale_list_admits_exactly_the_cap(self, ledger) -> None:
        sfn = _LaggingSfn()

        admitted = [_admit(sfn, f"run-{i}") for i in range(45)]

        assert admitted.count(True) == 40
        assert admitted[40:] == [False] * 5

    def test_a_finished_run_frees_exactly_one_slot(self, ledger) -> None:
        sfn = _LaggingSfn()
        for i in range(40):
            assert _admit(sfn, f"run-{i}")
        sfn.tick += 1  # the 40 are now listed RUNNING
        assert not _admit(sfn, "late-0")  # at the cap; this pass prunes the listed ones

        sfn.finished.add("run-7")

        assert _admit(sfn, "late-1")
        assert not _admit(sfn, "late-2")

    def test_an_old_reservation_is_pruned(self, ledger, monkeypatch) -> None:
        import pipelines.workers.trigger.handler as h

        sfn = _LaggingSfn()
        clock = [1_000_000]
        monkeypatch.setattr(h, "_now_epoch", lambda: clock[0])
        assert _admit(sfn, "crashed-before-start", max_concurrent=1)
        sfn.started.clear()  # its StartExecution never happened
        assert not _admit(sfn, "next", max_concurrent=1)

        clock[0] += h.TRIGGER_RESERVATION_SECONDS + 1

        assert _admit(sfn, "next", max_concurrent=1)
        reservations = ledger.get_item(Key=LEDGER_KEY)["Item"]["reservations"]
        assert set(reservations) == {"next"}

    def test_a_redelivered_start_keeps_its_own_slot(self, ledger) -> None:
        sfn = _LaggingSfn()
        assert _admit(sfn, "run-0", max_concurrent=1)

        assert _admit(sfn, "run-0", max_concurrent=1)
        assert not _admit(sfn, "run-1", max_concurrent=1)

    def test_a_conflicting_writer_is_retried_and_the_cap_still_holds(
        self, ledger, monkeypatch
    ) -> None:
        """Another worker admits between our read and our write: we re-read, recount."""
        import pipelines.workers.trigger.handler as h

        class _RacedTable:
            def __init__(self, real, racers: int) -> None:
                self._real = real
                self._racers = racers

            def get_item(self, **kwargs):
                got = self._real.get_item(**kwargs)
                if self._racers:
                    self._racers -= 1
                    # A concurrent admission lands after our read.
                    self._real.update_item(
                        Key=LEDGER_KEY,
                        UpdateExpression=(
                            "SET reservations = if_not_exists(reservations, :empty), "
                            "revision = if_not_exists(revision, :zero) + :one"
                        ),
                        ExpressionAttributeValues={":empty": {}, ":zero": 0, ":one": 1},
                    )
                    self._real.update_item(
                        Key=LEDGER_KEY,
                        UpdateExpression="SET reservations.#n = :t",
                        ExpressionAttributeNames={"#n": f"racer-{self._racers}"},
                        ExpressionAttributeValues={":t": h._now_epoch()},
                    )
                return got

            def __getattr__(self, name):
                return getattr(self._real, name)

        raced = _RacedTable(ledger, racers=2)

        class _Ddb:
            def Table(self, _name):  # noqa: N802
                return raced

        monkeypatch.setattr(h, "_get_dynamodb_resource", lambda: _Ddb())
        add_metric = MagicMock()
        monkeypatch.setattr(h.metrics, "add_metric", add_metric)
        sfn = _LaggingSfn()

        # Cap 3: two racers win, we retry and take the last slot.
        assert _admit(sfn, "ours", max_concurrent=3)
        conflicts = [
            c for c in add_metric.call_args_list if c.kwargs["name"] == "ExecutionAdmissionConflict"
        ]
        assert len(conflicts) == 2
        assert set(ledger.get_item(Key=LEDGER_KEY)["Item"]["reservations"]) == {
            "racer-0",
            "racer-1",
            "ours",
        }
        assert not _admit(sfn, "theirs", max_concurrent=3)

    def test_endless_conflicts_throttle_rather_than_overshoot(self, ledger, monkeypatch) -> None:
        import pipelines.workers.trigger.handler as h

        monkeypatch.setattr(h, "_write_ledger", lambda *a, **k: False)

        assert not _admit(_LaggingSfn(), "ours")

    def test_a_failed_start_releases_its_slot(self, ledger) -> None:
        from pipelines.workers.trigger.handler import _release_admission

        sfn = _LaggingSfn()
        assert _admit(sfn, "run-0", max_concurrent=1)

        _release_admission(tenant_id="default", pipeline_id="pipe-abc", execution_name="run-0")

        assert _admit(sfn, "run-1", max_concurrent=1)

    def test_without_a_state_table_it_is_the_plain_count(self, monkeypatch) -> None:
        import pipelines.workers.trigger.handler as h

        monkeypatch.setattr(h, "TRIGGER_STATE_TABLE", "")
        monkeypatch.setattr(
            h, "_get_dynamodb_resource", MagicMock(side_effect=AssertionError("no ledger"))
        )
        sfn = _LaggingSfn()

        # The old count against a stale list: every admission in the tick passes.
        assert all(_admit(sfn, f"run-{i}", max_concurrent=2) for i in range(3))
        sfn.tick += 1
        assert not _admit(sfn, "run-3", max_concurrent=2)
