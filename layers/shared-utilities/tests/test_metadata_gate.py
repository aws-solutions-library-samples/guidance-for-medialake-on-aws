"""Truth-table tests for the shared metadata write-mode gate."""

import pytest
from shared_utilities.metadata_gate import (
    OUTCOME_CANDIDATE,
    OUTCOME_PRODUCTION,
    WRITE_MODES,
    resolve_gate_outcome,
)


def test_write_modes_registry():
    assert WRITE_MODES == ("direct", "gated", "review")


@pytest.mark.parametrize(
    ("mode", "kwargs", "expected"),
    [
        # direct advances production regardless of signals
        ("direct", {}, OUTCOME_PRODUCTION),
        ("direct", {"compliance_status": "non_compliant"}, OUTCOME_PRODUCTION),
        # gated: compliant + confidence >= threshold -> production
        (
            "gated",
            {"compliance_status": "compliant", "confidence": 0.95, "confidence_threshold": 0.9},
            OUTCOME_PRODUCTION,
        ),
        # gated: confidence below threshold -> candidate
        (
            "gated",
            {"compliance_status": "compliant", "confidence": 0.5, "confidence_threshold": 0.9},
            OUTCOME_CANDIDATE,
        ),
        # gated: no confidence reported (human write) with threshold -> candidate
        (
            "gated",
            {"compliance_status": "compliant", "confidence": None, "confidence_threshold": 0.9},
            OUTCOME_CANDIDATE,
        ),
        # gated: no threshold configured, compliant -> production
        ("gated", {"compliance_status": "compliant"}, OUTCOME_PRODUCTION),
        # gated: non-compliant -> candidate even with perfect confidence
        (
            "gated",
            {"compliance_status": "non_compliant", "confidence": 1.0, "confidence_threshold": 0.5},
            OUTCOME_CANDIDATE,
        ),
        # gated: unvalidated is NOT positive proof -> candidate
        ("gated", {"compliance_status": "unvalidated"}, OUTCOME_CANDIDATE),
        # gated: require_compliant=False lets confidence alone decide
        (
            "gated",
            {
                "compliance_status": "unvalidated",
                "require_compliant": False,
                "confidence": 0.99,
                "confidence_threshold": 0.9,
            },
            OUTCOME_PRODUCTION,
        ),
        # review always holds
        ("review", {"compliance_status": "compliant", "confidence": 1.0}, OUTCOME_CANDIDATE),
        # fail-closed: unknown / None modes
        (None, {}, OUTCOME_CANDIDATE),
        ("banana", {"compliance_status": "compliant"}, OUTCOME_CANDIDATE),
        ("", {}, OUTCOME_CANDIDATE),
    ],
)
def test_gate_truth_table(mode, kwargs, expected):
    assert resolve_gate_outcome(mode, **kwargs) == expected


@pytest.mark.parametrize("mode", ["direct", "gated", "review", None, "unknown"])
def test_dry_run_forces_candidate_for_every_mode(mode):
    assert (
        resolve_gate_outcome(
            mode,
            compliance_status="compliant",
            confidence=1.0,
            confidence_threshold=0.1,
            dry_run=True,
        )
        == OUTCOME_CANDIDATE
    )


@pytest.mark.parametrize("mode", ["direct", "gated", "review", None, "unknown"])
def test_require_distinct_promoter_forces_candidate_for_every_mode(mode):
    """Four-eyes is a hard invariant, like ``dry_run``.

    The flag was previously enforced ONLY on the promote path. That made it
    bypassable by never promoting: a `direct` namespace (or a `gated` one whose
    write was compliant and confident) landed production on the write itself, so
    the author published their own version in a single call and the second
    principal was never involved. The check has to live where production is
    decided, not only on one of the two routes that can reach it.
    """
    assert (
        resolve_gate_outcome(
            mode,
            compliance_status="compliant",
            confidence=1.0,
            confidence_threshold=0.1,
            require_distinct_promoter=True,
        )
        == OUTCOME_CANDIDATE
    )


def test_four_eyes_outranks_a_direct_write_mode():
    """`direct` says "trustworthy enough to publish"; four-eyes says "not by its
    own author". The stricter claim has to win, or the flag means nothing on a
    direct namespace."""
    assert resolve_gate_outcome("direct") == OUTCOME_PRODUCTION
    assert resolve_gate_outcome("direct", require_distinct_promoter=True) == OUTCOME_CANDIDATE


def test_four_eyes_outranks_a_passing_gated_write():
    passing = {
        "compliance_status": "compliant",
        "confidence": 0.9,
        "confidence_threshold": 0.5,
    }
    assert resolve_gate_outcome("gated", **passing) == OUTCOME_PRODUCTION
    assert (
        resolve_gate_outcome("gated", require_distinct_promoter=True, **passing)
        == OUTCOME_CANDIDATE
    )


def test_the_flag_defaults_off_so_ungoverned_namespaces_are_unaffected():
    """Only namespaces that opt in are held; self-publication stays first-class
    (permission-based) everywhere else."""
    assert resolve_gate_outcome("direct") == OUTCOME_PRODUCTION
    assert (
        resolve_gate_outcome(
            "gated", compliance_status="compliant", confidence=1.0, confidence_threshold=0.5
        )
        == OUTCOME_PRODUCTION
    )
