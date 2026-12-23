"""A watched source: its ref, its liveness and its wire shape (connectors.domain.sources)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from connectors.domain.sources import (
    MAX_SOURCE_REF_LENGTH,
    SourceRefInvalid,
    liveness,
    normalize_source_ref,
    source_health,
    source_sk,
    source_wire,
    state_sk,
)

NOW = datetime(2026, 10, 23, 12, 0, 0, tzinfo=UTC)
SOURCE_ID = "0b9a6c1e-5d4f-4c33-9a3e-8a1f2b3c4d5e"


def _iso(delta_seconds: float) -> str:
    return (NOW - timedelta(seconds=delta_seconds)).isoformat().replace("+00:00", "Z")


class TestSourceRef:
    def test_a_ref_is_stored_lower_case(self) -> None:
        assert normalize_source_ref(SOURCE_ID.upper()) == SOURCE_ID

    @pytest.mark.parametrize("ref", ["a", "a.b_c~d-e", "x" * MAX_SOURCE_REF_LENGTH])
    def test_url_safe_refs_are_accepted(self, ref) -> None:
        assert normalize_source_ref(ref) == ref

    @pytest.mark.parametrize(
        "ref", ["", "   ", None, 7, "a/b", "a b", "a%2Fb", "é", "x" * (MAX_SOURCE_REF_LENGTH + 1)]
    )
    def test_anything_else_is_refused(self, ref) -> None:
        with pytest.raises(SourceRefInvalid):
            normalize_source_ref(ref)

    def test_the_row_keys(self) -> None:
        assert source_sk("abc") == "SOURCE#abc"
        assert state_sk("abc") == "SOURCESTATE#abc"


class TestLiveness:
    def test_no_state_or_no_media_has_no_liveness(self) -> None:
        assert liveness(None, now=NOW) is None
        assert liveness({"observed_at": _iso(5), "head": None}, now=NOW) is None

    def test_an_end_is_complete(self) -> None:
        assert liveness({"head": "10", "end": "10"}, now=NOW) == "complete"

    def test_recent_growth_is_live(self) -> None:
        assert liveness({"head": "10", "segments_updated": _iso(30)}, now=NOW) == "live"

    def test_a_long_tick_interval_is_not_stalled_between_checks(self) -> None:
        row = {"head": "10", "segments_updated": _iso(599), "report_interval": "300"}
        assert liveness(row, now=NOW) == "live"
        assert liveness({**row, "segments_updated": _iso(600)}, now=NOW) == "stalled"

    def test_no_growth_for_the_floor_is_stalled(self) -> None:
        assert liveness({"head": "10", "segments_updated": _iso(60)}, now=NOW) == "stalled"

    def test_long_segments_raise_the_threshold(self) -> None:
        state = {"head": "10", "segments_updated": _iso(90), "segment_duration": Decimal("40")}
        assert liveness(state, now=NOW) == "live"
        state["segments_updated"] = _iso(120)
        assert liveness(state, now=NOW) == "stalled"

    def test_without_segments_updated_the_observation_time_is_used(self) -> None:
        assert liveness({"head": "10", "observed_at": _iso(600)}, now=NOW) == "stalled"
        assert liveness({"head": "10"}, now=NOW) == "live"


class TestWire:
    SOURCE = {
        "SK": f"SOURCE#{SOURCE_ID}",
        "source_ref": SOURCE_ID,
        "label": "Studio 1",
        "status": "watching",
        "added_at": "2026-10-23T10:00:00+00:00",
        "added_by": "user-1",
    }

    def test_before_the_first_observation_only_the_watch_is_served(self) -> None:
        assert source_wire(self.SOURCE, None, now=NOW) == {
            "sourceRef": SOURCE_ID,
            "label": "Studio 1",
            "status": "watching",
            "addedAt": "2026-10-23T10:00:00+00:00",
            "addedBy": "user-1",
        }

    def test_an_observed_source_carries_its_state(self) -> None:
        state = {
            "asset_id": "asset-1",
            "flow_id": "flow-1",
            "start": "1761200000000000000",
            "head": "1761203600000000000",
            "end": None,
            "segments_updated": _iso(10),
            "observed_at": _iso(5),
            "error": None,
        }
        wire = source_wire(self.SOURCE, state, now=NOW)
        assert wire["assetId"] == "asset-1"
        assert wire["start"] == "1761200000000000000"
        assert wire["head"] == "1761203600000000000"
        assert "end" not in wire
        assert wire["liveness"] == "live"
        assert wire["observedAt"] == state["observed_at"]
        assert wire["error"] is None
        assert "flowId" not in wire

    def test_available_from_is_served_only_when_the_worker_reports_it(self) -> None:
        state = {"start": "1761200000000000000", "head": "1761203600000000000"}
        assert "availableFrom" not in source_wire(self.SOURCE, state, now=NOW)
        wire = source_wire(
            self.SOURCE,
            {**state, "available_from": Decimal("1761201800000000000")},
            now=NOW,
        )
        assert wire["availableFrom"] == "1761201800000000000"

    def test_an_error_is_its_code_and_message(self) -> None:
        state = {"observed_at": _iso(5), "error": {"code": "STORE_UNAVAILABLE", "message": "x"}}
        wire = source_wire(self.SOURCE, state, now=NOW)
        assert wire["error"] == {"code": "STORE_UNAVAILABLE", "message": "x"}
        assert "liveness" not in wire

    def test_the_ref_falls_back_to_the_sort_key(self) -> None:
        assert source_wire({"SK": "SOURCE#abc"}, None, now=NOW) == {"sourceRef": "abc"}

    def test_decimal_positions_are_decimal_strings(self) -> None:
        wire = source_wire(
            self.SOURCE, {"head": Decimal("1761203600000000000"), "end": "5"}, now=NOW
        )
        assert wire["head"] == "1761203600000000000"
        assert wire["liveness"] == "complete"

    def test_an_observed_source_carries_its_stats(self) -> None:
        head_wall = NOW.timestamp() - 4.7
        state = {
            # The media clock is TAI: 37 s ahead of the wall clock.
            "head": str(int((head_wall + 37) * 1e9)),
            "end": None,
            "clock": "epoch_tai",
            "segments_updated": _iso(5),
            "observed_at": _iso(1),
            "succeeded_at": _iso(1),
            "failure_count": Decimal("0"),
            "derived_until": "1761206400000000000",
            "analysed_until": Decimal("1761203580000000000"),
        }
        wire = source_wire(self.SOURCE, state, now=NOW)
        assert wire["headLagSeconds"] == pytest.approx(4.7, abs=0.01)
        assert wire["storeAgeSeconds"] == 5.0
        assert wire["succeededAt"] == state["succeeded_at"]
        assert wire["failureCount"] == 0
        # How far derived assets and analysis reached is read from the source asset now
        # (derivedRanges, mediaTimeline.windowCursor), never from a worker's row.
        assert not {"derivedUntil", "analysedUntil", "writeSince", "writingCuts"} & set(wire)

    def test_the_clock_is_served_and_the_lag_is_read_in_it(self) -> None:
        """The connector's store-clock settings, as its worker stamps them on the row: the
        TAMS pipelines' nodes cut the hours and write the timeline's clock from this."""
        head_wall = NOW.timestamp() - 4.7
        base = {"end": None, "segments_updated": _iso(5)}
        tai = source_wire(
            self.SOURCE,
            {**base, "clock": "epoch_tai", "head": str(int((head_wall + 37) * 1e9))},
            now=NOW,
        )
        assert tai["clock"] == {"kind": "epoch_tai"}
        # A UTC store: the same head with no 37 s taken off.
        utc = source_wire(
            self.SOURCE,
            {
                **base,
                "clock": "epoch_utc",
                "clock_offset_seconds": Decimal("0"),
                "head": str(int(head_wall * 1e9)),
            },
            now=NOW,
        )
        assert utc["clock"] == {"kind": "epoch_utc"}
        assert utc["headLagSeconds"] == pytest.approx(4.7, abs=0.01)
        # A declared offset travels with the clock and moves the lag by as much.
        offset = source_wire(
            self.SOURCE,
            {
                **base,
                "clock": "epoch_utc",
                "clock_offset_seconds": Decimal("-9"),
                "head": str(int(head_wall * 1e9)),
            },
            now=NOW,
        )
        assert offset["clock"] == {"kind": "epoch_utc", "offsetSeconds": -9.0}
        assert offset["headLagSeconds"] == pytest.approx(13.7, abs=0.01)

    def test_write_since_and_the_playing_rendition_are_served(self) -> None:
        state = {
            "head": "1761203600000000000",
            "write_since": Decimal("1761200060000000000"),
            "writing_cuts": ["derived-2", "derived-3"],
            "playing_external_id": "087bd52b-0000-4000-8000-000000000002",
            "playing_flow_ids": ["087bd52b-0000-4000-8000-000000000002"],
        }
        wire = source_wire(self.SOURCE, state, now=NOW)
        assert wire["writeSince"] == "1761200060000000000"
        assert wire["playingExternalId"] == "087bd52b-0000-4000-8000-000000000002"
        assert wire["playingFlowIds"] == ["087bd52b-0000-4000-8000-000000000002"]
        assert "writingCuts" not in wire
        # Switched off: write_since is cleared.
        off = source_wire(self.SOURCE, {**state, "write_since": None}, now=NOW)
        assert "writeSince" not in off

    def test_a_complete_source_or_an_unknown_clock_has_no_lag(self) -> None:
        complete = {"head": "1761203600000000000", "end": "1761203600000000000"}
        assert "headLagSeconds" not in source_wire(
            self.SOURCE, {**complete, "clock": "epoch_tai"}, now=NOW
        )
        # A row from a worker that does not record its clock (TAMS 1.0.0).
        older = {"head": "1761203600000000000", "failure_count": None}
        wire = source_wire(self.SOURCE, older, now=NOW)
        assert not {"headLagSeconds", "failureCount", "succeededAt", "analysedUntil"} & set(wire)


def _state(age_seconds: float, *, error: str | None = None, interval: str = "60") -> dict:
    return {
        "head": "10",
        "observed_at": _iso(age_seconds),
        "report_interval": interval,
        "error": {"code": error, "message": "m"} if error else None,
    }


def _rows(*states):
    return [({"source_ref": f"s{i}"}, state) for i, state in enumerate(states)]


class TestSourceHealth:
    def test_no_observation_yet_is_not_reported(self) -> None:
        health = source_health(_rows(None, None), now=NOW)
        assert health.reported is False
        assert health.issues == ()
        assert health.last_observed_at is None

    def test_no_sources_is_not_reported(self) -> None:
        assert source_health([], now=NOW).reported is False

    def test_fresh_clean_observations_raise_nothing_and_report_the_newest(self) -> None:
        health = source_health(_rows(_state(20), _state(5), None), now=NOW)
        assert health.reported is True
        assert health.issues == ()
        assert health.last_observed_at == _iso(5)

    def test_a_failing_source_is_degraded_with_its_code(self) -> None:
        health = source_health(_rows(_state(5, error="STORE_UNAVAILABLE"), _state(5)), now=NOW)
        (issue,) = health.issues
        assert issue.type == "source_observation_failed"
        assert issue.band.value == "degraded"
        assert "1 source of 2" in issue.message
        assert "STORE_UNAVAILABLE" in issue.message

    def test_auth_refused_on_every_source_is_an_error(self) -> None:
        health = source_health(
            _rows(_state(5, error="STORE_AUTH_FAILED"), _state(5, error="STORE_AUTH_FAILED")),
            now=NOW,
        )
        (issue,) = health.issues
        assert issue.type == "store_auth_failed"
        assert issue.band.value == "error"

    def test_auth_refused_on_some_sources_is_a_failing_source(self) -> None:
        health = source_health(
            _rows(_state(5, error="STORE_AUTH_FAILED"), _state(5)),
            now=NOW,
        )
        assert [issue.type for issue in health.issues] == ["source_observation_failed"]

    def test_an_observation_older_than_three_ticks_is_a_stalled_worker(self) -> None:
        health = source_health(_rows(_state(181), _state(5)), now=NOW)
        (issue,) = health.issues
        assert issue.type == "observation_stalled"
        assert issue.band.value == "error"
        assert "181s" in issue.message

    def test_the_stalled_floor_is_three_minutes(self) -> None:
        assert source_health(_rows(_state(179, interval="10")), now=NOW).issues == ()

    def test_a_long_tick_interval_is_not_stalled_between_ticks(self) -> None:
        assert source_health(_rows(_state(899, interval="300")), now=NOW).issues == ()
        (issue,) = source_health(_rows(_state(901, interval="300")), now=NOW).issues
        assert issue.type == "observation_stalled"
