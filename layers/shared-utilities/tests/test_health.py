"""Tests for the health vocabulary and scoring module.

Two distinct jobs here:

1. **Conformance** — the enums, ranks, severities, aliases and lifecycle flags in
   ``shared_utilities.health`` must match ``contracts/health/health-bands.json``
   exactly. The Lambda layer cannot read the contract at runtime, so it hardcodes
   the vocabulary; these tests are the only thing keeping the two in step, and
   they are what stops a fifth vocabulary appearing.

2. **Behaviour** — worst-band-wins scoring, the rank order that makes rollup
   tie-break-free, and the several places where the safe default is deliberately
   *not* ``healthy``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from shared_utilities.health import (
    BAND_ALIASES,
    BAND_RANK,
    BAND_SEVERITY,
    DEFAULT_THRESHOLDS,
    LIFECYCLE_ALIASES,
    LIFECYCLE_HEALTH_APPLIES,
    LIFECYCLE_INCLUDE_IN_ROLLUP,
    HealthBand,
    HealthCheck,
    HealthIssue,
    HealthSignals,
    HealthSubject,
    HealthThresholds,
    Lifecycle,
    compute_health,
    resolve_band,
    resolve_lifecycle,
    rollup,
    rollup_subjects,
    worst_band,
)

# tests/ -> shared-utilities/ -> layers/ -> repo root
_REPO_ROOT = Path(__file__).resolve().parents[3]
_CONTRACT_PATH = _REPO_ROOT / "contracts" / "health" / "health-bands.json"


@pytest.fixture(scope="module")
def contract() -> dict:
    assert _CONTRACT_PATH.is_file(), (
        f"canonical health contract missing at {_CONTRACT_PATH} — the Python binding "
        "cannot be conformance-checked without it"
    )
    with _CONTRACT_PATH.open(encoding="utf-8") as handle:
        return json.load(handle)


# ---------------------------------------------------------------------------
# Conformance with contracts/health/health-bands.json
# ---------------------------------------------------------------------------


class TestContractConformance:
    """The hardcoded vocabulary must match the contract exactly."""

    def test_band_names_match_the_contract(self, contract):
        contract_names = {band["name"] for band in contract["bands"]}
        enum_names = {band.value for band in HealthBand}
        assert enum_names == contract_names

    def test_band_ranks_match_the_contract(self, contract):
        contract_ranks = {band["name"]: band["rollupRank"] for band in contract["bands"]}
        enum_ranks = {band.value: rank for band, rank in BAND_RANK.items()}
        assert enum_ranks == contract_ranks

    def test_band_severities_match_the_contract(self, contract):
        contract_severity = {band["name"]: band["severity"] for band in contract["bands"]}
        enum_severity = {band.value: sev for band, sev in BAND_SEVERITY.items()}
        assert enum_severity == contract_severity

    def test_band_aliases_match_the_contract(self, contract):
        contract_aliases = {
            alias: band["name"] for band in contract["bands"] for alias in band.get("aliases", [])
        }
        local_aliases = {alias: band.value for alias, band in BAND_ALIASES.items()}
        assert local_aliases == contract_aliases

    def test_lifecycle_names_match_the_contract(self, contract):
        contract_names = {entry["name"] for entry in contract["lifecycles"]}
        enum_names = {state.value for state in Lifecycle}
        assert enum_names == contract_names

    def test_lifecycle_aliases_match_the_contract(self, contract):
        contract_aliases = {
            alias: entry["name"]
            for entry in contract["lifecycles"]
            for alias in entry.get("aliases", [])
        }
        local_aliases = {alias: state.value for alias, state in LIFECYCLE_ALIASES.items()}
        assert local_aliases == contract_aliases

    def test_lifecycle_flags_match_the_contract(self, contract):
        for entry in contract["lifecycles"]:
            state = Lifecycle(entry["name"])
            assert LIFECYCLE_HEALTH_APPLIES[state] is entry["healthApplies"], entry["name"]
            assert LIFECYCLE_INCLUDE_IN_ROLLUP[state] is entry["includeInRollup"], entry["name"]

    def test_every_enum_member_has_rank_and_severity(self):
        for band in HealthBand:
            assert band in BAND_RANK
            assert band in BAND_SEVERITY

    def test_every_lifecycle_member_has_both_flags(self):
        for state in Lifecycle:
            assert state in LIFECYCLE_HEALTH_APPLIES
            assert state in LIFECYCLE_INCLUDE_IN_ROLLUP


# ---------------------------------------------------------------------------
# Rank order
# ---------------------------------------------------------------------------


class TestRankOrder:
    def test_ranks_are_unique(self):
        """Uniqueness is what lets rollup skip a tie-break rule."""
        assert len(set(BAND_RANK.values())) == len(BAND_RANK)

    def test_unknown_sits_between_healthy_and_degraded(self):
        assert (
            BAND_RANK[HealthBand.HEALTHY]
            < BAND_RANK[HealthBand.UNKNOWN]
            < BAND_RANK[HealthBand.DEGRADED]
            < BAND_RANK[HealthBand.ERROR]
        )

    def test_known_warning_dominates_a_silence(self):
        assert worst_band([HealthBand.UNKNOWN, HealthBand.DEGRADED]) is HealthBand.DEGRADED

    def test_silence_dominates_healthy(self):
        assert worst_band([HealthBand.HEALTHY, HealthBand.UNKNOWN]) is HealthBand.UNKNOWN

    def test_error_is_terminal(self):
        assert worst_band(list(HealthBand)) is HealthBand.ERROR


# ---------------------------------------------------------------------------
# Resolvers
# ---------------------------------------------------------------------------


class TestResolveBand:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("healthy", HealthBand.HEALTHY),
            ("green", HealthBand.HEALTHY),
            ("OK", HealthBand.HEALTHY),
            ("yellow", HealthBand.DEGRADED),
            ("red", HealthBand.ERROR),
            ("unhealthy", HealthBand.ERROR),
            ("unavailable", HealthBand.ERROR),
            ("  Degraded  ", HealthBand.DEGRADED),
        ],
    )
    def test_resolves_canonical_and_legacy_values(self, value, expected):
        assert resolve_band(value) is expected

    def test_passes_through_enum_members(self):
        assert resolve_band(HealthBand.ERROR) is HealthBand.ERROR

    @pytest.mark.parametrize("value", [None, "", "   ", "wat", 42, object()])
    def test_unrecognised_input_is_unknown_never_healthy(self, value):
        """An unparseable status is an absence of evidence, not a clean bill."""
        assert resolve_band(value) is HealthBand.UNKNOWN

    def test_default_is_overridable(self):
        assert resolve_band("wat", default=HealthBand.ERROR) is HealthBand.ERROR


class TestResolveLifecycle:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("active", Lifecycle.ACTIVE),
            ("inactive", Lifecycle.PAUSED),
            ("disabled", Lifecycle.PAUSED),
            ("backfilling", Lifecycle.SYNCING),
            ("not_deployed", Lifecycle.NOT_CONFIGURED),
        ],
    )
    def test_resolves_canonical_and_legacy_values(self, value, expected):
        assert resolve_lifecycle(value) is expected

    @pytest.mark.parametrize("value", [None, "", "wat"])
    def test_unrecognised_input_defaults_to_active(self, value):
        """Assuming 'serving' keeps the subject in the rollup — fails loud, not silent."""
        assert resolve_lifecycle(value) is Lifecycle.ACTIVE


# ---------------------------------------------------------------------------
# compute_health
# ---------------------------------------------------------------------------


class TestComputeHealth:
    def test_clean_signals_are_healthy_with_no_issues(self):
        result = compute_health(HealthSignals())
        assert result.band is HealthBand.HEALTHY
        assert result.issues == ()

    def test_unreported_is_unknown_and_short_circuits(self):
        """Zero-valued signals must not read as a healthy measurement."""
        result = compute_health(HealthSignals(reported=False, dlq_depth=99))
        assert result.band is HealthBand.UNKNOWN
        assert [issue.type for issue in result.issues] == ["not_reporting"]

    @pytest.mark.parametrize(
        "lifecycle", [Lifecycle.PAUSED, Lifecycle.PROVISIONING, Lifecycle.NOT_CONFIGURED]
    )
    def test_lifecycle_without_health_reports_no_band(self, lifecycle):
        """A paused subject's empty queue is by design, not a clean bill of health."""
        result = compute_health(HealthSignals(lifecycle=lifecycle))
        assert result.band is HealthBand.UNKNOWN
        assert result.issues == ()
        assert result.counts_toward_rollup is False

    def test_dlq_depth_degrades(self):
        result = compute_health(HealthSignals(dlq_depth=3))
        assert result.band is HealthBand.DEGRADED
        assert [issue.type for issue in result.issues] == ["dlq_backlog"]
        assert "3 message(s)" in result.issues[0].message

    def test_backlog_degrades(self):
        result = compute_health(HealthSignals(backlog=7))
        assert result.band is HealthBand.DEGRADED
        assert result.issues[0].type == "backlog"

    def test_oldest_message_degraded_then_error(self):
        degraded = compute_health(HealthSignals(oldest_message_age_seconds=600))
        assert degraded.band is HealthBand.DEGRADED

        errored = compute_health(HealthSignals(oldest_message_age_seconds=3600))
        assert errored.band is HealthBand.ERROR

    def test_oldest_message_below_threshold_is_healthy(self):
        """A short burst must not trip degraded — that is the false-alarm case."""
        result = compute_health(HealthSignals(oldest_message_age_seconds=120))
        assert result.band is HealthBand.HEALTHY

    def test_error_rate_degraded_then_error(self):
        assert compute_health(HealthSignals(error_rate=0.05)).band is HealthBand.DEGRADED
        assert compute_health(HealthSignals(error_rate=0.5)).band is HealthBand.ERROR

    def test_error_rate_message_states_the_measurement(self):
        result = compute_health(HealthSignals(error_rate=0.055))
        assert "5.5%" in result.issues[0].message

    def test_any_error_count_degrades(self):
        result = compute_health(HealthSignals(error_count=1))
        assert result.band is HealthBand.DEGRADED
        assert [issue.type for issue in result.issues] == ["error_count"]

    def test_error_count_at_the_threshold_is_degraded_above_it_is_error(self):
        """Strictly greater, matching the Lambda alarm's GreaterThanThreshold at 5."""
        assert compute_health(HealthSignals(error_count=5)).band is HealthBand.DEGRADED
        assert compute_health(HealthSignals(error_count=6)).band is HealthBand.ERROR

    def test_a_low_rate_does_not_hide_a_high_count(self):
        """The bug: six errors in a thousand invocations is 0.6%, under both rate
        thresholds, yet it trips the per-function alarm. The row must go red too."""
        result = compute_health(HealthSignals(error_rate=0.006, error_count=6))
        assert result.band is HealthBand.ERROR
        assert any(issue.type == "error_count" for issue in result.issues)

    def test_error_count_message_names_count_and_threshold(self):
        result = compute_health(HealthSignals(error_count=12))
        assert "12" in result.issues[0].message
        assert "5" in result.issues[0].message

    def test_error_count_can_be_disabled(self):
        thresholds = DEFAULT_THRESHOLDS.with_overrides(
            error_count_degraded=None, error_count_error=None
        )
        assert compute_health(HealthSignals(error_count=100), thresholds).band is (
            HealthBand.HEALTHY
        )

    def test_zero_errors_is_healthy(self):
        assert compute_health(HealthSignals(error_count=0)).band is HealthBand.HEALTHY

    def test_any_throttling_degrades(self):
        result = compute_health(HealthSignals(throttle_count=1))
        assert result.band is HealthBand.DEGRADED
        assert result.issues[0].type == "throttled"

    def test_config_verification_failure_degrades(self):
        result = compute_health(HealthSignals(config_verification_failed=True))
        assert result.band is HealthBand.DEGRADED
        assert result.issues[0].type == "config_verification"

    def test_stalled_requires_queued_work(self):
        idle = compute_health(HealthSignals(seconds_since_last_success=99_999, queue_depth=0))
        assert idle.band is HealthBand.HEALTHY

        stalled = compute_health(HealthSignals(seconds_since_last_success=99_999, queue_depth=5))
        assert stalled.band is HealthBand.ERROR
        assert any(issue.type == "stalled" for issue in stalled.issues)

    def test_worst_band_wins_across_multiple_issues(self):
        result = compute_health(
            HealthSignals(dlq_depth=1, backlog=2, error_rate=0.9, throttle_count=4)
        )
        assert result.band is HealthBand.ERROR
        assert len(result.issues) == 4

    def test_latency_is_off_by_default(self):
        """A wrong global p95 budget would flap every timeline, so it must opt in."""
        assert DEFAULT_THRESHOLDS.p95_duration_degraded_seconds is None
        result = compute_health(HealthSignals(p95_duration_seconds=99.0))
        assert result.band is HealthBand.HEALTHY

    def test_latency_thresholds_apply_when_configured(self):
        thresholds = DEFAULT_THRESHOLDS.with_overrides(
            p95_duration_degraded_seconds=1.0, p95_duration_error_seconds=5.0
        )
        assert (
            compute_health(HealthSignals(p95_duration_seconds=2.0), thresholds).band
            is HealthBand.DEGRADED
        )
        assert (
            compute_health(HealthSignals(p95_duration_seconds=9.0), thresholds).band
            is HealthBand.ERROR
        )

    def test_none_threshold_disables_a_signal(self):
        thresholds = DEFAULT_THRESHOLDS.with_overrides(
            oldest_message_degraded_seconds=None, oldest_message_error_seconds=None
        )
        result = compute_health(HealthSignals(oldest_message_age_seconds=99_999), thresholds)
        assert result.band is HealthBand.HEALTHY

    def test_extra_issues_are_carried_and_scored(self):
        extra = HealthIssue(
            type="custom", message="something domain-specific", band=HealthBand.ERROR
        )
        result = compute_health(HealthSignals(extra_issues=(extra,)))
        assert result.band is HealthBand.ERROR
        assert extra in result.issues

    def test_thresholds_with_overrides_does_not_mutate_the_default(self):
        DEFAULT_THRESHOLDS.with_overrides(error_rate_degraded=0.9)
        assert DEFAULT_THRESHOLDS.error_rate_degraded == 0.02

    def test_result_serialises_for_the_api(self):
        result = compute_health(HealthSignals(dlq_depth=1))
        payload = result.to_dict()
        assert payload["band"] == "degraded"
        assert payload["lifecycle"] == "active"
        assert payload["severity"] == "warning"
        assert payload["issues"][0]["type"] == "dlq_backlog"


