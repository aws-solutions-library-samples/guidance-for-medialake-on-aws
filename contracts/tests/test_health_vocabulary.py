"""Conformance suite for the canonical health vocabulary.

``contracts/health/health-bands.json`` is the single definition of the four
health bands and five lifecycle states that every Media Lake surface reports
with — platform services, connectors, pipelines, model providers, satellite
regions. Before it existed the repo carried four divergent vocabularies plus a
frontend shim whose only purpose was translating between two of them.

These tests pin the properties that make the contract worth having:

* the registry validates against its own schema, and the schema is a valid
  draft 2020-12 open-content schema (covered generically by
  ``test_schema_validation.py`` via ``all_schema_paths``);
* the band set is exactly the four canonical names, and the lifecycle set is
  exactly the five canonical names — adding a band is a deliberate, reviewed
  contract change, not a quiet edit;
* ``rollupRank`` is a *total* order with unique ranks, so worst-rank-wins needs
  no tie-break rule, and ``unknown`` ranks strictly between ``healthy`` and
  ``degraded`` (silence is never healthy, but a known warning always
  dominates a silence);
* ``error`` is terminal (highest rank) and ``healthy`` is the floor;
* every alias is unique across the whole registry, so an alias can never
  resolve ambiguously to two bands;
* no alias collides with a canonical name, which would make the resolver's
  behaviour depend on lookup order;
* the four legacy vocabularies this contract replaces are all covered by
  aliases — that is what lets each surface be converted mechanically;
* lifecycle states that are deliberate or transitional are excluded from
  rollups (a paused subject is idle by choice, not degraded).
"""

from __future__ import annotations

import pytest
from jsonschema import Draft202012Validator

EXPECTED_BANDS = ["healthy", "unknown", "degraded", "error"]
EXPECTED_LIFECYCLES = ["active", "syncing", "paused", "provisioning", "not_configured"]

# The exact strings the four pre-contract vocabularies used. Each must resolve to
# a canonical band via an alias, or that surface cannot be converted mechanically.
LEGACY_VOCABULARY_STRINGS = {
    # platform_ops (/platform/health)
    "unavailable",
    # /connectors/dlq/status
    "green",
    "yellow",
    "red",
    # backend/src/models/domain/models.ts model-provider health
    "unhealthy",
    # connectors lifecycle
    "inactive",
}


# ---------------------------------------------------------------------------
# Registry validity
# ---------------------------------------------------------------------------


def test_health_registry_validates_against_its_schema(health_registry, health_registry_schema):
    Draft202012Validator.check_schema(health_registry_schema)
    validator = Draft202012Validator(health_registry_schema)
    errors = list(validator.iter_errors(health_registry))
    assert not errors, f"health-bands.json invalid: {[e.message for e in errors]}"


# ---------------------------------------------------------------------------
# Band set
# ---------------------------------------------------------------------------


def test_exactly_the_four_canonical_bands(health_registry):
    names = [band["name"] for band in health_registry["bands"]]
    assert len(names) == len(set(names)), "duplicate band names"
    assert sorted(names) == sorted(EXPECTED_BANDS)


def test_band_rollup_ranks_are_a_unique_total_order(health_registry):
    ranks = {band["name"]: band["rollupRank"] for band in health_registry["bands"]}
    assert len(set(ranks.values())) == len(ranks), (
        f"rollupRank must be unique per band so worst-rank-wins needs no tie-break: {ranks}"
    )
    assert sorted(ranks.values()) == list(range(len(ranks))), (
        f"rollupRank must be a dense 0..n-1 order: {ranks}"
    )


def test_unknown_ranks_between_healthy_and_degraded(health_registry):
    """Silence is never healthy, but a known warning outranks a silence."""
    ranks = {band["name"]: band["rollupRank"] for band in health_registry["bands"]}
    assert ranks["healthy"] < ranks["unknown"] < ranks["degraded"] < ranks["error"], (
        f"expected healthy < unknown < degraded < error, got {ranks}"
    )


def test_healthy_is_the_floor_and_error_is_terminal(health_registry):
    ranks = {band["name"]: band["rollupRank"] for band in health_registry["bands"]}
    assert ranks["healthy"] == min(ranks.values())
    assert ranks["error"] == max(ranks.values())


