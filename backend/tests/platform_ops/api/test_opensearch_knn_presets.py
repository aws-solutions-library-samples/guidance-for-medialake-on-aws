"""Unit tests for the k-NN OpenSearch console preset tools.

These presets are the operator's read-only window onto the vector (k-NN) corpus:
plugin-wide native-memory/cache/circuit-breaker counters, the ``vec-osm-*`` index
list, and the per-index stats+settings+mapping that carry the creation-time-only
geometry. The tests pin *which* OpenSearch calls each preset makes, because the
value of these tools is entirely in hitting the right endpoints — a k-NN stats
tool that quietly calls ``cluster.health`` would look fine and tell an operator
nothing.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from services import opensearch_console


@pytest.fixture
def fake_client(monkeypatch) -> MagicMock:
    """A stand-in OpenSearch client wired into ``run_preset`` via ``_client``."""
    client = MagicMock()
    client.transport.perform_request.return_value = {"_nodes": {"total": 2}, "nodes": {}}
    client.cat.indices.return_value = [{"index": "vec-osm-0001-r001"}]
    client.indices.stats.return_value = {"indices": {"vec-osm-0001-r001": {}}}
    client.indices.get_settings.return_value = {"vec-osm-0001-r001": {"settings": {}}}
    client.indices.get_mapping.return_value = {"vec-osm-0001-r001": {"mappings": {}}}
    monkeypatch.setattr(opensearch_console, "_client", lambda: client)
    return client


class TestPresetRegistry:
    def test_the_three_knn_presets_are_registered(self):
        ids = {tool["id"] for tool in opensearch_console.list_presets()}
        assert {"knn_stats", "knn_indexes", "knn_index_stats"} <= ids

    def test_knn_index_stats_declares_a_required_index_parameter(self):
        tool = next(t for t in opensearch_console.list_presets() if t["id"] == "knn_index_stats")
        assert tool["parameters"][0]["name"] == "index"
        assert tool["parameters"][0]["required"] is True

    def test_the_cluster_wide_knn_presets_take_no_parameters(self):
        presets = {t["id"]: t for t in opensearch_console.list_presets()}
        assert presets["knn_stats"]["parameters"] == []
        assert presets["knn_indexes"]["parameters"] == []


class TestKnnStats:
    def test_it_calls_the_knn_plugin_stats_endpoint(self, fake_client: MagicMock):
        result = opensearch_console.run_preset("knn_stats", {})

        fake_client.transport.perform_request.assert_called_once_with("GET", "/_plugins/_knn/stats")
        assert result["ok"] is True
        assert "tookMs" in result


class TestKnnIndexes:
    def test_it_lists_only_vector_indexes(self, fake_client: MagicMock):
        result = opensearch_console.run_preset("knn_indexes", {})

        _, kwargs = fake_client.cat.indices.call_args
        assert kwargs["index"] == opensearch_console.VECTOR_INDEX_PATTERN == "vec-osm-*"
        assert kwargs["format"] == "json"
        # Tolerant of a cluster with no vector indexes yet — an empty list, not an error.
        assert kwargs["expand_wildcards"] == "open"
        assert result["result"] == {"indices": [{"index": "vec-osm-0001-r001"}]}


class TestKnnIndexStats:
    def test_it_returns_stats_settings_and_mapping_for_the_index(self, fake_client: MagicMock):
        result = opensearch_console.run_preset("knn_index_stats", {"index": "vec-osm-0001-read"})

        fake_client.indices.stats.assert_called_once()
        _, stats_kwargs = fake_client.indices.stats.call_args
        assert stats_kwargs["index"] == "vec-osm-0001-read"
        fake_client.indices.get_settings.assert_called_once_with(index="vec-osm-0001-read")
        fake_client.indices.get_mapping.assert_called_once_with(index="vec-osm-0001-read")

        payload: Any = result["result"]
        assert set(payload) == {"stats", "settings", "mappings"}

    def test_a_missing_index_parameter_is_rejected(self, fake_client: MagicMock):
        from shared_utilities.exceptions import ValidationError

        with pytest.raises(ValidationError):
            opensearch_console.run_preset("knn_index_stats", {})
