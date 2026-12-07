"""Media timeline merge rules and liveness (live-source-connector design, "Media timeline")."""

from __future__ import annotations

import pytest
from domain.media_timeline import (
    COMPLETE,
    LIVE,
    STALLED,
    MediaTimelineConflict,
    MediaTimelineInvalid,
    Observation,
    live_source_fields,
    liveness,
    merge_media_timeline,
    stall_after_seconds,
    timeline_wire,
)

T0 = "2026-10-23T10:00:00Z"
T1 = "2026-10-23T10:01:00Z"

S = 1_761_200_000_000_000_000
SEC = 1_000_000_000


def ns(offset_seconds: int) -> str:
    return str(S + offset_seconds * SEC)


def obs(start=0, head=60, end=None, seg=6.0) -> Observation:
    return Observation(
        start=ns(start),
        head=ns(head),
        end=None if end is None else ns(end),
        segment_duration=seg,
    )


def first(o: Observation) -> dict:
    merged, changed = merge_media_timeline(None, o, now_iso=T0)
    assert changed
    return merged


# --- first write -------------------------------------------------------------


def test_first_write_stores_the_observation_and_stamps_head_updated_at():
    merged = first(obs(0, 60))
    assert merged == {
        "start": ns(0),
        "head": ns(60),
        "end": None,
        "head_updated_at": T0,
        "segment_duration": 6.0,
        "report_interval": None,
        "window_seconds": None,
        "clock": None,
        "stall_after_seconds": None,
        "window_cursor": None,
        "source_windowed": False,
        "available_from": None,
        "announced_state": "open",
    }


def test_a_finished_source_is_complete_on_its_first_observation():
    merged = first(obs(0, 60, end=60))
    assert merged["end"] == ns(60)
    assert merged["announced_state"] == "complete"


def test_an_unchanged_observation_past_the_threshold_is_a_change_to_stalled():
    """The stored announced state follows the clock, so the merge reports a change
    the route must write and announce — on an observation that moved nothing."""
    merged = first(obs(0, 60))
    later = "2026-10-23T10:01:30Z"  # 90 s after T0; seg 6 s -> threshold 60 s
    again, changed = merge_media_timeline(merged, obs(0, 60), now_iso=later)
    assert changed and again["announced_state"] == "stalled"
    # staying stalled is not a change
    later2 = "2026-10-23T10:02:30Z"
    again2, changed2 = merge_media_timeline(again, obs(0, 60), now_iso=later2)
    assert not changed2 and again2["announced_state"] == "stalled"
    # a connector threshold wider than the default keeps it open
    wide = Observation(start=ns(0), head=ns(60), stall_after_seconds=600)
    kept, changed3 = merge_media_timeline(merged, wide, now_iso=later)
    assert kept["announced_state"] == "open" and kept["stall_after_seconds"] == 600
    assert changed3  # the stored threshold changed


# --- start / head ------------------------------------------------------------


def test_head_advance_stamps_head_updated_at():
    merged, changed = merge_media_timeline(first(obs(0, 60)), obs(0, 120), now_iso=T1)
    assert changed
    assert merged["head"] == ns(120)
    assert merged["head_updated_at"] == T1


def test_same_observation_is_unchanged_and_keeps_head_updated_at():
    current = first(obs(0, 60))
    merged, changed = merge_media_timeline(current, obs(0, 60), now_iso=T1)
    assert not changed
    assert merged["head_updated_at"] == T0


def test_start_may_move_earlier_without_touching_head_updated_at():
    merged, changed = merge_media_timeline(first(obs(10, 60)), obs(0, 60), now_iso=T1)
    assert changed
    assert merged["start"] == ns(0)
    assert merged["head_updated_at"] == T0


def test_start_moving_later_is_a_conflict():
    with pytest.raises(MediaTimelineConflict) as exc:
        merge_media_timeline(first(obs(0, 60)), obs(10, 70), now_iso=T1)
    assert exc.value.code == "MEDIA_TIMELINE_CONFLICT"


def test_head_moving_back_is_a_conflict():
    with pytest.raises(MediaTimelineConflict):
        merge_media_timeline(first(obs(0, 120)), obs(0, 60), now_iso=T1)


def test_segment_duration_is_stored_and_kept_when_omitted():
    current = first(obs(0, 60, seg=2.0))
    assert current["segment_duration"] == 2.0
    merged, _ = merge_media_timeline(current, obs(0, 66, seg=None), now_iso=T1)
    assert merged["segment_duration"] == 2.0
    merged, _ = merge_media_timeline(merged, obs(0, 72, seg=4.0), now_iso=T1)
    assert merged["segment_duration"] == 4.0


# --- complete / reopen ---------------------------------------------------------


def test_setting_end_completes_the_timeline():
    merged, changed = merge_media_timeline(first(obs(0, 60)), obs(0, 60, end=60), now_iso=T1)
    assert changed
    assert merged["end"] == ns(60)
    # head did not advance: the stamp is untouched
    assert merged["head_updated_at"] == T0


