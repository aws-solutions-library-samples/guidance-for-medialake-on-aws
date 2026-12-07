"""The window→job arithmetic: budgets, polling, terminal statuses, concatenation.

Everything here is exercised without AWS. ``await_job`` takes ``sleep`` and ``now`` as
arguments precisely so the 780-second budget can be tested in microseconds; a test that
actually elapsed it would be the one test nobody runs.
"""

from __future__ import annotations

import pytest
from decode import (
    DEFAULT_MAX_CONTENT_SECONDS,
    DEFAULT_MAX_WAIT_SECONDS,
    DEFAULT_POLL_INTERVAL_SECONDS,
    DEFAULT_REAL_TIME_FACTOR,
    DecodeError,
    JobFailed,
    JobTimedOut,
    await_job,
    await_jobs,
    concat_segments,
    content_seconds,
    is_transient_failure,
    max_content_seconds,
    terminal_status,
    window_regions,
)


class _Clock:
    """A monotonic clock that only advances when ``sleep`` is called."""

    def __init__(self) -> None:
        self.t = 1000.0

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


class TestWindowRegions:
    def test_regions_mode_uses_the_planned_regions(self) -> None:
        window = {
            "index": 0,
            "start": 1.0,
            "end": 40.0,
            "regions": [{"start": 1.0, "end": 10.0}, {"start": 30.0, "end": 40.0}],
        }
        assert window_regions(window) == [
            {"start": 1.0, "end": 10.0},
            {"start": 30.0, "end": 40.0},
        ]

    def test_fixed_mode_window_becomes_one_region(self) -> None:
        """A fixed window has no regions; its own span IS the span to decode."""
        assert window_regions({"index": 2, "start": 720.0, "end": 1080.0}) == [
            {"start": 720.0, "end": 1080.0}
        ]

    def test_empty_regions_list_is_refused_not_promoted_to_the_extent(self) -> None:
        """The dangerous default this exists to prevent.

        Falling back to the window's extent would transcribe the silence the segmenter
        deliberately excluded, and would report success while doing it.
        """
        with pytest.raises(DecodeError, match="empty 'regions' list"):
            window_regions({"index": 0, "start": 0.0, "end": 360.0, "regions": []})

    def test_region_without_start_is_refused(self) -> None:
        with pytest.raises(DecodeError, match=r"regions\[1\] has no 'start'"):
            window_regions({"regions": [{"start": 0.0, "end": 1.0}, {"end": 2.0}]})

    def test_an_object_that_is_not_a_window_is_refused(self) -> None:
        with pytest.raises(DecodeError, match="neither 'regions' nor"):
            window_regions({"chunk_index": 3})

    def test_non_dict_is_refused(self) -> None:
        with pytest.raises(DecodeError, match="must be an object"):
            window_regions([{"start": 0.0, "end": 1.0}])


class TestContentSeconds:
    def test_sums_region_durations_not_the_extent(self) -> None:
        """Forty seconds of speech spread over a 600-second span is forty seconds of work.

        The ASR crops per region and never decodes the gaps, so extent overstates the cost.
        """
        regions = [{"start": 0.0, "end": 20.0}, {"start": 580.0, "end": 600.0}]
        assert content_seconds(regions) == 40.0

    def test_ignores_a_negative_duration_rather_than_subtracting_it(self) -> None:
        regions = [{"start": 10.0, "end": 5.0}, {"start": 0.0, "end": 3.0}]
        assert content_seconds(regions) == 3.0

    def test_empty_is_zero(self) -> None:
        assert content_seconds([]) == 0.0


class TestTheContentCeilingIsDerivedFromTheLambdaWall:
    def test_the_default_ceiling_fits_inside_900_seconds_at_the_measured_factor(self) -> None:
        """The ceiling is not a round number someone liked; it is the wall, less margin.

        If either the factor or the ceiling is edited without the other, this fails — which
        is the point, because the two together are the whole justification for the number.
        """
        predicted = DEFAULT_MAX_CONTENT_SECONDS * DEFAULT_REAL_TIME_FACTOR
        assert predicted < 900.0, f"{predicted:.0f}s of decode does not fit a 900s Lambda"
        assert predicted > 700.0, (
            f"{predicted:.0f}s leaves {900 - predicted:.0f}s of a 900s wall unused — the "
            "ceiling is too conservative to be worth the extra windows it costs"
        )

    def test_the_wait_budget_is_below_the_nodes_own_timeout(self) -> None:
        """870 s manifest timeout, and the middleware's guard fires 30 s early.

        The wait must expire FIRST so the operator gets this node's message — which names
        the window and the elapsed time — rather than a SIGALRM from the timeout guard.
        """
        assert DEFAULT_MAX_WAIT_SECONDS < 870 - 30


