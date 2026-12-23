"""A live source's clock: media time to wall time, and hours cut on the real hour."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from itertools import pairwise

import pytest
from shared_utilities.live_sources import clock as c
from shared_utilities.live_sources.derivation import (
    NANOS,
    cut_label,
    cuts_through,
    rules_from,
)

HOURLY = {"derivationMethod": "interval", "derivationEverySeconds": 3600}
# 2026-12-19T19:00:00Z as Unix seconds.
NINETEEN = int(datetime(2026, 12, 19, 19, tzinfo=UTC).timestamp())


def test_wall_delta_per_clock():
    assert c.wall_delta_seconds({"kind": "epoch_utc"}) == 0
    assert c.wall_delta_seconds({"kind": "epoch_tai"}) == -37
    assert c.wall_delta_seconds({"kind": "epoch_utc", "offsetSeconds": -9}) == -9
    assert c.wall_delta_seconds({"kind": "epoch_tai", "offsetSeconds": 2.5}) == -34.5
    # A stored row says ``offset_seconds``, as a DynamoDB Decimal.
    assert c.wall_delta_seconds({"kind": "epoch_utc", "offset_seconds": Decimal("1.5")}) == 1.5
    assert c.wall_delta_ns({"kind": "epoch_tai"}) == -37 * NANOS


@pytest.mark.parametrize("clock", [None, {}, {"kind": "unknown"}, {"kind": ""}, "epoch_utc"])
def test_a_clock_with_no_wall_time(clock):
    assert c.wall_delta_seconds(clock) is None
    assert c.wall_delta_ns(clock) == 0


def test_clock_from_a_stored_kind_and_offset():
    assert c.clock_from("epoch_tai") == {"kind": "epoch_tai"}
    assert c.clock_from("epoch_utc", Decimal("0")) == {"kind": "epoch_utc"}
    assert c.clock_from("epoch_utc", Decimal("-9")) == {"kind": "epoch_utc", "offsetSeconds": -9.0}
    assert c.clock_from(None, 5) is None and c.clock_from("") is None


def _first_cut(clock, position_s):
    (rule,) = rules_from(HOURLY, clock=clock)
    cuts, _ = cuts_through([rule], start=position_s * NANOS, head=position_s * NANOS)
    return cuts[0]


def test_a_utc_store_is_cut_on_its_own_hour():
    cut = _first_cut({"kind": "epoch_utc"}, NINETEEN + 600)
    assert (cut.start, cut.end) == (NINETEEN * NANOS, (NINETEEN + 3600) * NANOS)
    assert cut_label(cut) == "2026-12-19 19:00-20:00 UTC"


def test_a_tai_store_is_cut_37_seconds_later_on_its_timeline():
    # Media time NINETEEN + 37 is when a wall clock reads 19:00:00.
    cut = _first_cut({"kind": "epoch_tai"}, NINETEEN + 600)
    assert (cut.start, cut.end) == ((NINETEEN + 37) * NANOS, (NINETEEN + 3637) * NANOS)
    assert cut_label(cut) == "2026-12-19 19:00-20:00 UTC"
    # The 37 s before it belong to the 18:00 hour.
    before = _first_cut({"kind": "epoch_tai"}, NINETEEN + 36)
    assert before.end == (NINETEEN + 37) * NANOS
    assert cut_label(before) == "2026-12-19 18:00-19:00 UTC"


def test_an_offset_moves_the_hour_and_the_rule_id_stays():
    (plain,) = rules_from(HOURLY, clock={"kind": "epoch_utc"})
    (rule,) = rules_from(HOURLY, clock={"kind": "epoch_utc", "offsetSeconds": -9})
    # One rule on every store: pipelines and derived-asset identity key on the id.
    assert rule.rule_id == plain.rule_id == "interval-3600-0"
    cut = _first_cut({"kind": "epoch_utc", "offsetSeconds": -9}, NINETEEN + 600)
    assert cut.start == (NINETEEN + 9) * NANOS
    assert cut_label(cut) == "2026-12-19 19:00-20:00 UTC"


def test_cuts_stay_back_to_back_across_midnight_on_a_tai_store():
    (rule,) = rules_from(HOURLY, clock={"kind": "epoch_tai"})
    start = (NINETEEN + 3 * 3600) * NANOS  # 22:00 media time
    cuts, _ = cuts_through([rule], start=start, head=start + 4 * 3600 * NANOS)
    assert all(a.end == b.start for a, b in pairwise(cuts))
    assert [cut_label(x)[11:16] for x in cuts] == ["21:00", "22:00", "23:00", "00:00", "01:00"]


def test_a_source_with_no_wall_clock_is_cut_on_its_media_time():
    cut = _first_cut(None, NINETEEN + 600)
    assert cut.start == NINETEEN * NANOS