def test_band_severities_are_coherent_with_ranks(health_registry):
    severity = {band["name"]: band["severity"] for band in health_registry["bands"]}
    assert severity["healthy"] == "none"
    assert severity["error"] == "critical"
    # unknown and degraded deliberately share a severity but not a rank.
    assert severity["unknown"] == "warning"
    assert severity["degraded"] == "warning"


# ---------------------------------------------------------------------------
# Lifecycle set
# ---------------------------------------------------------------------------


def test_exactly_the_five_canonical_lifecycles(health_registry):
    names = [entry["name"] for entry in health_registry["lifecycles"]]
    assert len(names) == len(set(names)), "duplicate lifecycle names"
    assert sorted(names) == sorted(EXPECTED_LIFECYCLES)


def test_deliberate_lifecycles_are_excluded_from_rollups(health_registry):
    """A paused or undeployed subject must never colour a parent band."""
    by_name = {entry["name"]: entry for entry in health_registry["lifecycles"]}

    for name in ("paused", "provisioning", "not_configured"):
        assert by_name[name]["includeInRollup"] is False, f"{name} must not roll up"
        assert by_name[name]["healthApplies"] is False, f"{name} has no meaningful health"

    for name in ("active", "syncing"):
        assert by_name[name]["includeInRollup"] is True, f"{name} is serving and must roll up"
        assert by_name[name]["healthApplies"] is True, f"{name} has meaningful health"


def test_no_lifecycle_name_collides_with_a_band_name(health_registry):
    """Lifecycle and health are separate axes; a shared string would let them be conflated."""
    bands = {band["name"] for band in health_registry["bands"]}
    lifecycles = {entry["name"] for entry in health_registry["lifecycles"]}
    assert not (bands & lifecycles), f"lifecycle/band name collision: {bands & lifecycles}"


# ---------------------------------------------------------------------------
# Aliases — the mechanism that makes the migration mechanical
# ---------------------------------------------------------------------------


def _all_entries(registry: dict) -> list[dict]:
    return list(registry["bands"]) + list(registry["lifecycles"])


def test_aliases_are_globally_unique(health_registry):
    seen: dict[str, str] = {}
    for entry in _all_entries(health_registry):
        for alias in entry.get("aliases", []):
            assert alias not in seen, (
                f"alias {alias!r} maps to both {seen[alias]!r} and {entry['name']!r} — "
                "an alias must resolve unambiguously"
            )
            seen[alias] = entry["name"]


def test_aliases_are_lowercase(health_registry):
    """Case-insensitivity belongs to the resolver, not the registry.

    Listing both ``ok`` and ``OK`` would make the registry the wrong place to
    encode case handling, and would silently diverge from any binding that
    lowercases input before lookup.
    """
    for entry in _all_entries(health_registry):
        for alias in entry.get("aliases", []):
            assert alias == alias.lower(), (
                f"{entry['name']}: alias {alias!r} must be lowercase — bindings lowercase "
                "input before lookup, so a mixed-case entry can never match"
            )


def test_canonical_names_are_lowercase(health_registry):
    for entry in _all_entries(health_registry):
        assert entry["name"] == entry["name"].lower(), entry["name"]


def test_no_alias_shadows_a_canonical_name(health_registry):
    canonical = {entry["name"] for entry in _all_entries(health_registry)}
    for entry in _all_entries(health_registry):
        for alias in entry.get("aliases", []):
            assert alias not in canonical, (
                f"{entry['name']}: alias {alias!r} is also a canonical name — "
                "resolution would depend on lookup order"
            )


@pytest.mark.parametrize("legacy", sorted(LEGACY_VOCABULARY_STRINGS))
def test_every_replaced_vocabulary_string_has_an_alias(legacy, health_registry):
    """Each of the four pre-contract vocabularies must be mechanically convertible."""
    aliases = {
        alias for entry in _all_entries(health_registry) for alias in entry.get("aliases", [])
    }
    assert legacy in aliases, (
        f"{legacy!r} was used by a pre-contract surface but resolves to no canonical "
        "band or lifecycle — that surface cannot be converted mechanically"
    )


def test_opensearch_cluster_colours_all_resolve(health_registry):
    """The OpenSearch health probe reports green/yellow/red; all three must resolve."""
    aliases = {
        alias: entry["name"]
        for entry in _all_entries(health_registry)
        for alias in entry.get("aliases", [])
    }
    assert aliases["green"] == "healthy"
    assert aliases["yellow"] == "degraded"
    assert aliases["red"] == "error"