class TestTerminalStatus:
    @pytest.mark.parametrize("status", ["succeeded", "SUCCEEDED", "completed", "Success"])
    def test_success_vocabulary_is_case_insensitive(self, status: str) -> None:
        assert terminal_status({"status": status}) == (status, True)

    @pytest.mark.parametrize("status", ["failed", "FAILED", "error", "cancelled", "timed_out"])
    def test_failure_vocabulary(self, status: str) -> None:
        assert terminal_status({"status": status})[1] is False

    @pytest.mark.parametrize("status", ["queued", "processing", "IN_PROGRESS"])
    def test_running_is_neither(self, status: str) -> None:
        assert terminal_status({"status": status})[1] is None

    def test_reads_through_the_api_envelope(self) -> None:
        """``GET /v1/models/jobs/{id}`` answers under ``data``; the raw record does not."""
        assert terminal_status({"data": {"status": "succeeded"}}) == ("succeeded", True)

    def test_accepts_state_as_well_as_status(self) -> None:
        assert terminal_status({"state": "succeeded"})[1] is True

    def test_a_document_with_no_status_raises_rather_than_reading_as_running(self) -> None:
        """Otherwise an unreadable response polls out the whole budget and reports a
        timeout, which sends the operator looking at the model instead of the response."""
        with pytest.raises(DecodeError, match="no status or state"):
            terminal_status({"jobId": "j-1"})


class TestAwaitJob:
    def test_a_job_already_complete_costs_no_poll_interval(self) -> None:
        clock = _Clock()
        result = await_job(
            "j-1",
            lambda _: {"status": "succeeded", "result": {}},
            sleep=clock.sleep,
            now=clock.now,
        )
        assert result["polls"] == 1
        assert result["waited_seconds"] == 0.0

    def test_polls_until_terminal(self) -> None:
        statuses = iter(["queued", "processing", "processing", "succeeded"])
        clock = _Clock()
        result = await_job(
            "j-1",
            lambda _: {"status": next(statuses)},
            sleep=clock.sleep,
            now=clock.now,
            poll_interval_seconds=10.0,
        )
        assert result["polls"] == 4
        assert result["waited_seconds"] == 30.0

    def test_a_failed_job_raises_with_the_providers_reason(self) -> None:
        clock = _Clock()
        with pytest.raises(JobFailed, match="model timed out"):
            await_job(
                "j-1",
                lambda _: {"status": "failed", "error": "model timed out"},
                sleep=clock.sleep,
                now=clock.now,
            )

    def test_a_failed_job_with_no_detail_still_says_so(self) -> None:
        clock = _Clock()
        with pytest.raises(JobFailed, match="no error detail"):
            await_job("j-1", lambda _: {"status": "failed"}, sleep=clock.sleep, now=clock.now)

    def test_the_budget_expires_before_it_is_exceeded(self) -> None:
        """It stops when the NEXT sleep would cross the budget, not after crossing it.

        Sleeping past the budget would leave the node with no time to write its failure,
        and the middleware's guard would fire instead.
        """
        clock = _Clock()
        with pytest.raises(JobTimedOut, match="1 of 1 job"):
            await_job(
                "j-1",
                lambda _: {"status": "processing"},
                sleep=clock.sleep,
                now=clock.now,
                max_wait_seconds=100.0,
                poll_interval_seconds=30.0,
            )
        assert clock.t - 1000.0 <= 100.0

    def test_the_timeout_message_carries_the_elapsed_time_and_last_status(self) -> None:
        clock = _Clock()
        with pytest.raises(JobTimedOut) as caught:
            await_job(
                "j-1",
                lambda _: {"status": "processing"},
                sleep=clock.sleep,
                now=clock.now,
                max_wait_seconds=25.0,
                poll_interval_seconds=10.0,
            )
        message = str(caught.value)
        assert "20.0s" in message and "processing" in message and "windowSeconds" in message

    def test_an_empty_job_id_is_refused_before_any_fetch(self) -> None:
        def explode(_: str) -> dict[str, object]:
            raise AssertionError("must not fetch without a job id")

        with pytest.raises(DecodeError, match="no job id"):
            await_job("", explode, sleep=lambda _: None, now=lambda: 0.0)

    @pytest.mark.parametrize("bad", [0.0, -1.0])
    def test_a_non_positive_budget_is_refused(self, bad: float) -> None:
        with pytest.raises(DecodeError, match="maxWaitSeconds must be positive"):
            await_job(
                "j-1", lambda _: {}, sleep=lambda _: None, now=lambda: 0.0, max_wait_seconds=bad
            )

    @pytest.mark.parametrize("bad", [0.0, -5.0])
    def test_a_non_positive_poll_interval_is_refused(self, bad: float) -> None:
        """Zero would spin at the API as fast as the Lambda can issue requests."""
        with pytest.raises(DecodeError, match="pollIntervalSeconds must be positive"):
            await_job(
                "j-1",
                lambda _: {},
                sleep=lambda _: None,
                now=lambda: 0.0,
                poll_interval_seconds=bad,
            )

    def test_returns_the_record_from_under_the_api_envelope(self) -> None:
        clock = _Clock()
        result = await_job(
            "j-1",
            lambda _: {"data": {"status": "succeeded", "result": {"output": {"segments": [1]}}}},
            sleep=clock.sleep,
            now=clock.now,
        )
        assert result["job"]["result"]["output"]["segments"] == [1]

    def test_the_default_poll_interval_is_the_documented_one(self) -> None:
        statuses = iter(["processing", "succeeded"])
        clock = _Clock()
        result = await_job(
            "j-1", lambda _: {"status": next(statuses)}, sleep=clock.sleep, now=clock.now
        )
        assert result["waited_seconds"] == DEFAULT_POLL_INTERVAL_SECONDS