def test_repeating_the_completed_observation_is_idempotent():
    complete = first(obs(0, 60, end=60))
    _, changed = merge_media_timeline(complete, obs(0, 60, end=60), now_iso=T1)
    assert not changed


def test_reopen_is_accepted_when_head_advances_past_the_previous_end():
    complete = first(obs(0, 60, end=60))
    merged, changed = merge_media_timeline(complete, obs(0, 66), now_iso=T1)
    assert changed
    assert merged["end"] is None
    assert merged["head"] == ns(66)
    assert merged["head_updated_at"] == T1


def test_reopen_without_head_past_the_end_is_a_conflict():
    complete = first(obs(0, 60, end=60))
    with pytest.raises(MediaTimelineConflict):
        merge_media_timeline(complete, obs(0, 60), now_iso=T1)


def test_reopen_when_end_is_below_head_needs_head_past_that_end_and_not_back():
    complete = first(obs(0, 120, end=60))
    # head past end but behind the stored head: still a regression
    with pytest.raises(MediaTimelineConflict):
        merge_media_timeline(complete, obs(0, 90), now_iso=T1)
    merged, _ = merge_media_timeline(complete, obs(0, 120), now_iso=T1)
    assert merged["end"] is None


def test_ending_earlier_while_complete_is_a_conflict():
    complete = first(obs(0, 120, end=120))
    with pytest.raises(MediaTimelineConflict):
        merge_media_timeline(complete, obs(0, 120, end=60), now_iso=T1)


def test_media_past_the_end_that_finished_again_moves_the_end_later():
    """Grew and finished between two observations: a reopen and a completion in one write."""
    complete = first(obs(0, 60, end=60))
    merged, changed = merge_media_timeline(complete, obs(0, 120, end=120), now_iso=T1)
    assert changed
    assert (merged["head"], merged["end"]) == (ns(120), ns(120))
    assert merged["head_updated_at"] == T1


def test_end_moves_only_onto_media_past_the_stored_head():
    complete = first(obs(0, 120, end=60))
    with pytest.raises(MediaTimelineConflict):
        merge_media_timeline(complete, obs(0, 120, end=90), now_iso=T1)
    merged, _ = merge_media_timeline(complete, obs(0, 150, end=150), now_iso=T1)
    assert merged["end"] == ns(150)


def test_complete_then_reopen_then_complete_again():
    t = first(obs(0, 60, end=60))
    t, _ = merge_media_timeline(t, obs(0, 90), now_iso=T1)
    t, changed = merge_media_timeline(t, obs(0, 90, end=90), now_iso=T1)
    assert changed
    assert t["end"] == ns(90)


# --- invalid observations --------------------------------------------------------


@pytest.mark.parametrize(
    ("observation", "message"),
    [
        (Observation(start=ns(10), head=ns(0)), "head precedes start"),
        (Observation(start=ns(0), head=ns(60), end=ns(61)), "end must lie"),
        (Observation(start=ns(10), head=ns(60), end=ns(5)), "end must lie"),
        (Observation(start="1.5", head=ns(60)), "decimal string"),
        (Observation(start="-1", head=ns(60)), "decimal string"),
        (Observation(start=ns(0), head=ns(60), segment_duration=0), "positive"),
    ],
)
def test_inconsistent_observations_are_invalid(observation, message):
    with pytest.raises(MediaTimelineInvalid, match=message):
        merge_media_timeline(None, observation, now_iso=T0)


# --- liveness ----------------------------------------------------------------------


def _stored(head_updated_at: str, *, end=None, seg=6.0) -> dict:
    return {
        "start": ns(0),
        "head": ns(60),
        "end": end,
        "head_updated_at": head_updated_at,
        "segment_duration": seg,
    }


def test_stall_threshold_is_max_of_60s_and_three_segments():
    assert stall_after_seconds(None) == 60
    assert stall_after_seconds(6.0) == 60
    assert stall_after_seconds(30.0) == 90


def test_stall_threshold_covers_two_of_the_writers_report_intervals():
    assert stall_after_seconds(6.0, 60.0) == 120
    assert stall_after_seconds(6.0, 300.0) == 600
    assert stall_after_seconds(60.0, 30.0) == 180  # segments dominate


def test_a_five_minute_poller_is_live_between_its_reports():
    t = dict(_stored("2026-10-23T10:00:00Z"), report_interval=300.0)
    assert liveness(t, now_iso="2026-10-23T10:09:00Z") == LIVE
    assert liveness(t, now_iso="2026-10-23T10:10:01Z") == STALLED


def test_report_interval_is_stored_and_kept_when_omitted():
    stored = first(
        Observation(start=ns(0), head=ns(60), segment_duration=6.0, report_interval=300.0)
    )
    assert stored["report_interval"] == 300.0
    merged, _ = merge_media_timeline(stored, obs(0, 66), now_iso=T1)
    assert merged["report_interval"] == 300.0
    merged, _ = merge_media_timeline(
        stored,
        Observation(start=ns(0), head=ns(66), segment_duration=6.0, report_interval=60.0),
        now_iso=T1,
    )
    assert merged["report_interval"] == 60.0


