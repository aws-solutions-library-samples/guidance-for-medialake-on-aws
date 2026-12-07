"""Batching, waiting and merging — the arithmetic, without AWS.

``await_jobs`` takes ``sleep`` and ``now`` as arguments so the 780-second budget is tested in
microseconds; a test that actually elapsed it would be the one test nobody runs.
"""

from __future__ import annotations

import pytest
from batching import (
    DEFAULT_MAX_WAIT_SECONDS,
    DEFAULT_POLL_INTERVAL_SECONDS,
    BatchError,
    JobFailed,
    JobTimedOut,
    await_jobs,
    failure_detail,
    is_transient_failure,
    merge_items,
    split_batches,
    terminal_status,
)


class _Clock:
    """A monotonic clock that only advances when ``sleep`` is called."""

    def __init__(self) -> None:
        self.t = 500.0

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


def _regions(count: int) -> list[dict[str, object]]:
    return [
        {"id": i, "spans": [[float(i), float(i) + 1.0]], "quality": "high"} for i in range(count)
    ]


class TestSplitBatches:
    def test_the_observed_case_needs_three_requests(self) -> None:
        """441 utterances from a 61-minute asset against the API's 200-region cap.

        200, not the serving image's 256: the Models Service's own schema caps `input.regions`
        at 200 and rejects above it with "Invalid request body" before the image is reached.
        A batch of 256 is exactly how that was discovered.
        """
        batches = split_batches(_regions(441), max_per_request=200)
        assert [len(b) for b in batches] == [200, 200, 41]

    def test_a_list_at_the_cap_stays_one_request(self) -> None:
        assert len(split_batches(_regions(200), max_per_request=200)) == 1

    def test_one_over_the_cap_becomes_two(self) -> None:
        assert [len(b) for b in split_batches(_regions(201), max_per_request=200)] == [200, 1]

    def test_order_is_preserved_and_contiguous(self) -> None:
        """A region's identity is its id and the merge keys on that, so the one thing
        batching may not do is lose or reorder one."""
        batches = split_batches(_regions(300), max_per_request=100)
        flat = [r["id"] for b in batches for r in b]
        assert flat == list(range(300))

    def test_no_region_appears_twice(self) -> None:
        batches = split_batches(_regions(441), max_per_request=200)
        flat = [r["id"] for b in batches for r in b]
        assert len(flat) == len(set(flat)) == 441

    def test_empty_is_no_batches_rather_than_one_empty_batch(self) -> None:
        """An empty request is refused by the image, so it must never be submitted."""
        assert split_batches([], max_per_request=256) == []

    @pytest.mark.parametrize("cap", [0, -1])
    def test_a_non_positive_cap_is_refused(self, cap: int) -> None:
        with pytest.raises(BatchError, match="must be positive"):
            split_batches(_regions(3), max_per_request=cap)

    def test_a_three_hour_asset_still_batches_sanely(self) -> None:
        batches = split_batches(_regions(2000), max_per_request=200)
        assert len(batches) == 10
        assert sum(len(b) for b in batches) == 2000


class TestTerminalStatus:
    @pytest.mark.parametrize("status", ["succeeded", "SUCCEEDED", "completed"])
    def test_success_vocabulary(self, status: str) -> None:
        assert terminal_status({"status": status}) == (status, True)

    @pytest.mark.parametrize("status", ["failed", "error", "cancelled"])
    def test_failure_vocabulary(self, status: str) -> None:
        assert terminal_status({"status": status})[1] is False

    @pytest.mark.parametrize("status", ["queued", "processing"])
    def test_running_is_neither(self, status: str) -> None:
        assert terminal_status({"status": status})[1] is None

    def test_it_reads_through_the_api_envelope(self) -> None:
        assert terminal_status({"data": {"status": "succeeded"}})[1] is True

    def test_no_status_raises_rather_than_polling_out_the_budget(self) -> None:
        with pytest.raises(BatchError, match="no status or state"):
            terminal_status({"jobId": "j-1"})