def _otio(start: float, end: float, text: str) -> dict[str, object]:
    """A cue in the ASR's real OTIO shape."""
    return {
        "timeRange": {
            "startTime": {"value": start, "rate": 1},
            "duration": {"value": end - start, "rate": 1},
        },
        "text": text,
    }


class TestConcatSegments:
    def test_orders_by_cue_start_across_windows(self) -> None:
        merged = concat_segments(
            [
                (1, [{"start": 400.0, "text": "third"}]),
                (0, [{"start": 1.0, "text": "first"}, {"start": 200.0, "text": "second"}]),
            ]
        )
        assert [s["text"] for s in merged] == ["first", "second", "third"]

    def test_a_tie_is_broken_by_window_index_so_the_order_is_total(self) -> None:
        """Padded spans overlap on purpose, so two windows can produce the same timestamp.

        Without a tie-break the transcript could reorder between identical runs.
        """
        merged = concat_segments(
            [
                (1, [{"start": 100.0, "text": "from-second"}]),
                (0, [{"start": 100.0, "text": "from-first"}]),
            ]
        )
        assert [s["text"] for s in merged] == ["from-first", "from-second"]

    def test_reads_the_asrs_real_otio_timerange(self) -> None:
        """``startTime`` is ``{value, rate}``, not a number — the shape onnx-asr emits.

        An earlier version called ``float()`` on that dict, scored every cue 0.0, and left
        the ordering resting on sort stability by accident. This is the case that catches it:
        the two cues are in the SAME window, so a tie-break cannot save a broken start.
        """
        merged = concat_segments(
            [
                (
                    0,
                    [
                        _otio(50.0, 52.0, "b"),
                        _otio(10.0, 12.0, "a"),
                    ],
                )
            ]
        )
        assert [s["text"] for s in merged] == ["a", "b"]

    def test_a_rate_other_than_one_is_divided_out(self) -> None:
        """OTIO carries a timebase; 1500 at rate 1000 is 1.5 s, not 1500 s."""
        merged = concat_segments(
            [
                (
                    0,
                    [
                        {
                            "timeRange": {
                                "startTime": {"value": 3000, "rate": 1000},
                                "duration": {"value": 500, "rate": 1000},
                            },
                            "text": "second",
                        },
                        {
                            "timeRange": {
                                "startTime": {"value": 1500, "rate": 1000},
                                "duration": {"value": 500, "rate": 1000},
                            },
                            "text": "first",
                        },
                    ],
                )
            ]
        )
        assert [s["text"] for s in merged] == ["first", "second"]

    def test_accepts_the_snake_case_segment_plane_form(self) -> None:
        merged = concat_segments(
            [
                (
                    0,
                    [
                        {
                            "time_range": {
                                "start_time": {"value": 9.0, "rate": 1},
                                "duration": {"value": 1.0, "rate": 1},
                            },
                            "text": "b",
                        },
                        {
                            "time_range": {
                                "start_time": {"value": 2.0, "rate": 1},
                                "duration": {"value": 1.0, "rate": 1},
                            },
                            "text": "a",
                        },
                    ],
                )
            ]
        )
        assert [s["text"] for s in merged] == ["a", "b"]

    def test_does_not_deduplicate_an_overlap(self) -> None:
        """Dropping one reading would also drop a genuine repetition; the downstream
        collect node already merges cues closer than a threshold."""
        merged = concat_segments(
            [(0, [{"start": 10.0, "text": "hello"}]), (1, [{"start": 10.0, "text": "hello"}])]
        )
        assert len(merged) == 2

    def test_empty_windows_contribute_nothing(self) -> None:
        assert concat_segments([(0, []), (1, [])]) == []

    def test_a_cue_with_an_unreadable_start_sorts_first_rather_than_raising(self) -> None:
        """A malformed cue must not lose the whole window's transcript."""
        merged = concat_segments(
            [(0, [{"start": "?", "text": "bad"}, {"start": 5.0, "text": "ok"}])]
        )
        assert [s["text"] for s in merged] == ["bad", "ok"]


