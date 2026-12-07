"""Entity metadata fields in the search projection: indexing, parsing and query bodies.

The entity-search index is shared by every tenant, so a type's fields are indexed as nested
``metadata_fields`` rows of one fixed shape. These tests pin the rules in
``domain/metadata_fields.py``: what gets indexed, which requests are refused, and the exact
OpenSearch clauses a filter, sort and facet request become.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from domain.metadata_fields import (
    FieldQueryError,
    QueryField,
    facet_aggregation,
    facet_buckets,
    field_filter_clauses,
    index_rows,
    kind_for_type,
    parse_field_filters,
    parse_sort,
    query_fields_from_capabilities,
    sort_clauses,
)

NS = "sch-system-entity-location"

LOCATION_FIELDS = {
    "country": QueryField("country", "string", True, False),
    "locationType": QueryField("locationType", "enum", True, False),
    "population": QueryField("population", "number", True, True),
    "capital": QueryField("capital", "boolean", True, False),
    "foundedOn": QueryField("foundedOn", "date", False, True),
}


class TestIndexRows:
    def test_only_the_type_namespace_scalars_are_indexed(self):
        metadata = {
            NS: {
                "country": "France",
                "population": Decimal("513275"),
                "capital": False,
                "coordinates": {"lat": 45.7, "lon": 4.8},
                "mapView": [4.7, 45.7, 4.9, 45.8],
            },
            "analysis.other": {"country": "Elsewhere"},
        }
        rows = index_rows(metadata, NS)
        assert {"k": "country", "s": "France", "l": "france"} in rows
        assert {"k": "population", "n": 513275.0} in rows
        assert {"k": "capital", "b": False} in rows
        # Another namespace is not the type's fields.
        assert not any(r.get("s") == "Elsewhere" for r in rows)
        # A geo point is an object and is skipped; a list of numbers indexes each value.
        assert not any(r["k"] == "coordinates" for r in rows)
        assert sum(1 for r in rows if r["k"] == "mapView") == 4

    def test_a_bool_is_not_indexed_as_a_number(self):
        assert index_rows({NS: {"capital": True}}, NS) == [{"k": "capital", "b": True}]

    def test_blank_and_long_strings_are_left_out(self):
        rows = index_rows({NS: {"a": "  ", "b": "x" * 300, "c": "ok"}}, NS)
        assert rows == [{"k": "c", "s": "ok", "l": "ok"}]

    def test_no_namespace_or_no_metadata_indexes_nothing(self):
        assert index_rows({NS: {"country": "France"}}, None) == []
        assert index_rows(None, NS) == []
        assert index_rows({NS: "not a map"}, NS) == []

    def test_rows_are_capped(self):
        rows = index_rows({NS: {"tags": [f"t{i}" for i in range(500)]}}, NS)
        assert len(rows) == 200


class TestCapabilities:
    def test_v1_name_keys_and_v2_block_keys_both_resolve(self):
        caps = {
            "country": {"filterable": True, "type": "string"},
            "blk-1:fld-2": {"name": "season", "fieldType": "number", "sortable": True},
            "notes": {"searchable": True},
        }
        fields = query_fields_from_capabilities(caps)
        assert set(fields) == {"country", "season"}
        assert fields["season"].kind == "n" and fields["season"].sortable
        assert fields["country"].kind == "s" and not fields["country"].sortable

    def test_entity_attributes_are_never_fields(self):
        caps = {k: {"filterable": True, "sortable": True} for k in ("name", "slug", "id")}
        caps["country"] = {"filterable": True}
        assert set(query_fields_from_capabilities(caps)) == {"country"}

    def test_kinds(self):
        assert kind_for_type("integer") == "n"
        assert kind_for_type("boolean") == "b"
        assert kind_for_type("date") == "s"
        assert kind_for_type(None) == "s"


class TestParseFilters:
    def test_repeated_values_are_an_or_and_values_are_typed(self):
        params = {
            "field.country": ["France", "Spain"],
            "field.population": ["100"],
            "field.capital": ["TRUE"],
            "type": ["location"],
        }
        out = parse_field_filters(params, LOCATION_FIELDS)
        assert out == {"country": ["France", "Spain"], "population": [100.0], "capital": [True]}

    def test_a_field_filter_needs_one_type(self):
        with pytest.raises(FieldQueryError, match="exactly one entity type"):
            parse_field_filters({"field.country": ["France"]}, None)

    @pytest.mark.parametrize(
        ("params", "message"),
        [
            ({"field.nope": ["x"]}, "'nope' is not a filterable field"),
            ({"field.foundedOn": ["2020"]}, "'foundedOn' is not a filterable field"),
            ({"field.population": ["many"]}, "takes a number"),
            ({"field.capital": ["yes"]}, "takes true or false"),
            ({"field.country": [""]}, "has no value"),
        ],
    )
    def test_refusals_name_the_field(self, params, message):
        with pytest.raises(FieldQueryError, match=message):
            parse_field_filters(params, LOCATION_FIELDS)

    def test_too_many_filters_or_values(self):
        many = {f"field.f{i}": ["x"] for i in range(11)}
        fields = {f"f{i}": QueryField(f"f{i}", "string", True, False) for i in range(11)}
        with pytest.raises(FieldQueryError, match="at most 10 field filters"):
            parse_field_filters(many, fields)
        with pytest.raises(FieldQueryError, match="at most 50 values"):
            parse_field_filters({"field.country": [str(i) for i in range(51)]}, LOCATION_FIELDS)

    def test_no_field_params_is_no_filter(self):
        assert parse_field_filters({"type": ["location"]}, None) == {}


class TestParseSort:
    def test_builtin_sorts_need_no_type(self):
        spec = parse_sort("-name", None)
        assert (spec.key, spec.direction, spec.field) == ("name", "desc", None)
        assert spec.token == "-name"
        assert parse_sort("createdAt", None).direction == "asc"
        assert parse_sort(None, None) is None
        assert parse_sort("  ", None) is None

    def test_field_sort_must_be_sortable_on_the_one_type(self):
        spec = parse_sort("field.population", LOCATION_FIELDS)
        assert spec.field is LOCATION_FIELDS["population"]
        with pytest.raises(FieldQueryError, match="not a sortable field"):
            parse_sort("field.country", LOCATION_FIELDS)
        with pytest.raises(FieldQueryError, match="exactly one entity type"):
            parse_sort("field.population", None)
        with pytest.raises(FieldQueryError, match="unknown sort"):
            parse_sort("relevance", LOCATION_FIELDS)


class TestQueryBodies:
    def test_each_field_is_one_nested_clause_on_its_own_row(self):
        clauses = field_filter_clauses(
            {"country": ["France"], "population": [100.0]}, LOCATION_FIELDS
        )
        assert len(clauses) == 2
        country = next(c for c in clauses if "country" in str(c))
        inner = country["nested"]["query"]["bool"]["filter"]
        # Name and value in ONE nested row, so a value under another field cannot match.
        assert country["nested"]["path"] == "metadata_fields"
        assert {"term": {"metadata_fields.k": "country"}} in inner
        assert {"terms": {"metadata_fields.s": ["France"]}} in inner

    def test_builtin_sort_keeps_the_entity_id_tiebreaker(self):
        assert sort_clauses(parse_sort("-updatedAt", None)) == [
            {"updated_at": {"order": "desc", "missing": "_last"}},
            {"entity_id": {"order": "asc"}},
        ]
        assert next(iter(sort_clauses(parse_sort("name", None))[0])) == "name_sort"

    def test_field_sort_is_nested_on_the_named_row_and_puts_missing_last(self):
        asc, tiebreak = sort_clauses(parse_sort("field.population", LOCATION_FIELDS))
        body = asc["metadata_fields.n"]
        assert body["order"] == "asc" and body["mode"] == "min"
        assert body["nested"] == {
            "path": "metadata_fields",
            "filter": {"term": {"metadata_fields.k": "population"}},
        }
        assert body["missing"] > 1e300  # after every real value
        desc = sort_clauses(parse_sort("-field.population", LOCATION_FIELDS))[0]
        assert desc["metadata_fields.n"]["missing"] < -1e300
        assert desc["metadata_fields.n"]["mode"] == "max"
        assert tiebreak == {"entity_id": {"order": "asc"}}

    def test_a_string_field_sort_uses_a_concrete_missing_value(self):
        fields = {"country": QueryField("country", "string", False, True)}
        asc = sort_clauses(parse_sort("field.country", fields))[0]["metadata_fields.l"]
        desc = sort_clauses(parse_sort("-field.country", fields))[0]["metadata_fields.l"]
        assert asc["missing"] == "\U0010ffff" and desc["missing"] == ""


class TestFacets:
    def test_a_field_is_not_narrowed_by_its_own_selection(self):
        aggs = facet_aggregation(LOCATION_FIELDS, {"country": ["France"]})
        # Country's counts ignore the country selection ...
        assert aggs["field:country"]["filter"] == {"match_all": {}}
        # ... while every other field's counts apply it.
        assert "France" in str(aggs["field:locationType"]["filter"])
        assert "France" in str(aggs["matching"]["filter"])
        # A field that is only sortable has no value list.
        assert "field:foundedOn" not in aggs

    def test_buckets_count_entities_not_rows(self):
        response = {
            "matching": {"doc_count": 7},
            "field:country": {
                "rows": {
                    "named": {
                        "values": {
                            "buckets": [
                                {"key": "France", "doc_count": 9, "entities": {"doc_count": 5}}
                            ]
                        }
                    }
                }
            },
            "field:capital": {
                "rows": {
                    "named": {"values": {"buckets": [{"key": 1, "entities": {"doc_count": 2}}]}}
                }
            },
            "field:population": {
                "rows": {
                    "named": {"values": {"buckets": [{"key": 100, "entities": {"doc_count": 1}}]}}
                }
            },
        }
        out = facet_buckets(response, LOCATION_FIELDS)
        assert out["total"] == 7
        assert out["fields"]["country"] == [{"value": "France", "count": 5}]
        assert out["fields"]["capital"] == [{"value": True, "count": 2}]
        assert out["fields"]["population"] == [{"value": 100.0, "count": 1}]
        assert out["fields"]["locationType"] == []
