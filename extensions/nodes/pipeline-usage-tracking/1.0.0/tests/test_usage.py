"""The cost arithmetic and the history folding.

Synthetic histories rather than a recorded fixture: the claims worth pinning are about
ATTRIBUTION — which state an attempt belongs to when several interleave — and a recorded
history cannot be trusted to contain the interleaving without first trusting the code that
read it.

Event shapes mirror the Step Functions API: ``{id, previousEventId, type, timestamp}``
plus the per-type details block.
"""

from __future__ import annotations

import math

import pytest
import usage


def _entered(event_id: int, previous: int, name: str, ts: float) -> dict:
    return {
        "id": event_id,
        "previousEventId": previous,
        "type": "TaskStateEntered",
        "timestamp": ts,
        "stateEnteredEventDetails": {"name": name},
    }


def _scheduled(event_id: int, previous: int, arn: str, ts: float) -> dict:
    return {
        "id": event_id,
        "previousEventId": previous,
        "type": "LambdaFunctionScheduled",
        "timestamp": ts,
        "lambdaFunctionScheduledEventDetails": {"resource": arn},
    }


def _started(event_id: int, previous: int, ts: float) -> dict:
    return {
        "id": event_id,
        "previousEventId": previous,
        "type": "LambdaFunctionStarted",
        "timestamp": ts,
    }


def _ended(event_id: int, previous: int, ts: float, *, failed: bool = False) -> dict:
    return {
        "id": event_id,
        "previousEventId": previous,
        "type": "LambdaFunctionFailed" if failed else "LambdaFunctionSucceeded",
        "timestamp": ts,
    }


ARN_A = "arn:aws:lambda:us-east-1:1:function:state-a"
ARN_B = "arn:aws:lambda:us-east-1:1:function:state-b"


class TestEstimateCost:
    def test_arm64_is_cheaper_than_x86_for_the_same_work(self) -> None:
        """~20% cheaper per GB-second, which is why the architecture is resolved rather
        than assumed — assuming x86 would over-state every arm64 node in this repo."""
        arm = usage.estimate_cost(memory_mb=1024, duration_sec=10, architecture=usage.ARM64)
        x86 = usage.estimate_cost(memory_mb=1024, duration_sec=10, architecture=usage.X86_64)
        assert arm < x86

    def test_it_matches_the_published_formula(self) -> None:
        # (memory/1024) * seconds * per_gb_second + invocations * per_request
        expected = (2048 / 1024.0) * 5.0 * 0.0000133334 + 3 * 0.0000002
        actual = usage.estimate_cost(
            memory_mb=2048, duration_sec=5.0, architecture=usage.ARM64, invocations=3
        )
        assert math.isclose(actual, round(expected, 8), abs_tol=1e-12)

    def test_an_unknown_architecture_prices_as_the_more_expensive_one(self) -> None:
        """So an unresolved configuration OVER-states rather than under-states the bill."""
        unknown = usage.estimate_cost(memory_mb=1024, duration_sec=10, architecture="risc-v")
        x86 = usage.estimate_cost(memory_mb=1024, duration_sec=10, architecture=usage.X86_64)
        assert unknown == x86

    def test_requests_are_charged_per_invocation(self) -> None:
        one = usage.estimate_cost(
            memory_mb=128, duration_sec=0.0, architecture=usage.ARM64, invocations=1
        )
        ten = usage.estimate_cost(
            memory_mb=128, duration_sec=0.0, architecture=usage.ARM64, invocations=10
        )
        assert math.isclose(ten, round(one * 10, 8), abs_tol=1e-12)


class TestFoldHistory:
    def test_an_attempt_is_attributed_to_the_state_that_scheduled_it(self) -> None:
        events = [
            _entered(1, 0, "segment", 100.0),
            _scheduled(2, 1, ARN_A, 100.0),
            _started(3, 2, 100.1),
            _ended(4, 3, 102.0),
        ]

        attempts = usage.fold_history(events)

        assert list(attempts) == ["segment"]
        assert attempts["segment"][0]["ended"] == 102.0
        assert attempts["segment"][0]["resource"] == ARN_A

    def test_interleaved_map_iterations_stay_with_their_own_state(self) -> None:
        """THE reason attribution walks the id chain rather than tracking "the last state
        entered". A Map's iterations overlap by design, so a positional rule assigns one
        iteration's attempt to whichever state happened to be entered most recently."""
        events = [
            _entered(1, 0, "map_chunk", 100.0),
            _scheduled(2, 1, ARN_A, 100.0),
            _entered(3, 0, "other", 100.05),
            _scheduled(4, 3, ARN_B, 100.05),
            # The two terminals arrive out of scheduling order.
            _ended(5, 4, 101.0),
            _ended(6, 2, 105.0),
        ]

        attempts = usage.fold_history(events)

        assert set(attempts) == {"map_chunk", "other"}
        assert attempts["map_chunk"][0]["resource"] == ARN_A
        assert attempts["map_chunk"][0]["ended"] == 105.0
        assert attempts["other"][0]["resource"] == ARN_B
        assert attempts["other"][0]["ended"] == 101.0

    def test_several_attempts_under_one_state_are_all_kept(self) -> None:
        """A Map state, or a retried one: the state is billed for every attempt."""
        events = [
            _entered(1, 0, "map_chunk", 100.0),
            _scheduled(2, 1, ARN_A, 100.0),
            _ended(3, 2, 101.0),
            _scheduled(4, 1, ARN_A, 100.0),
            _ended(5, 4, 103.0),
        ]

        attempts = usage.fold_history(events)

        assert len(attempts["map_chunk"]) == 2

    def test_a_failed_attempt_is_flagged_and_still_billed(self) -> None:
        """A Retry re-invokes, so the failed attempt was paid for. Dropping it would make
        billed time look lower than the invoice."""
        events = [
            _entered(1, 0, "flaky", 100.0),
            _scheduled(2, 1, ARN_A, 100.0),
            _ended(3, 2, 101.0, failed=True),
        ]

        attempts = usage.fold_history(events)

        assert attempts["flaky"][0]["failed"] is True
        assert attempts["flaky"][0]["ended"] == 101.0

    def test_an_unterminated_attempt_is_kept_with_no_end(self) -> None:
        """This node runs LAST, so its own attempt is always mid-flight. Dropping
        unterminated attempts would silently omit the state doing the accounting."""
        events = [
            _entered(1, 0, "usage", 100.0),
            _scheduled(2, 1, ARN_A, 100.0),
        ]

        attempts = usage.fold_history(events)

        assert attempts["usage"][0]["ended"] is None

    def test_an_attempt_with_no_owning_state_is_skipped_not_guessed(self) -> None:
        events = [_scheduled(2, 0, ARN_A, 100.0)]
        assert usage.fold_history(events) == {}

    def test_a_cyclic_previous_id_does_not_hang(self) -> None:
        """A malformed history must not spin forever in the chain walk."""
        events = [
            {"id": 1, "previousEventId": 2, "type": "Other", "timestamp": 100.0},
            {"id": 2, "previousEventId": 1, "type": "Other", "timestamp": 100.0},
            _scheduled(3, 1, ARN_A, 100.0),
        ]
        assert usage.fold_history(events) == {}

    def test_iso_and_numeric_timestamps_are_both_accepted(self) -> None:
        events = [
            _entered(1, 0, "s", "2026-09-07T10:00:00+00:00"),
            _scheduled(2, 1, ARN_A, "2026-09-07T10:00:00+00:00"),
            _ended(3, 2, "2026-09-07T10:00:02+00:00"),
        ]

        attempts = usage.fold_history(events)

        record = attempts["s"][0]
        assert record["ended"] - record["scheduled"] == pytest.approx(2.0)