class TestAwaitJobsIsConcurrentNotSequential:
    """The property the whole fan-out rests on.

    The jobs are all queued before any wait, so they decode in parallel in separate model
    Lambdas. Waiting on them TOGETHER costs the slowest window; waiting on them one after
    another would cost the sum, which is how a four-window asset turns 1600 s of decode into
    a timeout against an 870 s ceiling. These tests pin the behaviour rather than the
    implementation, so a refactor back to sequential waiting fails here.
    """

    def test_four_windows_finishing_together_cost_one_windows_wait(self) -> None:
        """All four complete on the same poll: the elapsed time is one window's, not four."""
        remaining = {f"j-{i}": 3 for i in range(4)}

        def fetch(job_id: str) -> dict[str, object]:
            remaining[job_id] -= 1
            return {"status": "succeeded" if remaining[job_id] <= 0 else "processing"}

        clock = _Clock()
        results = await_jobs(
            list(remaining),
            fetch,
            sleep=clock.sleep,
            now=clock.now,
            poll_interval_seconds=10.0,
        )
        assert len(results) == 4
        # Three polls, so two sleeps of 10 s — NOT 4 x 20 s.
        assert clock.t - 1000.0 == 20.0

    def test_a_fast_window_is_not_re_polled_after_it_finishes(self) -> None:
        """Otherwise the poll cost grows with window count for no benefit."""
        fetches: dict[str, int] = {"j-slow": 0, "j-fast": 0}

        def fetch(job_id: str) -> dict[str, object]:
            fetches[job_id] += 1
            if job_id == "j-fast":
                return {"status": "succeeded"}
            return {"status": "succeeded" if fetches[job_id] >= 4 else "processing"}

        clock = _Clock()
        await_jobs(["j-slow", "j-fast"], fetch, sleep=clock.sleep, now=clock.now)
        assert fetches["j-fast"] == 1
        assert fetches["j-slow"] == 4

    def test_the_slowest_window_sets_the_elapsed_time(self) -> None:
        counts = {"j-slow": 0, "j-quick": 0}

        def fetch(job_id: str) -> dict[str, object]:
            counts[job_id] += 1
            limit = 5 if job_id == "j-slow" else 1
            return {"status": "succeeded" if counts[job_id] >= limit else "processing"}

        clock = _Clock()
        results = await_jobs(
            ["j-quick", "j-slow"],
            fetch,
            sleep=clock.sleep,
            now=clock.now,
            poll_interval_seconds=10.0,
        )
        assert results["j-slow"]["waited_seconds"] == 40.0
        assert results["j-quick"]["waited_seconds"] == 0.0

    def test_one_failed_window_fails_the_whole_wait_immediately(self) -> None:
        """A partial transcript is a hole in the middle of the asset, not a lesser answer."""

        def fetch(job_id: str) -> dict[str, object]:
            if job_id == "j-2":
                return {"status": "failed", "error": "Runtime.OutOfMemory"}
            return {"status": "processing"}

        clock = _Clock()
        with pytest.raises(JobFailed, match="j-2.*Runtime.OutOfMemory"):
            await_jobs(["j-1", "j-2", "j-3"], fetch, sleep=clock.sleep, now=clock.now)
        assert clock.t == 1000.0, "must not have slept before failing"

    def test_a_timeout_names_how_many_are_outstanding_and_their_statuses(self) -> None:
        counts = {"j-1": 0}

        def fetch(job_id: str) -> dict[str, object]:
            if job_id == "j-done":
                return {"status": "succeeded"}
            return {"status": "queued"}

        clock = _Clock()
        with pytest.raises(JobTimedOut) as caught:
            await_jobs(
                ["j-done", "j-1", "j-2"],
                fetch,
                sleep=clock.sleep,
                now=clock.now,
                max_wait_seconds=25.0,
                poll_interval_seconds=10.0,
            )
        message = str(caught.value)
        assert "2 of 3 job(s)" in message
        assert "j-1='queued'" in message and "j-2='queued'" in message
        assert "j-done" not in message, "a finished window is not outstanding"
        assert counts["j-1"] == 0  # untouched local, kept to show the fetch is by id

    def test_duplicate_job_ids_are_polled_once(self) -> None:
        """Two windows cannot share a job id, but a caller bug must not double the polls."""
        seen: list[str] = []

        def fetch(job_id: str) -> dict[str, object]:
            seen.append(job_id)
            return {"status": "succeeded"}

        clock = _Clock()
        results = await_jobs(["j-1", "j-1"], fetch, sleep=clock.sleep, now=clock.now)
        assert seen == ["j-1"] and len(results) == 1

    def test_an_empty_list_is_refused(self) -> None:
        with pytest.raises(DecodeError, match="no job ids"):
            await_jobs([], lambda _: {}, sleep=lambda _: None, now=lambda: 0.0)

    def test_a_blank_id_among_valid_ones_is_refused_before_any_fetch(self) -> None:
        def explode(_: str) -> dict[str, object]:
            raise AssertionError("must not fetch when an id is blank")

        with pytest.raises(DecodeError, match="no job id"):
            await_jobs(["j-1", ""], explode, sleep=lambda _: None, now=lambda: 0.0)


