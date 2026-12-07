"""What every live-source connector type shares, and no shared service owns.

A connector that watches sources (the ``sources`` capability) divides each source's
timeline into derived assets by the rules its source settings declare, and reports the
timeline of each to the assets service. The arithmetic is the same for every store, so
it lives here — pure functions a connector's worker calls — rather than in the
connectors service (which never watches a timeline) or in each connector package
(which would re-implement it).
"""

from shared_utilities.live_sources.derivation import (
    DERIVATION_SOURCE_PARAMETERS,
    MAX_CUTS_PER_OBSERVATION,
    MAX_RANGES_PER_RUN,
    Cut,
    DerivedRange,
    Rule,
    RuleError,
    cut_label,
    cuts_meeting,
    cuts_through,
    derived_timeline,
    range_label,
    ranges_meeting,
    ranges_through,
    rules_from,
    window_seconds_from,
)

__all__ = [
    "DERIVATION_SOURCE_PARAMETERS",
    "MAX_CUTS_PER_OBSERVATION",
    "MAX_RANGES_PER_RUN",
    "Cut",
    "DerivedRange",
    "Rule",
    "RuleError",
    "cut_label",
    "cuts_meeting",
    "cuts_through",
    "derived_timeline",
    "range_label",
    "ranges_meeting",
    "ranges_through",
    "rules_from",
    "window_seconds_from",
]