def test_liveness_complete_when_end_set():
    assert liveness(_stored(T0, end=ns(60)), now_iso="2030-01-01T00:00:00Z") == COMPLETE


def test_liveness_live_within_threshold_and_stalled_after():
    assert liveness(_stored("2026-10-23T10:00:00Z"), now_iso="2026-10-23T10:01:00Z") == LIVE
    assert liveness(_stored("2026-10-23T10:00:00Z"), now_iso="2026-10-23T10:01:01Z") == STALLED
    # 3 x 30 s segments = 90 s
    t = _stored("2026-10-23T10:00:00Z", seg=30.0)
    assert liveness(t, now_iso="2026-10-23T10:01:20Z") == LIVE
    assert liveness(t, now_iso="2026-10-23T10:01:31Z") == STALLED


def test_wire_shape_is_camel_case_with_explicit_null_end():
    wire = timeline_wire(_stored(T0), now_iso=T0)
    assert wire == {
        "start": ns(0),
        "head": ns(60),
        "end": None,
        "headUpdatedAt": T0,
        "availableFrom": ns(0),
        "segmentDuration": 6.0,
        "windowSeconds": 60,
        "clock": None,
        "windowCursor": None,
        "liveness": LIVE,
    }
    assert timeline_wire(None, now_iso=T0) is None


def test_wire_serves_the_window_cursor():
    stored = {**_stored(T0), "window_cursor": 1761400800000000000}
    assert timeline_wire(stored, now_iso=T0)["windowCursor"] == "1761400800000000000"


def test_wire_reads_dynamodb_decimals():
    from decimal import Decimal

    stored = {**_stored(T0), "segment_duration": Decimal("6.0")}
    stored.pop("end")  # DynamoDB drops the null
    wire = timeline_wire(stored, now_iso=T0)
    assert wire["segmentDuration"] == 6.0
    assert wire["end"] is None


def test_live_source_fields_absent_for_an_ordinary_asset():
    assert live_source_fields({"asset_id": "a"}, now_iso=T0) == {}
    fields = live_source_fields(
        {"asset_id": "a", "source_ref": "src", "media_timeline": _stored(T0)}, now_iso=T0
    )
    assert fields["sourceRef"] == "src"
    assert fields["mediaTimeline"]["liveness"] == LIVE


# --- available from (only later) --------------------------------------------------------


def avail(start=0, head=60, end=None, available_from=None) -> Observation:
    return Observation(
        start=ns(start),
        head=ns(head),
        end=None if end is None else ns(end),
        segment_duration=6.0,
        available_from=None if available_from is None else ns(available_from),
    )


def test_a_writer_that_never_reports_it_stores_nothing_and_reads_start():
    merged = first(obs(0, 60))
    assert merged["available_from"] is None
    again, changed = merge_media_timeline(merged, obs(0, 60), now_iso=T0)
    assert again["available_from"] is None and not changed
    assert timeline_wire(merged, now_iso=T0)["availableFrom"] == ns(0)


def test_available_from_is_stored_on_the_first_write():
    assert first(avail(0, 60, available_from=20))["available_from"] == ns(20)


def test_available_from_moves_later():
    merged = first(avail(0, 60, available_from=10))
    merged, changed = merge_media_timeline(merged, avail(0, 66, available_from=30), now_iso=T1)
    assert changed and merged["available_from"] == ns(30)
    assert merged["start"] == ns(0)  # start keeps its own rule


def test_a_lower_available_from_is_ignored_not_a_conflict():
    merged = first(avail(0, 60, available_from=30))
    merged, _ = merge_media_timeline(merged, avail(0, 66, available_from=10), now_iso=T1)
    assert merged["available_from"] == ns(30)
    assert merged["head"] == ns(66)  # the head update it carried still lands


def test_an_observation_without_it_keeps_the_stored_value():
    merged = first(avail(0, 60, available_from=30))
    merged, _ = merge_media_timeline(merged, avail(0, 66), now_iso=T1)
    assert merged["available_from"] == ns(30)


def test_available_from_below_start_is_clamped_to_start():
    assert first(avail(10, 60, available_from=0))["available_from"] == ns(10)


def test_available_from_past_head_is_clamped_to_head():
    assert first(avail(0, 60, available_from=90))["available_from"] == ns(60)


def test_available_from_past_end_is_clamped_to_end_once_complete():
    merged = first(avail(0, 60, end=50, available_from=55))
    assert merged["available_from"] == ns(50)
    # Gone from the store: available from its end, which the UI reads as "not in store".
    assert timeline_wire(merged, now_iso=T0)["availableFrom"] == ns(50)


def test_the_wire_carries_the_stored_value():
    merged = first(avail(0, 60, available_from=25))
    assert timeline_wire(merged, now_iso=T0)["availableFrom"] == ns(25)


def test_an_unparsable_available_from_is_invalid():
    with pytest.raises(MediaTimelineInvalid):
        merge_media_timeline(
            None, Observation(start=ns(0), head=ns(60), available_from="1.5"), now_iso=T0
        )