class TestTheContentCeilingScalesWithTheBeam:
    """A wider beam means a smaller window, and the ceiling has to know that.

    Beam search runs one decoder forward pass per beam per token, and the decoder dominates a
    long decode — so 700 s of speech that fits a 900 s wall at width 1 needs about 1569 s at
    width 2. Applying the beam-1 figure to a beam-2 request would let a window through to
    exactly the timeout the ceiling exists to convert into a message.

    This matters right now rather than hypothetically: m2cv6 runs `beam_size: 2`, so the
    parity configuration is the one that halves the budget.
    """

    def test_width_one_is_the_measured_figure(self) -> None:
        assert max_content_seconds(1) == DEFAULT_MAX_CONTENT_SECONDS == 700.0

    def test_the_models_own_default_is_treated_as_one_not_as_free(self) -> None:
        assert max_content_seconds(None) == 700.0
        assert max_content_seconds(0) == 700.0

    def test_m2cv6s_width_of_two_halves_the_budget(self) -> None:
        assert max_content_seconds(2) == 350.0

    @pytest.mark.parametrize("beam", [1, 2, 3, 4, 5])
    def test_every_permitted_width_still_fits_the_wall(self, beam: int) -> None:
        """The whole point of the derivation, checked across the accepted range."""
        predicted = max_content_seconds(beam) * DEFAULT_REAL_TIME_FACTOR * beam
        assert predicted < 900.0, (
            f"beam {beam} allows {max_content_seconds(beam):.0f}s of speech, which is "
            f"{predicted:.0f}s of decode against a 900s Lambda"
        )

    def test_it_is_monotonically_decreasing(self) -> None:
        budgets = [max_content_seconds(b) for b in (1, 2, 3, 4, 5)]
        assert budgets == sorted(budgets, reverse=True)

    def test_a_negative_width_does_not_produce_a_negative_budget(self) -> None:
        """Bounds validation lives in the handler; this must not return nonsense meanwhile."""
        assert max_content_seconds(-3) == 700.0


