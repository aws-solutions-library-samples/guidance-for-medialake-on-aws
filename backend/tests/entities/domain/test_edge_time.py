"""``edge_time_seconds`` — one reading of an edge's in/out point.

It exists because the producers do not agree on a shape: the news-persona pipeline
writes a TIMECODE STRING onto ``contains-interview`` / ``has-participant``, other
producers write a number, and DynamoDB returns numbers as ``Decimal``. Anything that
orders edges by position needs all three read the same way, and the frontend's
``edgeTimeToSeconds`` is the twin these rows keep it honest against.

The timecode rows are the ones that matter most: before this reader existed the detail
route used ``float()``, which refuses ``"00:09:29.219"`` — so its documented
"earliest appearance wins" rule silently degraded to "first row wins" on precisely the
data it was written for.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from domain.edge_time import edge_time_seconds


class TestNumbers:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (0, 0.0),
            (12, 12.0),
            (1832.5, 1832.5),
            (Decimal("1832.5"), 1832.5),
            (Decimal("0"), 0.0),
            ("1832.5", 1832.5),
            ("0", 0.0),
            (" 90 ", 90.0),
        ],
    )
    def test_a_number_or_numeric_string_reads_as_its_own_value(self, raw, expected):
        assert edge_time_seconds(raw) == pytest.approx(expected)


class TestTimecodes:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            # The three in points the shipped pipeline wrote on real interviews.
            ("00:09:29.219", 569.219),
            ("00:05:34.182", 334.182),
            ("00:10:23.259", 623.259),
            ("01:00:00", 3600.0),
            ("00:00:00", 0.0),
            # `mm:ss` is the two-part form.
            ("09:29.219", 569.219),
            ("01:30", 90.0),
        ],
    )
    def test_a_timecode_reads_as_seconds(self, raw, expected):
        assert edge_time_seconds(raw) == pytest.approx(expected)


class TestUnreadable:
    @pytest.mark.parametrize(
        "raw",
        [
            None,
            "",
            "   ",
            "soon",
            "not:a:timecode",
            "1:2:3:4",
            "00:-09:29",
            -1,
            "-1",
            float("nan"),
            float("inf"),
            {},
            [],
        ],
    )
    def test_returns_none_rather_than_guessing(self, raw):
        assert edge_time_seconds(raw) is None

    def test_a_bool_is_a_flag_not_a_position(self):
        # `bool` is an `int` subclass, so a naive numeric branch reads True as 1.0.
        assert edge_time_seconds(True) is None
        assert edge_time_seconds(False) is None

    def test_none_is_distinguishable_from_zero(self):
        """ "No position" and "position 0" are different claims; callers branch on it."""
        assert edge_time_seconds(None) is None
        assert edge_time_seconds(0) == 0.0
