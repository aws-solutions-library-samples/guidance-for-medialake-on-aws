"""Rollup projection logic.

The arithmetic and the filtering, tested without AWS. What matters here:

- **Only resolved identities aggregate.** An appearance with no ``personId`` is a
  face nobody has identified; counting it would need a grouping key the lane
  deliberately does not carry.
- **Supersession is scoped to the ASSET.** A person appears in many assets and each
  contribution is independent, so replacing "everything this person contributed"
  would delete the other assets' rows. This is the half of "rerun replaces rather
  than doubles" that lives outside the fold, and getting its scope wrong loses data
  rather than duplicating it — a much quieter failure.
- **Only production commits aggregate.** A candidate version is held for review and
  is not what the platform serves.

"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

_entities_src = str(Path(__file__).resolve().parents[2].parent / "src" / "entities")
if _entities_src not in sys.path:
    sys.path.insert(0, _entities_src)

os.environ.setdefault("ENTITIES_DATA_TABLE_NAME", "test-entities-table")

os.environ.setdefault("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")

from workers.rollup import logic  # noqa: E402


def _row(person_id: str | None, start_ms: int, end_ms: int, created_at: str = "") -> dict:
    payload: dict = {"label": "Someone"}
    if person_id is not None:
        payload["personId"] = person_id
    return {
        "segmentId": "s-1",
        "startMs": start_ms,
        "endMs": end_ms,
        "createdAt": created_at,
        "payload": payload,
    }


class TestExtractAppearances:
    def test_keeps_only_rows_naming_a_person(self):
        rows = [_row("e-1", 0, 1000), _row(None, 2000, 3000), _row("e-2", 4000, 5000)]
        appearances = logic.extract_appearances(rows)
        assert [a.person_id for a in appearances] == ["e-1", "e-2"]

    def test_a_redacted_row_stops_contributing(self):
        """Erasure clears ``personId`` in place, so a re-run after an erasure simply
        stops counting that person — which is what makes re-running the rollup after
        an erasure correct rather than merely tolerable."""
        assert logic.extract_appearances([_row(None, 0, 1000)]) == []

    def test_accepts_both_wire_and_storage_key_spellings(self):
        """The API camelCases; the table does not. The worker reads whichever it is
        handed rather than assuming the caller normalised."""
        snake = {
            "start_ms": 0,
            "end_ms": 500,
            "created_at": "2026-01-01T00:00:00Z",
            "payload": {"personId": "e-1"},
        }
        appearances = logic.extract_appearances([snake])
        assert appearances[0].duration_ms == 500
        assert appearances[0].created_at == "2026-01-01T00:00:00Z"

    def test_missing_offsets_are_zero_not_an_error(self):
        appearances = logic.extract_appearances([{"payload": {"personId": "e-1"}}])
        assert appearances[0].duration_ms == 0


class TestDuration:
    def test_zero_duration_is_legal(self):
        """An instantaneous marker is a legal row on this plane."""
        assert logic.extract_appearances([_row("e-1", 1000, 1000)])[0].duration_ms == 0

    def test_negative_duration_clamps_to_zero(self):
        """A malformed row must not SUBTRACT from a person's screen time."""
        assert logic.extract_appearances([_row("e-1", 5000, 1000)])[0].duration_ms == 0


class TestSummarizeByPerson:
    def test_sums_per_person(self):
        appearances = logic.extract_appearances(
            [
                _row("e-1", 0, 1_000, "2026-01-02T00:00:00Z"),
                _row("e-1", 2_000, 2_500, "2026-01-01T00:00:00Z"),
                _row("e-2", 0, 4_000, "2026-01-03T00:00:00Z"),
            ]
        )
        summary = logic.summarize_by_person(appearances, fallback_timestamp="2026-06-01T00:00:00Z")

        assert summary["e-1"]["appearance_count"] == 2
        assert summary["e-1"]["screen_time_ms"] == 1_500
        # Earliest and latest across the person's rows, not the last one seen.
        assert summary["e-1"]["first_seen_at"] == "2026-01-01T00:00:00Z"
        assert summary["e-1"]["last_seen_at"] == "2026-01-02T00:00:00Z"
        assert summary["e-2"]["screen_time_ms"] == 4_000

    def test_rows_without_a_timestamp_use_the_fallback(self):
        """A redacted or migrated row may carry no creation time, and an aggregate
        with a null first-seen is worse than one stamped at fold time."""
        appearances = logic.extract_appearances([_row("e-1", 0, 100)])
        summary = logic.summarize_by_person(appearances, fallback_timestamp="2026-06-01T00:00:00Z")
        assert summary["e-1"]["first_seen_at"] == "2026-06-01T00:00:00Z"

    def test_empty_lane_produces_no_contributions(self):
        """An appearance-only pipeline leaves the tenant partition untouched."""
        assert logic.summarize_by_person([], fallback_timestamp="now") == {}


