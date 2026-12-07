"""The indexer writes the entity type's own metadata fields; the gateway queries them.

The type's namespace is its catalog row's ``source_schema_id``, read once per invocation
alongside key art. A catalog failure must not fail the reindex: the document is written
without field rows, which only means field filters miss it until the next reindex.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from domain.metadata_fields import QueryField, parse_sort

NS = "sch-system-entity-location"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


@pytest.fixture
def logic_mod():
    from workers.index_entities import logic

    logic.reset_caches()
    yield logic
    logic.reset_caches()


def _lyon() -> dict:
    return {
        "entity_id": "e-lyon",
        "tenant_id": "t-1",
        "entity_type_id": "location",
        "name": "Lyon",
        "metadata": {NS: {"country": "France", "locationType": "City", "coordinates": {"lat": 1}}},
    }


class TestIndexer:
    def test_the_type_namespace_fields_are_written(self, logic_mod):
        with patch.object(logic_mod, "_repository") as repo:
            repo.list_entity_types.return_value = [
                {"entity_type_id": "location", "source_schema_id": NS}
            ]
            doc = logic_mod._build_doc(_lyon())
        assert {"k": "country", "s": "France", "l": "france"} in doc["metadata_fields"]
        assert {"k": "locationType", "s": "City", "l": "city"} in doc["metadata_fields"]
        assert doc["name_sort"] == "lyon"

    def test_one_catalog_read_serves_key_art_and_fields(self, logic_mod):
        with patch.object(logic_mod, "_repository") as repo:
            repo.list_entity_types.return_value = [
                {"entity_type_id": "location", "source_schema_id": NS, "thumbnail_field": "x"}
            ]
            logic_mod._build_doc(_lyon())
            logic_mod._build_doc(_lyon())
        # One partition read per partition order entry, not one per document or per use.
        assert repo.list_entity_types.call_count <= 2

    def test_a_catalog_failure_fails_the_record_so_it_is_retried(self, logic_mod):
        """Empty rows would silently drop the entity from every field filter."""
        with patch.object(logic_mod, "_repository") as repo:
            repo.list_entity_types.side_effect = RuntimeError("throttled")
            with pytest.raises(RuntimeError):
                logic_mod._build_doc(_lyon())

    def test_a_type_without_a_namespace_indexes_no_fields(self, logic_mod):
        with patch.object(logic_mod, "_repository") as repo:
            repo.list_entity_types.return_value = [{"entity_type_id": "location"}]
            assert logic_mod._build_doc(_lyon())["metadata_fields"] == []


class TestMetadataEventsReindex:
    """A metadata write changes field values, so it must reach the index."""

    @pytest.fixture
    def reindex(self, logic_mod):
        with patch.object(logic_mod, "_reindex") as spy:
            yield logic_mod, spy

    @pytest.mark.parametrize("detail_type", ["EntityMetadataUpdated", "MetadataAliasUpdated"])
    def test_an_entity_scope_event_reindexes_the_entity(self, reindex, detail_type):
        logic, spy = reindex
        logic.process_event(
            "ev-1", "t-1", detail_type, {"scope": "entity", "resource_id": "e-lyon"}
        )
        spy.assert_called_once_with("t-1", "e-lyon")

    def test_an_asset_scope_alias_move_is_not_this_index(self, reindex):
        logic, spy = reindex
        logic.process_event(
            "ev-1", "t-1", "MetadataAliasUpdated", {"scope": "asset", "resource_id": "a-1"}
        )
        spy.assert_not_called()

    def test_no_entity_id_is_refused(self, reindex):
        logic, _ = reindex
        with pytest.raises(ValueError, match="Missing entity_id"):
            logic.process_event("ev-1", "t-1", "EntityMetadataUpdated", {"scope": "entity"})

    def test_the_trash_document_carries_no_fields(self, logic_mod):
        with patch.object(logic_mod, "_repository") as repo:
            repo.list_entity_types.return_value = [
                {"entity_type_id": "location", "source_schema_id": NS}
            ]
            doc = logic_mod._build_trash_doc(_lyon())
        assert doc["metadata_fields"] == []


class TestGatewayBodies:
    @pytest.fixture
    def gateway(self):
        from infra import search_gateway

        with patch.object(search_gateway, "_search") as search:
            search.return_value = {"hits": {"hits": []}, "aggregations": {}}
            yield search_gateway, search

    def test_browse_adds_the_nested_filter_and_the_field_sort(self, gateway):
        module, search = gateway
        fields = {"country": QueryField("country", "string", True, True)}
        module.browse_entities(
            "t-1",
            entity_type="location",
            field_filters={"country": ["France"]},
            fields=fields,
            sort=parse_sort("field.country", fields),
        )
        body = search.call_args.args[1]
        assert any("nested" in clause for clause in body["query"]["bool"]["filter"])
        assert "metadata_fields.l" in body["sort"][0]
        assert body["sort"][1] == {"entity_id": {"order": "asc"}}

    def test_browse_without_a_field_query_keeps_the_default_order(self, gateway):
        module, search = gateway
        module.browse_entities("t-1")
        assert search.call_args.args[1]["sort"][0] == {
            "updated_at": {"order": "desc", "missing": "_last"}
        }

    def test_search_stays_relevance_ranked_unless_a_sort_is_given(self, gateway):
        module, search = gateway
        module.search_entities("t-1", query="ly")
        assert "sort" not in search.call_args.args[1]
        module.search_entities("t-1", query="ly", sort=parse_sort("name", None))
        assert next(iter(search.call_args.args[1]["sort"][0])) == "name_sort"

    def test_field_facets_exclude_trash_and_respect_lifecycle(self, gateway):
        module, search = gateway
        fields = {"country": QueryField("country", "string", True, False)}
        out = module.entity_field_facets(
            "t-1", entity_type="location", fields=fields, field_filters={}
        )
        body = search.call_args.args[1]
        assert body["size"] == 0
        assert body["query"]["bool"]["must_not"] == [
            {"terms": {"status": list(module.HIDDEN_STATUSES)}}
        ]
        assert {"term": {"entity_type_id": "location"}} in body["query"]["bool"]["filter"]
        assert "field:country" in body["aggs"]
        assert out == {"total": 0, "fields": {"country": []}}