class TestClassifyingAFailure:
    """Which reasons are worth another attempt, and where the reason is read from."""

    SKEW = (
        "Invoking the inference function for 'internal/whisper-large-v3-turbo-onnx' failed: "
        "Signature not yet current: 20260908T080646Z is still later than 20260908T080629Z "
        "(20260908T080129Z + 5 min.)"
    )

    def test_the_observed_signature_skew_is_transient(self) -> None:
        assert is_transient_failure(self.SKEW) is True

    @pytest.mark.parametrize(
        "reason",
        [
            "Signature expired: 20260908T080646Z is now earlier than ...",
            "RequestTimeTooSkewed: The difference between the request time and the current time",
            "InvalidSignatureException",
            "Rate exceeded",
            "TooManyRequestsException",
            "The request was throttled",
            "Service Unavailable",
            "connection reset by peer",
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
            "2643 frames cannot hold 7028 target tokens",
            "audioUri must be an s3:// URI",
            "no error detail on the job record",
            "",
        ],
    )
    def test_everything_about_the_work_itself_is_permanent(self, reason: str) -> None:
        """Retrying these turns one clear error into several identical ones."""
        assert is_transient_failure(reason) is False

    def test_a_task_timeout_is_deliberately_not_transient(self) -> None:
        """It is the symptom the content ceiling exists to prevent, and it WILL recur.

        Retrying it would spend another 900 s of model time to reach the same answer, which is
        the opposite of what the refusal is for.
        """
        assert is_transient_failure("Task timed out after 900.00 seconds") is False


class TestWhereTheFailureReasonIsRead:
    """``result.error.message`` — where the Models Service actually puts it.

    ``collect-job.renderJob`` returns a failed job as ``result: {error: {code, message}}``.
    Reading only the top level reported "no error detail on the job record" for a failure that
    named its own cause precisely, which cost a diagnosis and made a classifiable fault look
    unclassifiable.
    """

    def _fail(self, job: dict) -> str:
        clock = _Clock()
        try:
            await_jobs(["j-1"], lambda _: job, sleep=clock.sleep, now=clock.now)
        except JobFailed as exc:
            return exc.detail
        raise AssertionError("expected JobFailed")

    def test_it_reads_the_nested_message(self) -> None:
        detail = self._fail(
            {"status": "failed", "result": {"error": {"code": "INTERNAL_ERROR", "message": "boom"}}}
        )
        assert detail == "boom"

    def test_it_falls_back_to_the_nested_code(self) -> None:
        detail = self._fail({"status": "failed", "result": {"error": {"code": "THROTTLED"}}})
        assert detail == "THROTTLED"

    def test_it_reads_a_plain_string_error(self) -> None:
        assert self._fail({"status": "failed", "result": {"error": "plain"}}) == "plain"

    def test_it_still_reads_a_top_level_error(self) -> None:
        assert self._fail({"status": "failed", "error": "top level"}) == "top level"

    def test_it_reads_through_the_api_envelope(self) -> None:
        detail = self._fail(
            {"data": {"status": "failed", "result": {"error": {"message": "under data"}}}}
        )
        assert detail == "under data"

    def test_the_job_id_is_carried_so_the_caller_knows_which_window(self) -> None:
        clock = _Clock()
        with pytest.raises(JobFailed) as caught:
            await_jobs(
                ["j-a", "j-b"],
                lambda jid: (
                    {"status": "failed", "result": {"error": {"message": "x"}}}
                    if jid == "j-b"
                    else {"status": "processing"}
                ),
                sleep=clock.sleep,
                now=clock.now,
            )
        assert caught.value.job_id == "j-b"

    def test_an_absent_reason_says_so_rather_than_inventing_one(self) -> None:
        assert self._fail({"status": "failed"}) == "no error detail on the job record"
