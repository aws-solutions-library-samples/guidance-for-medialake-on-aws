"""The health gauge — the channel for signals CloudWatch does not measure."""

from __future__ import annotations

import json

import pytest
from shared_utilities.health import BAND_RANK, HealthBand
from shared_utilities.health_gauge import (
    HEALTH_GAUGE_DIMENSIONS,
    HEALTH_GAUGE_METRIC,
    HEALTH_GAUGE_NAMESPACE,
    SIGNAL_OVERALL,
    emit_health_gauge,
    emit_health_gauges,
)


def documents(capsys: pytest.CaptureFixture[str]) -> list[dict]:
    """Every EMF document written to stdout, parsed."""
    return [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]


class TestEmitHealthGauge:
    def test_publishes_the_bands_rank_as_the_value(self, capsys):
        emit_health_gauge("search", "opensearch", HealthBand.DEGRADED)
        (doc,) = documents(capsys)
        assert doc[HEALTH_GAUGE_METRIC] == BAND_RANK[HealthBand.DEGRADED]

    def test_uses_the_pinned_namespace_and_dimensions(self, capsys):
        """The composer's SEARCH expression names these literally."""
        emit_health_gauge("search", "opensearch", "healthy")
        (doc,) = documents(capsys)
        (definition,) = doc["_aws"]["CloudWatchMetrics"]
        assert definition["Namespace"] == HEALTH_GAUGE_NAMESPACE
        assert definition["Dimensions"] == [list(HEALTH_GAUGE_DIMENSIONS)]
        assert doc["Domain"] == "search"
        assert doc["Signal"] == "opensearch"

    def test_carries_no_tenant_dimension(self, capsys):
        """A red cluster is red for everyone; a TenantId would fragment the series."""
        emit_health_gauge("search", "opensearch", "error")
        (doc,) = documents(capsys)
        (definition,) = doc["_aws"]["CloudWatchMetrics"]
        assert "TenantId" not in definition["Dimensions"][0]
        assert "TenantId" not in doc

    def test_the_band_word_is_a_field_not_a_dimension(self, capsys):
        emit_health_gauge("search", "opensearch", "degraded")
        (doc,) = documents(capsys)
        (definition,) = doc["_aws"]["CloudWatchMetrics"]
        assert doc["band"] == "degraded"
        assert "band" not in definition["Dimensions"][0]

    @pytest.mark.parametrize("band", list(HealthBand))
    def test_every_canonical_band_round_trips(self, capsys, band):
        assert emit_health_gauge("d", "s", band) is band
        (doc,) = documents(capsys)
        assert doc[HEALTH_GAUGE_METRIC] == BAND_RANK[band]

    def test_an_upstream_alias_resolves(self, capsys):
        assert emit_health_gauge("d", "s", "red") is HealthBand.ERROR

    @pytest.mark.parametrize("value", ["", None, "not-a-band", 42])
    def test_an_unrecognised_value_publishes_unknown_never_healthy(self, capsys, value):
        assert emit_health_gauge("d", "s", value) is HealthBand.UNKNOWN
        (doc,) = documents(capsys)
        assert doc[HEALTH_GAUGE_METRIC] == BAND_RANK[HealthBand.UNKNOWN]


class TestEmitHealthGauges:
    def test_publishes_one_document_per_signal_plus_the_rollup(self, capsys):
        emit_health_gauges("audit", {"audit-table": "healthy", "opensearch": "degraded"})
        docs = documents(capsys)
        assert [doc["Signal"] for doc in docs] == ["audit-table", "opensearch", SIGNAL_OVERALL]

    def test_the_rollup_defaults_to_the_worst_signal(self, capsys):
        rollup = emit_health_gauges("audit", {"a": "healthy", "b": "degraded", "c": "unknown"})
        assert rollup is HealthBand.DEGRADED
        overall = [d for d in documents(capsys) if d["Signal"] == SIGNAL_OVERALL]
        assert overall[0][HEALTH_GAUGE_METRIC] == BAND_RANK[HealthBand.DEGRADED]

    def test_an_explicit_overall_wins_over_the_derived_one(self, capsys):
        assert emit_health_gauges("d", {"a": "healthy"}, overall="error") is HealthBand.ERROR

    def test_no_signals_still_publishes_an_unknown_rollup(self, capsys):
        """Emitting nothing would be indistinguishable from the domain not running."""
        assert emit_health_gauges("quiet", {}) is HealthBand.UNKNOWN
        docs = documents(capsys)
        assert len(docs) == 1
        assert docs[0]["Signal"] == SIGNAL_OVERALL
        assert docs[0][HEALTH_GAUGE_METRIC] == BAND_RANK[HealthBand.UNKNOWN]

    def test_max_over_the_documents_equals_the_rollup(self, capsys):
        """The property CloudWatch's Maximum relies on: aggregating twice is safe."""
        rollup = emit_health_gauges("d", {"a": "healthy", "b": "error", "c": "degraded"})
        ranks = [doc[HEALTH_GAUGE_METRIC] for doc in documents(capsys)]
        assert max(ranks) == BAND_RANK[rollup]
