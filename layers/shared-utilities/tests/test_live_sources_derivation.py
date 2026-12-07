"""Derivation rules shared by every live-source connector (pure)."""

from __future__ import annotations

import pytest
from shared_utilities.live_sources import (
    DERIVATION_SOURCE_PARAMETERS,
    MAX_CUTS_PER_OBSERVATION,
    Cut,
    Rule,
    RuleError,
    cut_label,
    cuts_meeting,
    cuts_through,
    derived_timeline,
    rules_from,
    window_seconds_from,
)

NANOS = 1_000_000_000
HOUR = 3600 * NANOS
DAY = 86_400 * NANOS
#: 2026-10-26T00:00:00Z as epoch ns (a day boundary).
D0 = 1_792_972_800 * NANOS


def hourly() -> Rule:
    (rule,) = rules_from({"derivationMethod": "interval", "derivationEverySeconds": 3600})
    return rule


def test_none_declares_no_rule_and_the_defaults_hold():
    assert rules_from(None) == []
    assert rules_from({"derivationMethod": "none"}) == []
    assert window_seconds_from(None) == 60
    assert window_seconds_from({"windowSeconds": 30}) == 30


def test_an_interval_rule_has_a_deterministic_id():
    rule = hourly()
    assert rule == Rule("interval-3600-0", "interval", HOUR, 0)
    quarter = rules_from(
        {
            "derivationMethod": "interval",
            "derivationEverySeconds": 900,
            "derivationAnchorSeconds": 300,
        }
    )[0]
    assert quarter.rule_id == "interval-900-300"


@pytest.mark.parametrize(
    "config",
    [
        {"derivationMethod": "schedule"},
        {"derivationMethod": "interval", "derivationEverySeconds": 30},
        {"derivationMethod": "interval", "derivationEverySeconds": 3600.5},
        {"derivationMethod": "interval", "derivationAnchorSeconds": 86_400},
        {"windowSeconds": 5},
    ],
)
def test_settings_outside_the_rule_are_refused(config):
    with pytest.raises(RuleError):
        rules_from(config) if "derivationMethod" in config else window_seconds_from(config)


def test_the_declared_source_parameters_name_what_rules_from_reads():
    names = [p["name"] for p in DERIVATION_SOURCE_PARAMETERS]
    assert names == [
        "derivationMethod",
        "derivationEverySeconds",
        "derivationAnchorSeconds",
        "windowSeconds",
    ]
    defaults = {p["name"]: p["default"] for p in DERIVATION_SOURCE_PARAMETERS}
    assert rules_from(defaults) == []
    assert window_seconds_from(defaults) == 60


def test_cuts_are_anchored_to_the_day_boundary():
    rule = hourly()
    start = D0 + 13 * HOUR + 7 * 60 * NANOS  # 13:07
    cuts, reached = cuts_through([rule], start=start, head=D0 + 14 * HOUR + 30 * 60 * NANOS)
    assert [(c.start, c.end) for c in cuts] == [
        (D0 + 13 * HOUR, D0 + 14 * HOUR),
        (D0 + 14 * HOUR, D0 + 15 * HOUR),
    ]
    assert reached == D0 + 15 * HOUR


def test_the_anchor_shifts_the_cuts():
    (rule,) = rules_from(
        {
            "derivationMethod": "interval",
            "derivationEverySeconds": 3600,
            "derivationAnchorSeconds": 1800,
        }
    )
    cuts, _ = cuts_through([rule], start=D0 + 13 * HOUR, head=D0 + 13 * HOUR)
    assert [(c.start, c.end) for c in cuts] == [
        (D0 + 12 * HOUR + 1800 * NANOS, D0 + 13 * HOUR + 1800 * NANOS)
    ]


def test_cuts_are_clipped_at_the_next_days_anchor_in_every_cut_function():
    """A 7-hour interval does not divide a day: the day's last cut ends short at the
        next anchor and the series restarts there, in `_cut_containing`, `cuts_through`
        and `cuts_meeting` alike — otherwise cuts across midnight overlap the next day's
    ."""
    (rule,) = rules_from({"derivationMethod": "interval", "derivationEverySeconds": 7 * 3600})
    cuts, _ = cuts_through([rule], start=D0 + 20 * HOUR, head=D0 + DAY + 8 * HOUR)
    spans = [(c.start, c.end) for c in cuts]
    assert spans == [
        (D0 + 14 * HOUR, D0 + 21 * HOUR),
        (D0 + 21 * HOUR, D0 + DAY),  # clipped at midnight, 3 h long
        (D0 + DAY, D0 + DAY + 7 * HOUR),  # the next day restarts at its anchor
        (D0 + DAY + 7 * HOUR, D0 + DAY + 14 * HOUR),
    ]
    meeting = [
        (c.start, c.end) for c in cuts_meeting([rule], start=D0 + 22 * HOUR, end=D0 + DAY + 1)
    ]
    assert meeting == [(D0 + 21 * HOUR, D0 + DAY), (D0 + DAY, D0 + DAY + 7 * HOUR)]
    # no two cuts of a rule overlap, whatever the span
    for i in range(1, len(spans)):
        assert spans[i][0] >= spans[i - 1][1]