class TestThresholdsAreImmutable:
    def test_thresholds_are_frozen(self):
        """A shared module-level default must not be mutable by one caller."""
        with pytest.raises(AttributeError):
            DEFAULT_THRESHOLDS.error_rate_degraded = 0.5  # type: ignore[misc]

    def test_custom_thresholds_construct(self):
        thresholds = HealthThresholds(error_rate_degraded=0.5)
        assert thresholds.error_rate_degraded == 0.5


# ---------------------------------------------------------------------------
# Rollup
# ---------------------------------------------------------------------------


class TestRollup:
    def test_empty_bands_rollup_healthy(self):
        assert rollup([]) is HealthBand.HEALTHY

    def test_rollup_takes_the_worst(self):
        assert rollup([HealthBand.HEALTHY, HealthBand.ERROR, HealthBand.DEGRADED]) is (
            HealthBand.ERROR
        )

    def test_rollup_accepts_legacy_strings(self):
        assert rollup(["green", "yellow"]) is HealthBand.DEGRADED


class TestRollupSubjects:
    def test_excludes_lifecycles_that_do_not_roll_up(self):
        subjects = [
            HealthSubject("a", HealthBand.HEALTHY, Lifecycle.ACTIVE),
            HealthSubject("b", HealthBand.ERROR, Lifecycle.PAUSED),
            HealthSubject("c", HealthBand.ERROR, Lifecycle.NOT_CONFIGURED),
        ]
        assert rollup_subjects(subjects) is HealthBand.HEALTHY

    def test_syncing_still_counts(self):
        subjects = [HealthSubject("a", HealthBand.DEGRADED, Lifecycle.SYNCING)]
        assert rollup_subjects(subjects) is HealthBand.DEGRADED

    def test_no_contributing_subjects_is_unknown_not_healthy(self):
        """A wholly paused platform has told us nothing; green would be a lie."""
        subjects = [
            HealthSubject("a", HealthBand.HEALTHY, Lifecycle.PAUSED),
            HealthSubject("b", HealthBand.HEALTHY, Lifecycle.NOT_CONFIGURED),
        ]
        assert rollup_subjects(subjects) is HealthBand.UNKNOWN

    def test_empty_input_is_unknown(self):
        assert rollup_subjects([]) is HealthBand.UNKNOWN

    def test_one_silent_service_drags_the_platform_off_green(self):
        subjects = [
            HealthSubject("a", HealthBand.HEALTHY),
            HealthSubject("b", HealthBand.UNKNOWN),
        ]
        assert rollup_subjects(subjects) is HealthBand.UNKNOWN

    def test_a_known_warning_beats_a_silence(self):
        subjects = [
            HealthSubject("a", HealthBand.UNKNOWN),
            HealthSubject("b", HealthBand.DEGRADED),
        ]
        assert rollup_subjects(subjects) is HealthBand.DEGRADED

    def test_lifecycle_strings_are_resolved(self):
        subjects = [HealthSubject("a", HealthBand.ERROR, "inactive")]  # type: ignore[arg-type]
        assert rollup_subjects(subjects) is HealthBand.UNKNOWN


# ---------------------------------------------------------------------------
# HealthCheck / HealthIssue serialisation
# ---------------------------------------------------------------------------


class TestSerialisation:
    def test_health_check_omits_absent_fields(self):
        assert HealthCheck(id="table", band=HealthBand.HEALTHY).to_dict() == {
            "id": "table",
            "band": "healthy",
        }

    def test_health_check_keeps_latency_on_failure(self):
        """A 3s timeout and an 8ms refusal are different problems."""
        payload = HealthCheck(
            id="index", band=HealthBand.ERROR, latency_ms=3021, error="ConnectionTimeout"
        ).to_dict()
        assert payload == {
            "id": "index",
            "band": "error",
            "latencyMs": 3021,
            "error": "ConnectionTimeout",
        }

    def test_issue_omits_since_when_absent(self):
        payload = HealthIssue(type="t", message="m", band=HealthBand.DEGRADED).to_dict()
        assert "since" not in payload

    def test_issue_includes_since_when_present(self):
        payload = HealthIssue(
            type="t", message="m", band=HealthBand.DEGRADED, since="2026-07-28T00:00:00Z"
        ).to_dict()
        assert payload["since"] == "2026-07-28T00:00:00Z"