class TestSupersededRunIds:
    def test_replaces_only_this_asset(self):
        """The scoping rule. A person's other assets must survive a rerun of one."""
        contributions = [
            {"run_id": "r-old", "asset_id": "a-1"},
            {"run_id": "r-other", "asset_id": "a-2"},
        ]
        assert logic.superseded_run_ids(contributions, asset_id="a-1", run_id="r-new") == ["r-old"]

    def test_does_not_supersede_itself(self):
        """A retry of the same run must not delete the row it is about to write."""
        contributions = [{"run_id": "r-1", "asset_id": "a-1"}]
        assert logic.superseded_run_ids(contributions, asset_id="a-1", run_id="r-1") == []

    def test_supersedes_every_prior_run_for_the_asset(self):
        contributions = [
            {"run_id": "r-1", "asset_id": "a-1"},
            {"run_id": "r-2", "asset_id": "a-1"},
        ]
        assert logic.superseded_run_ids(contributions, asset_id="a-1", run_id="r-3") == [
            "r-1",
            "r-2",
        ]

    def test_ignores_rows_with_no_run_id(self):
        contributions = [{"asset_id": "a-1"}, {"run_id": "", "asset_id": "a-1"}]
        assert logic.superseded_run_ids(contributions, asset_id="a-1", run_id="r-1") == []


class TestShouldProcess:
    def _detail(self, **overrides):
        detail = {
            "grain": "segment",
            "namespace": logic.IDENTITY_LANE,
            "alias": "production",
        }
        detail.update(overrides)
        return detail

    def test_accepts_a_production_identity_lane_commit(self):
        assert logic.should_process(self._detail()) is True

    def test_rejects_another_lane(self):
        """The EventBridge rule matches on detail-type and cannot see the namespace,
        so every committed lane in the deployment arrives here."""
        assert logic.should_process(self._detail(namespace="audio.transcript")) is False

    def test_rejects_the_whole_asset_grain(self):
        assert logic.should_process(self._detail(grain="whole")) is False

    def test_rejects_a_candidate_commit(self):
        """Held for review, and not what the platform serves — aggregating it would
        report screen time nobody can see."""
        assert logic.should_process(self._detail(alias="candidate")) is False

    def test_accepts_a_commit_with_no_alias_stated(self):
        """Older/other producers may omit it; the default outcome is production."""
        assert logic.should_process(self._detail(alias=None)) is True


def test_no_global_dimension_exists():
    """The partition key is already ``TENANT#{tenant_id}``, so a cross-tenant
    aggregate is unrepresentable. A dimension named ``global`` would be an
    invitation for somebody to try."""
    assert logic.DIMENSION_TENANT == "tenant"
    assert not hasattr(logic, "DIMENSION_GLOBAL")


class TestMeasuredScreenTime:
    """A face-pipeline lane row spans a cluster's first to last frame; its payload
    carries the measured screen time. The measurement is the screen time."""

    @staticmethod
    def _cluster_row(start_ms: int, end_ms: int, screen_time_ms) -> dict:
        row = _row("e-1", start_ms, end_ms)
        row["payload"]["screenTimeMs"] = screen_time_ms
        return row

    def test_the_payload_measurement_beats_the_span(self):
        """Live: span 14 s, measured 4 s."""
        appearance = logic.extract_appearances([self._cluster_row(4000, 18000, 4000)])[0]
        assert appearance.duration_ms == 4000

    def test_a_person_in_the_first_and_last_minute_is_not_on_screen_all_program(self):
        rows = [self._cluster_row(0, 2_894_000, 12_000)]
        summary = logic.summarize_by_person(logic.extract_appearances(rows), fallback_timestamp="x")
        assert summary["e-1"]["screen_time_ms"] == 12_000

    def test_a_row_without_a_measurement_falls_back_to_its_span(self):
        assert logic.extract_appearances([_row("e-1", 1000, 1500)])[0].duration_ms == 500

    def test_zero_is_a_measurement(self):
        assert logic.extract_appearances([self._cluster_row(0, 9000, 0)])[0].duration_ms == 0

    @pytest.mark.parametrize("garbage", ["n/a", True, {"ms": 1}])
    def test_an_unusable_measurement_falls_back_to_the_span(self, garbage):
        appearance = logic.extract_appearances([self._cluster_row(1000, 3000, garbage)])[0]
        assert appearance.duration_ms == 2000

    def test_a_negative_measurement_is_clamped(self):
        assert logic.extract_appearances([self._cluster_row(0, 9000, -5)])[0].duration_ms == 0