class TestSummarise:
    CONFIGS = {ARN_A: {"memory_mb": 1024, "architecture": usage.ARM64}}

    def test_billed_seconds_SUM_across_attempts_but_wall_time_is_the_max(self) -> None:
        """A Map's iterations overlap. Summing wall time would claim a fan-out took as
        long as its parts run serially, which is the opposite of what a fan-out is for."""
        attempts = {
            "map_chunk": [
                {"scheduled": 100.0, "ended": 110.0, "failed": False, "resource": ARN_A},
                {"scheduled": 100.0, "ended": 104.0, "failed": False, "resource": ARN_A},
            ]
        }

        rows = usage.summarise(attempts, self.CONFIGS)

        assert rows[0]["total_billed_sec"] == 14.0
        assert rows[0]["wall_sec"] == 10.0
        assert rows[0]["invocations"] == 2

    def test_an_unresolved_config_is_flagged_and_priced_conservatively(self) -> None:
        """A missing configuration must not price as free — the total would look complete
        and be wrong."""
        attempts = {
            "mystery": [{"scheduled": 100.0, "ended": 110.0, "failed": False, "resource": ARN_B}]
        }

        rows = usage.summarise(attempts, self.CONFIGS)

        assert rows[0]["config_resolved"] is False
        assert rows[0]["architecture"] == usage.X86_64
        assert rows[0]["memory_mb"] == 128
        assert rows[0]["estimated_cost"] > 0.0

    def test_this_nodes_own_unterminated_attempt_uses_the_measured_elapsed(self) -> None:
        """Its terminal event does not exist yet, so the handler measures it."""
        attempts = {
            "usage": [{"scheduled": 100.0, "ended": None, "failed": False, "resource": ARN_A}]
        }

        rows = usage.summarise(attempts, self.CONFIGS, self_state="usage", self_elapsed_sec=1.5)

        assert rows[0]["total_billed_sec"] == 1.5
        assert rows[0]["incomplete"] == 0

    def test_another_states_unterminated_attempt_is_counted_as_incomplete(self) -> None:
        """Not silently priced at zero: a state still running is a gap in the total, and
        the document says so rather than implying the run is fully accounted."""
        attempts = {
            "still_running": [
                {"scheduled": 100.0, "ended": None, "failed": False, "resource": ARN_A}
            ]
        }

        rows = usage.summarise(attempts, self.CONFIGS, self_state="usage")

        assert rows[0]["incomplete"] == 1
        assert rows[0]["total_billed_sec"] == 0.0

    def test_retries_are_reported_so_billed_can_exceed_wall(self) -> None:
        attempts = {
            "flaky": [
                {"scheduled": 100.0, "ended": 101.0, "failed": True, "resource": ARN_A},
                {"scheduled": 101.0, "ended": 103.0, "failed": False, "resource": ARN_A},
            ]
        }

        rows = usage.summarise(attempts, self.CONFIGS)

        assert rows[0]["retried"] == 1
        assert rows[0]["total_billed_sec"] > rows[0]["wall_sec"]

    def test_rows_are_ordered_by_first_scheduling(self) -> None:
        """So the document reads in execution order rather than dict order."""
        attempts = {
            "second": [{"scheduled": 200.0, "ended": 201.0, "failed": False, "resource": ARN_A}],
            "first": [{"scheduled": 100.0, "ended": 101.0, "failed": False, "resource": ARN_A}],
        }

        rows = usage.summarise(attempts, self.CONFIGS)

        assert [r["state"] for r in rows] == ["first", "second"]
        assert all("first_scheduled" not in r for r in rows), "internal key must not leak"