class TestAwaitJobsIsConcurrent:
    """The property the fan-out rests on: waiting together costs the SLOWEST batch."""

    def test_four_batches_finishing_together_cost_one_batchs_wait(self) -> None:
        remaining = {f"j-{i}": 3 for i in range(4)}

        def fetch(job_id: str) -> dict[str, object]:
            remaining[job_id] -= 1
            return {"status": "succeeded" if remaining[job_id] <= 0 else "processing"}

        clock = _Clock()
        done = await_jobs(
            list(remaining), fetch, sleep=clock.sleep, now=clock.now, poll_interval_seconds=5.0
        )
        assert len(done) == 4
        assert clock.t - 500.0 == 10.0  # two sleeps, not 4 x 10

    def test_a_finished_batch_is_not_re_polled(self) -> None:
        counts = {"j-slow": 0, "j-fast": 0}

        def fetch(job_id: str) -> dict[str, object]:
            counts[job_id] += 1
            if job_id == "j-fast":
                return {"status": "succeeded"}
            return {"status": "succeeded" if counts[job_id] >= 3 else "processing"}

        clock = _Clock()
        await_jobs(["j-slow", "j-fast"], fetch, sleep=clock.sleep, now=clock.now)
        assert counts["j-fast"] == 1

    def test_one_failed_batch_stops_the_wait_immediately(self) -> None:
        def fetch(job_id: str) -> dict[str, object]:
            if job_id == "j-2":
                return {"status": "failed", "result": {"error": {"message": "boom"}}}
            return {"status": "processing"}

        clock = _Clock()
        with pytest.raises(JobFailed, match="boom"):
            await_jobs(["j-1", "j-2"], fetch, sleep=clock.sleep, now=clock.now)
        assert clock.t == 500.0, "must not sleep before failing"

    def test_the_timeout_names_the_outstanding_batches(self) -> None:
        clock = _Clock()
        with pytest.raises(JobTimedOut) as caught:
            await_jobs(
                ["j-done", "j-1"],
                lambda jid: {"status": "succeeded"} if jid == "j-done" else {"status": "queued"},
                sleep=clock.sleep,
                now=clock.now,
                max_wait_seconds=12.0,
                poll_interval_seconds=5.0,
            )
        message = str(caught.value)
        assert "1 of 2 batch job(s)" in message and "j-1='queued'" in message
        assert "j-done" not in message

    def test_the_budget_expires_before_it_is_exceeded(self) -> None:
        clock = _Clock()
        with pytest.raises(JobTimedOut):
            await_jobs(
                ["j-1"],
                lambda _: {"status": "queued"},
                sleep=clock.sleep,
                now=clock.now,
                max_wait_seconds=20.0,
                poll_interval_seconds=6.0,
            )
        assert clock.t - 500.0 <= 20.0

    def test_an_empty_list_is_refused(self) -> None:
        with pytest.raises(BatchError, match="no job ids"):
            await_jobs([], lambda _: {}, sleep=lambda _: None, now=lambda: 0.0)

    def test_the_wait_budget_is_below_the_nodes_own_timeout(self) -> None:
        """870 s manifest timeout, and the middleware's guard fires 30 s early — this
        refusal must be the one the operator sees."""
        assert DEFAULT_MAX_WAIT_SECONDS < 870 - 30

    def test_the_poll_interval_suits_a_fast_stage(self) -> None:
        """An embedding batch returns in seconds; the transcription node's 10 s would spend
        most of the wall waiting past completion."""
        assert DEFAULT_POLL_INTERVAL_SECONDS <= 5.0


class TestFailureDetailAndClassification:
    SKEW = "Signature not yet current: 20260908T080646Z is still later than 20260908T080629Z"

    def test_it_reads_result_error_message(self) -> None:
        """Where the Models Service actually puts it."""
        assert failure_detail({"result": {"error": {"message": "boom"}}}) == "boom"

    def test_it_falls_back_to_the_code(self) -> None:
        assert failure_detail({"result": {"error": {"code": "THROTTLED"}}}) == "THROTTLED"

    def test_an_absent_reason_says_so(self) -> None:
        assert failure_detail({"status": "failed"}) == "no error detail on the job record"

    def test_the_observed_skew_is_transient(self) -> None:
        assert is_transient_failure(self.SKEW) is True

    @pytest.mark.parametrize(
        "reason",
        [
            "Rate exceeded",
            "TooManyRequests",
            "connection reset",
            "The job exceeded its deadline without completing. Its worker was lost; resubmit the request.",
            "JOB_TIMEOUT",
        ],
    )
    def test_infrastructure_faults_are_transient(self, reason: str) -> None:
        assert is_transient_failure(reason) is True

    @pytest.mark.parametrize(
        "reason",
        [
            "Runtime.OutOfMemory",
            "Task timed out after 900.00 seconds",
            "The model did not complete within the function timeout",
            "MODEL_TIMEOUT",
            "",
            "bad request",
        ],
    )
    def test_work_related_failures_are_permanent(self, reason: str) -> None:
        assert is_transient_failure(reason) is False


class TestMergeItems:
    def test_batches_are_concatenated_in_order(self) -> None:
        merged, dupes = merge_items([[{"id": 0}, {"id": 1}], [{"id": 2}]])
        assert [i["id"] for i in merged] == [0, 1, 2]
        assert dupes == []

    def test_a_duplicate_id_is_reported_not_silently_collapsed(self) -> None:
        """Batches are disjoint slices, so a duplicate means one utterance would get two
        different voiceprints — a correctness signal rather than something to tidy away."""
        merged, dupes = merge_items([[{"id": 0}, {"id": 1}], [{"id": 1}, {"id": 2}]])
        assert dupes == [1]
        assert [i["id"] for i in merged] == [0, 1, 2], "the first occurrence wins"

    def test_an_empty_batch_contributes_nothing(self) -> None:
        merged, dupes = merge_items([[], [{"id": 5}], []])
        assert [i["id"] for i in merged] == [5] and dupes == []

    def test_a_non_list_batch_is_tolerated(self) -> None:
        """A job that returned no items must not lose the batches either side of it."""
        merged, _ = merge_items([[{"id": 1}], None, [{"id": 2}]])  # type: ignore[list-item]
        assert [i["id"] for i in merged] == [1, 2]

    def test_an_item_without_an_id_is_kept(self) -> None:
        """The model owns the item shape; dropping one for lacking a key we index on would
        lose a vector that merge_results might still place."""
        merged, dupes = merge_items([[{"embedding": [0.1]}]])
        assert len(merged) == 1 and dupes == []

    def test_441_utterances_across_two_batches_all_arrive(self) -> None:
        first = [{"id": i} for i in range(256)]
        second = [{"id": i} for i in range(256, 441)]
        merged, dupes = merge_items([first, second])
        assert len(merged) == 441 and dupes == []
        assert [i["id"] for i in merged] == list(range(441))