def test_registration_continues_from_where_it_reached():
    rule = hourly()
    _, reached = cuts_through([rule], start=D0, head=D0 + HOUR + 1)
    assert reached == D0 + 2 * HOUR
    cuts, reached2 = cuts_through([rule], start=D0, head=D0 + HOUR + 2, after=reached)
    assert cuts == [] and reached2 == reached
    cuts, reached3 = cuts_through([rule], start=D0, head=D0 + 2 * HOUR, after=reached)
    assert [(c.start, c.end) for c in cuts] == [(D0 + 2 * HOUR, D0 + 3 * HOUR)]
    assert reached3 == D0 + 3 * HOUR


def test_a_long_backlog_is_registered_in_bounded_steps():
    rule = hourly()
    cuts, reached = cuts_through([rule], start=D0, head=D0 + 3 * DAY)
    assert len(cuts) == MAX_CUTS_PER_OBSERVATION
    assert reached == D0 + MAX_CUTS_PER_OBSERVATION * HOUR
    more, _ = cuts_through([rule], start=D0, head=D0 + 3 * DAY, after=reached)
    assert more[0].start == reached


def test_cuts_meeting_a_head_advance_are_the_ones_to_report():
    rule = hourly()
    assert [
        (c.start, c.end) for c in cuts_meeting([rule], start=D0 + HOUR - 1, end=D0 + HOUR + 1)
    ] == [
        (D0, D0 + HOUR),
        (D0 + HOUR, D0 + 2 * HOUR),
    ]
    assert len(cuts_meeting([rule], start=D0 + 10, end=D0 + 20)) == 1


def test_derived_timelines_follow_the_source():
    rule = hourly()
    cut = Cut(rule, D0 + HOUR, D0 + 2 * HOUR)
    # Open: the source began mid-cut and its head is inside the cut.
    assert derived_timeline(
        cut, source_start=D0 + HOUR + 60 * NANOS, head=D0 + HOUR + 600 * NANOS, source_end=None
    ) == {
        "start": str(D0 + HOUR + 60 * NANOS),
        "head": str(D0 + HOUR + 600 * NANOS),
        "end": None,
    }
    # Passed: the head moved beyond the cut, which is complete at its own end.
    assert derived_timeline(cut, source_start=D0, head=D0 + 3 * HOUR, source_end=None) == {
        "start": str(D0 + HOUR),
        "head": str(D0 + 2 * HOUR),
        "end": str(D0 + 2 * HOUR),
    }
    # The source completed inside the cut: the cut completes there too.
    quiet = D0 + HOUR + 1200 * NANOS
    assert derived_timeline(cut, source_start=D0, head=quiet, source_end=quiet) == {
        "start": str(D0 + HOUR),
        "head": str(quiet),
        "end": str(quiet),
    }
    # Not yet reached.
    assert derived_timeline(cut, source_start=D0, head=D0 + HOUR - 1, source_end=None) is None


def test_a_derived_timeline_carries_available_from_only_when_given():
    rule = hourly()
    cut = Cut(rule, D0 + HOUR, D0 + 2 * HOUR)
    plain = derived_timeline(cut, source_start=D0, head=D0 + 3 * HOUR, source_end=None)
    assert "available_from" not in plain
    # The store still holds the whole cut: available from the cut's start.
    assert derived_timeline(
        cut, source_start=D0, head=D0 + 3 * HOUR, source_end=None, available_from=D0
    )["available_from"] == str(D0 + HOUR)
    # The store deleted part of the cut: available from the source's mark.
    mid = D0 + HOUR + 600 * NANOS
    assert derived_timeline(
        cut, source_start=D0, head=D0 + 3 * HOUR, source_end=None, available_from=mid
    )["available_from"] == str(mid)
    # The store deleted all of it: available from its end, so it reads as gone.
    assert derived_timeline(
        cut, source_start=D0, head=D0 + 3 * HOUR, source_end=None, available_from=D0 + 5 * HOUR
    )["available_from"] == str(D0 + 2 * HOUR)
    # An open cut is clamped to its head.
    head = D0 + HOUR + 300 * NANOS
    assert derived_timeline(
        cut, source_start=D0, head=head, source_end=None, available_from=D0 + 5 * HOUR
    ) == {"start": str(D0 + HOUR), "head": str(head), "end": None, "available_from": str(head)}


def test_cut_labels_read_as_utc_times():
    rule = hourly()
    assert cut_label(Cut(rule, D0 + 14 * HOUR, D0 + 15 * HOUR)) == "2026-10-26 14:00-15:00 UTC"
    (daily,) = rules_from({"derivationMethod": "interval", "derivationEverySeconds": 86_400})
    assert cut_label(Cut(daily, D0, D0 + DAY)) == "2026-10-26"


def test_the_derived_range_names_are_the_cut_arithmetic():
    """The TAMS nodes call these names; released connectors keep the cut names."""
    from shared_utilities.live_sources import (
        MAX_RANGES_PER_RUN,
        DerivedRange,
        range_label,
        ranges_meeting,
        ranges_through,
    )

    rule = rules_from({"derivationMethod": "interval", "derivationEverySeconds": 3600})[0]
    assert DerivedRange is Cut and MAX_RANGES_PER_RUN == MAX_CUTS_PER_OBSERVATION
    head = D0 + 2 * HOUR + 1
    assert ranges_through([rule], start=D0, head=head) == cuts_through([rule], start=D0, head=head)
    assert ranges_meeting([rule], start=D0, end=head) == cuts_meeting([rule], start=D0, end=head)
    cut = Cut(rule, D0, D0 + HOUR)
    assert range_label(cut) == cut_label(cut)
