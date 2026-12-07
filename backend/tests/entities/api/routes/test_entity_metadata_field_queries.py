"""``GET /entities`` and ``GET /entities/facets`` filter, sort and count on metadata fields.

The schema of the entity type decides what may be queried: a ``field.<name>`` filter or a
``field.<name>`` sort needs one ``type``, and the field must be filterable (or sortable)
there. Everything else is a 400 that names the field, for the same reason the route refuses
unknown parameters: a filter it silently dropped would look like a filtered answer.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — triggers route registration
import pytest

LOCATION_CAPS = {
    "country": {"name": "country", "fieldType": "string", "filterable": True},
    "locationType": {"name": "locationType", "fieldType": "enum", "filterable": True},
    "population": {"name": "population", "fieldType": "number", "sortable": True},
    "address": {"name": "address", "fieldType": "string", "searchable": True},
}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")
    from routes import entity_query

    # The resolved fields are cached per container; each test starts cold.
    entity_query._fields_cache.clear()


def _event(path: str, multi: dict[str, list[str]]) -> dict:
    return {
        "httpMethod": "GET",
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": {k: v[-1] for k, v in multi.items()},
        "multiValueQueryStringParameters": multi,
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-1"}},
            "requestId": "test-req-id",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def _call(event):
    from api.handler import handler

    response = handler(event, MagicMock())
    return response["statusCode"], json.loads(response["body"]) if response.get("body") else {}


@pytest.fixture
def schema():
    """The location type and its compiled capabilities."""
    artifact = MagicMock()
    artifact.capabilities.return_value = LOCATION_CAPS
    with (
        patch("routes.entity_query._repository") as repo,
        patch("routes.entity_query._validator") as validator,
    ):
        # The major comes off the TYPE ROW (`resolvable_major`, projected from the block's
        # version events), so the test drives it there.
        row = {
            "entity_type_id": "location",
            "source_schema_id": "sch-system-entity-location",
            "resolvable_major": 2,
        }
        repo.get_entity_type_by_slug.side_effect = lambda _t, slug: (
            row if slug == "location" else None
        )
        repo.type_row = row
        validator.resolve_entity_artifact.return_value = artifact
        yield validator


@pytest.fixture
def listing():
    with (
        patch("routes.list_entities.get_current_context") as ctx,
        patch("routes.list_entities.browse_entities") as browse,
        patch("routes.list_entities.search_entities") as search,
        patch("routes.list_entities._repository") as repo,
        patch("routes.list_entities.link_totals_many", return_value={}),
        patch("routes.thumbnail_resolution.asset_link_art", return_value={}),
    ):
        ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        browse.return_value = ([], None)
        search.return_value = []
        repo.metadata_many.return_value = {}
        repo.list_entity_types.return_value = []
        yield browse, search


class TestListFilters:
    def test_a_field_filter_reaches_browse_typed_and_validated(self, schema, listing):
        browse, _ = listing
        status, body = _call(
            _event(
                "/entities",
                {"type": ["location"], "field.country": ["France", "Spain"]},
            )
        )
        assert status == 200, body
        kwargs = browse.call_args.kwargs
        assert kwargs["field_filters"] == {"country": ["France", "Spain"]}
        assert set(kwargs["fields"]) == {"country", "locationType", "population"}
        assert kwargs["entity_type"] == "location"
        # Capabilities come from the schema's newest published major.
        schema.resolve_entity_artifact.assert_called_with(
            "tenant-1", "sch-system-entity-location", 2
        )

    def test_a_field_sort_reaches_browse(self, schema, listing):
        browse, _ = listing
        status, _ = _call(
            _event("/entities", {"type": ["location"], "sort": ["-field.population"]})
        )
        assert status == 200
        sort = browse.call_args.kwargs["sort"]
        assert (sort.key, sort.direction) == ("field.population", "desc")

    def test_search_mode_takes_the_same_filters(self, schema, listing):
        _, search = listing
        status, _ = _call(
            _event("/entities", {"type": ["location"], "q": ["ly"], "field.country": ["France"]})
        )
        assert status == 200
        assert search.call_args.kwargs["field_filters"] == {"country": ["France"]}

    def test_a_builtin_sort_needs_no_type_or_schema(self, schema, listing):
        browse, _ = listing
        status, _ = _call(_event("/entities", {"sort": ["name"]}))
        assert status == 200
        assert browse.call_args.kwargs["sort"].key == "name"
        schema.resolve_entity_artifact.assert_not_called()

    def test_without_a_field_query_the_call_is_unchanged(self, schema, listing):
        browse, _ = listing
        _call(_event("/entities", {"type": ["location"]}))
        assert not {"field_filters", "fields", "sort"} & set(browse.call_args.kwargs)
        schema.resolve_entity_artifact.assert_not_called()

    @pytest.mark.parametrize(
        ("query", "fragment"),
        [
            ({"field.country": ["France"]}, "exactly one entity type"),
            ({"type": ["location"], "field.address": ["x"]}, "'address' is not a filterable"),
            ({"type": ["location"], "sort": ["field.country"]}, "'country' is not a sortable"),
            ({"type": ["location"], "sort": ["popularity"]}, "unknown sort"),
            ({"type": ["nope"], "field.country": ["France"]}, "unknown entity type"),
        ],
    )
    def test_refusals_are_400s_that_name_the_problem(self, schema, listing, query, fragment):
        status, body = _call(_event("/entities", query))
        assert status == 400, body
        assert fragment in json.dumps(body)

    def test_without_an_artifact_the_capabilities_document_is_used(self, schema, listing):
        """System types have no V2 block; the document carries the same flags."""
        browse, _ = listing
        schema.resolve_entity_artifact.return_value = None
        document = {
            "country": {"fieldType": "enum", "filterable": True, "sortable": False},
            "name": {"fieldType": "string", "filterable": True, "sortable": True},
            "identityKind": {"fieldType": "enum", "filterable": True, "sortable": False},
        }
        with patch("routes.entity_query.type_capabilities_from_document", return_value=document):
            status, body = _call(
                _event("/entities", {"type": ["location"], "field.country": ["France"]})
            )
            assert status == 200, body
            assert set(browse.call_args.kwargs["fields"]) == {"country"}
            # Attributes of the entity itself are not metadata fields.
            status, body = _call(
                _event("/entities", {"type": ["location"], "field.identityKind": ["x"]})
            )
            assert status == 400

    def test_the_resolution_is_cached_so_a_missing_artifact_is_not_fetched_each_time(
        self, schema, listing
    ):
        """Test deployment: every field query paid a 404 then the document read (about 600 ms)."""
        schema.resolve_entity_artifact.return_value = None
        document = {"country": {"fieldType": "enum", "filterable": True, "sortable": False}}
        with patch(
            "routes.entity_query.type_capabilities_from_document", return_value=document
        ) as read:
            for _ in range(3):
                status, _ = _call(
                    _event("/entities", {"type": ["location"], "field.country": ["France"]})
                )
                assert status == 200
        assert schema.resolve_entity_artifact.call_count == 1
        assert read.call_count == 1

    def test_a_new_major_is_resolved_at_once_and_an_old_entry_expires(
        self, schema, listing, monkeypatch
    ):
        from routes import entity_query

        query = {"type": ["location"], "field.country": ["France"]}
        _call(_event("/entities", query))
        entity_query._repository.type_row["resolvable_major"] = 3
        _call(_event("/entities", query))
        assert [c.args[2] for c in schema.resolve_entity_artifact.call_args_list] == [2, 3]
        clock = [entity_query.time.monotonic() + entity_query._FIELDS_TTL_SECONDS + 1]
        monkeypatch.setattr(entity_query.time, "monotonic", lambda: clock[0])
        _call(_event("/entities", query))
        assert schema.resolve_entity_artifact.call_count == 3

    def test_a_row_with_no_recorded_major_reads_major_one(self, schema, listing):
        from routes import entity_query

        entity_query._repository.type_row.pop("resolvable_major")
        _call(_event("/entities", {"type": ["location"], "field.country": ["France"]}))
        assert schema.resolve_entity_artifact.call_args.args[2] == 1

    def test_the_route_never_reads_schema_pointers(self, schema, listing):
        """The major is a type-row attribute; no per-schema pointer query on a list read."""
        from routes import entity_query

        _call(_event("/entities", {"type": ["location"], "field.country": ["France"]}))
        entity_query._repository.latest_schema_major.assert_not_called()

    def test_an_unavailable_schema_is_not_cached(self, schema, listing):
        schema.resolve_entity_artifact.return_value = None
        query = {"type": ["location"], "field.country": ["F"]}
        with patch("routes.entity_query.type_capabilities_from_document", return_value=None):
            assert _call(_event("/entities", query))[0] == 503
        with patch(
            "routes.entity_query.type_capabilities_from_document",
            return_value={"country": {"fieldType": "enum", "filterable": True}},
        ):
            assert _call(_event("/entities", query))[0] == 200

    def test_an_unresolvable_schema_is_a_503_not_a_wrong_answer(self, schema, listing):
        schema.resolve_entity_artifact.return_value = None
        with patch("routes.entity_query.type_capabilities_from_document", return_value=None):
            status, body = _call(
                _event("/entities", {"type": ["location"], "field.country": ["F"]})
            )
        assert status == 503
        assert "SCHEMA_UNAVAILABLE" in json.dumps(body)

    def test_a_cursor_from_another_field_query_is_refused(self, schema, listing):
        from routes.browse_cursor import browse_binding, encode_browse_cursor
        from routes.list_entities import _BROWSE_ORDER

        cursor = encode_browse_cursor(
            ["2026-11-17T00:00:00Z", "e1"],
            binding=browse_binding(
                "tenant-1", "user-1", {"type": "location", "_order": _BROWSE_ORDER}
            ),
        )
        status, _ = _call(
            _event(
                "/entities",
                {"type": ["location"], "cursor": [cursor], "field.country": ["France"]},
            )
        )
        assert status == 400


class TestFacets:
    @pytest.fixture
    def facets(self):
        with (
            patch("routes.entity_facets.get_current_context") as ctx,
            patch("routes.entity_facets.entity_facet_counts") as counts,
            patch("routes.entity_facets.entity_field_facets") as by_field,
        ):
            ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
            counts.return_value = {
                "total": 3,
                "by_type": [{"entity_type_id": "location", "count": 3}],
            }
            by_field.return_value = {
                "total": 2,
                "fields": {
                    "country": [{"value": "France", "count": 2}],
                    "locationType": [{"value": "City", "count": 1}],
                },
            }
            yield by_field

    def test_with_a_type_the_fields_and_their_counts_are_listed(self, schema, facets):
        status, body = _call(
            _event("/entities/facets", {"type": ["location"], "field.country": ["France"]})
        )
        assert status == 200, body
        data = body["data"]
        assert data["entityType"] == "location" and data["matching"] == 2
        by_name = {f["name"]: f for f in data["fields"]}
        assert by_name["country"]["values"] == [{"value": "France", "count": 2}]
        assert by_name["population"] == {
            "name": "population",
            "type": "number",
            "filterable": False,
            "sortable": True,
            "values": [],
        }
        assert facets.call_args.kwargs["field_filters"] == {"country": ["France"]}

    def test_without_a_type_the_response_is_the_type_counts_only(self, schema, facets):
        status, body = _call(_event("/entities/facets", {}))
        assert status == 200
        assert body["data"]["total"] == 3 and body["data"].get("fields") is None
        facets.assert_not_called()

    def test_a_bad_field_filter_is_a_400(self, schema, facets):
        status, body = _call(_event("/entities/facets", {"type": ["location"], "field.x": ["1"]}))
        assert status == 400
        assert "'x' is not a filterable" in json.dumps(body)
