"""Unit tests for search_gateway.section_relationship_rows / section_asset_rows.

The OpenSearch client is mocked (fake-client style of the context_summary
suite); assertions pin the count=list contract: the row queries carry the
SAME filter shapes as ``context_summary_counts``' halves (asserted by
equality against the counts bodies built for the same inputs), NO tombstone
filter anywhere, the sort whitelist mapping + the ``relationship_id
asc`` tiebreak (deterministic search_after), ``search_after`` threading,
``size``/``track_total_hits``, full-page → next cursor / short page → None,
``predicates.{field}`` terms, the assetType term, and the absent-index
degrade to ``([], None, 0)``.
"""

from unittest.mock import MagicMock, patch

import pytest

_T = "tnt_0123456789abcdef"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


@pytest.fixture
def mock_client():
    client = MagicMock()
    with patch("infra.search_gateway._client", return_value=client):
        yield client


def _hit(i: int, **source_extra) -> dict:
    source = {"relationship_id": f"rel-{i}", "created_at": f"2026-01-0{i + 1}T00:00:00Z"}
    source.update(source_extra)
    return {"_source": source, "sort": [1700000000000 + i, f"rel-{i}"]}


def _search_response(n: int = 2, total: int = 37) -> dict:
    return {"hits": {"total": {"value": total}, "hits": [_hit(i) for i in range(n)]}}


def _msearch_response() -> dict:
    """Minimal valid counts response so context_summary_counts can run."""
    return {
        "responses": [
            {"hits": {"total": {"value": 0}}, "aggregations": {}},
            {"hits": {"total": {"value": 0}}, "aggregations": {}},
        ]
    }


def _search_body(mock_client) -> dict:
    return mock_client.search.call_args.kwargs["body"]


def _filters(body: dict) -> list:
    """The caller's filters: content_indexes nests the caller's query under ``bool.must``."""
    return body["query"]["bool"]["must"][0]["bool"]["filter"]


_ASSET_EDGE = {"term": {"source_type": "asset"}}
_ENTITY_EDGE = {"bool": {"must_not": [_ASSET_EDGE]}}


# ---------------------------------------------------------------------------
# Relationship rows — query shape (count=list with the summary's halves)
# ---------------------------------------------------------------------------


class TestRelationshipRowsQuery:
    def test_single_index_qualified_search(self, mock_client):
        from infra.search_gateway import section_relationship_rows

        mock_client.search.return_value = _search_response()

        section_relationship_rows(_T, "ent-1", "partOf", "outgoing", page_size=25)

        assert mock_client.search.call_count == 1
        assert mock_client.msearch.call_count == 0
        kwargs = mock_client.search.call_args.kwargs
        # The tenant's read alias, scoped by content_indexes to the relationship kind.
        assert kwargs["index"] == f"entities_{_T}_read"
        assert kwargs["body"]["query"]["bool"]["filter"] == [
            {"term": {"tenant_id": _T}},
            {"term": {"document_kind": "relationship"}},
        ]

    def test_outgoing_filters_tenant_source_and_type_exactly(self, mock_client):
        from infra.search_gateway import section_relationship_rows

        mock_client.search.return_value = _search_response()

        section_relationship_rows(_T, "ent-1", "partOf", "outgoing", page_size=25)

        filters = _filters(_search_body(mock_client))
        assert filters == [
            _ENTITY_EDGE,
            {"term": {"source_id": "ent-1"}},
            {"term": {"relationship_type": "partOf"}},
        ]

    def test_incoming_filters_target_side(self, mock_client):
        from infra.search_gateway import section_relationship_rows

        mock_client.search.return_value = _search_response()

        section_relationship_rows(_T, "ent-1", "partOf", "incoming", page_size=25)

        filters = _filters(_search_body(mock_client))
        assert filters == [
            _ENTITY_EDGE,
            {"term": {"target_id": "ent-1"}},
            {"term": {"relationship_type": "partOf"}},
        ]

    @pytest.mark.parametrize(
        "direction,agg_key", [("outgoing", "outgoing"), ("incoming", "incoming")]
    )
    def test_filters_match_context_summary_counts_half_shapes(
        self, mock_client, direction, agg_key
    ):
        """THE count=list pin: for the same inputs, the row query's
        terms are byte-equal to the counts body's half — tenant term equals the
        counts query filter, the direction term equals the direction agg's
        filter, and the type term targets the field the terms agg buckets on.
        A drift here means a section's total stops matching its summary badge.
        """
        from infra.search_gateway import context_summary_counts, section_relationship_rows

        mock_client.msearch.return_value = _msearch_response()
        mock_client.search.return_value = _search_response()

        context_summary_counts(_T, "ent-1")
        section_relationship_rows(_T, "ent-1", "partOf", direction, page_size=25)

        counts_rel_body = mock_client.msearch.call_args.kwargs["body"][1]
        row_filters = _filters(_search_body(mock_client))

        assert row_filters[0] == _filters(counts_rel_body)[0]  # entity-edge term
        assert row_filters[1] == counts_rel_body["aggs"][agg_key]["filter"]  # direction term
        agg_field = counts_rel_body["aggs"][agg_key]["aggs"]["types"]["terms"]["field"]
        assert row_filters[2] == {"term": {agg_field: "partOf"}}  # type term on the agg's field

    def test_no_tombstone_filter_anywhere(self, mock_client):
        """Dangling targets render as tombstone rows — never filtered."""
        from infra.search_gateway import section_relationship_rows

        mock_client.search.return_value = _search_response()

        section_relationship_rows(_T, "ent-1", "partOf", "outgoing", page_size=25)

        assert "tombstone" not in str(_search_body(mock_client))

    def test_invalid_direction_raises_value_error(self, mock_client):
        from infra.search_gateway import section_relationship_rows

        with pytest.raises(ValueError, match="direction"):
            section_relationship_rows(_T, "ent-1", "partOf", "sideways", page_size=25)
        assert mock_client.search.call_count == 0


# ---------------------------------------------------------------------------
# Sort + paging mechanics (shared via _section_rows; pinned per reader)
# ---------------------------------------------------------------------------


class TestRelationshipSortAndPaging:
    def test_default_sort_created_at_with_relationship_id_tiebreak(self, mock_client):
        from infra.search_gateway import section_relationship_rows

        mock_client.search.return_value = _search_response()

        section_relationship_rows(_T, "ent-1", "partOf", "outgoing", page_size=25)

        body = _search_body(mock_client)
        assert body["sort"] == [
            {"created_at": {"order": "desc"}},
            {"relationship_id": {"order": "asc"}},
        ]
        assert body["size"] == 25
        assert body["track_total_hits"] is True
        assert "search_after" not in body

    @pytest.mark.parametrize(
        "direction,expected_path",
        [
            ("outgoing", "target_display.title.keyword"),
            ("incoming", "source_display.title.keyword"),
        ],
    )
    def test_title_sort_maps_to_counterpart_side_keyword(
        self, mock_client, direction, expected_path
    ):
        from infra.search_gateway import section_relationship_rows

        mock_client.search.return_value = _search_response()

        section_relationship_rows(
            _T,
            "ent-1",
            "partOf",
            direction,
            sort_field="title",
            sort_order="asc",
            page_size=25,
        )

        assert _search_body(mock_client)["sort"] == [
            {expected_path: {"order": "asc"}},
            {"relationship_id": {"order": "asc"}},
        ]

    def test_unknown_sort_field_raises_value_error(self, mock_client):
        from infra.search_gateway import section_relationship_rows

        with pytest.raises(ValueError, match="sort_field"):
            section_relationship_rows(
                _T,
                "ent-1",
                "partOf",
                "outgoing",
                sort_field="name",
                page_size=25,
            )
        assert mock_client.search.call_count == 0

    def test_search_after_threads_into_body(self, mock_client):
        from infra.search_gateway import section_relationship_rows

        mock_client.search.return_value = _search_response()

        section_relationship_rows(
            _T,
            "ent-1",
            "partOf",
            "outgoing",
            page_size=25,
            search_after=[1700000000000, "rel-0"],
        )

        assert _search_body(mock_client)["search_after"] == [1700000000000, "rel-0"]

    def test_full_page_returns_last_hits_sort_as_next(self, mock_client):
        from infra.search_gateway import section_relationship_rows

        mock_client.search.return_value = _search_response(n=2, total=37)

        rows, next_search_after, total = section_relationship_rows(
            _T, "ent-1", "partOf", "outgoing", page_size=2
        )

        assert [r["relationship_id"] for r in rows] == ["rel-0", "rel-1"]
        assert next_search_after == [1700000000001, "rel-1"]
        assert total == 37

    def test_short_page_returns_no_next(self, mock_client):
        from infra.search_gateway import section_relationship_rows

        mock_client.search.return_value = _search_response(n=2, total=2)

        _, next_search_after, _ = section_relationship_rows(
            _T, "ent-1", "partOf", "outgoing", page_size=25
        )

        assert next_search_after is None

    def test_index_not_found_degrades_to_empty(self, mock_client):
        """Projection not yet provisioned → degrade honestly, never 500."""
        from infra.search_gateway import section_relationship_rows

        mock_client.search.side_effect = Exception(
            "NotFoundError(404, 'index_not_found_exception', 'no such index')"
        )

        assert section_relationship_rows(_T, "ent-1", "partOf", "outgoing", page_size=25) == (
            [],
            None,
            0,
        )

    def test_unrelated_error_raises(self, mock_client):
        from infra.search_gateway import section_relationship_rows

        mock_client.search.side_effect = Exception("connection refused")

        with pytest.raises(Exception, match="connection refused"):
            section_relationship_rows(_T, "ent-1", "partOf", "outgoing", page_size=25)


# ---------------------------------------------------------------------------
# Asset rows — query shape (count=list with the summary's asset half)
# ---------------------------------------------------------------------------


class TestAssetRowsQuery:
    def test_single_index_qualified_search(self, mock_client):
        from infra.search_gateway import section_asset_rows

        mock_client.search.return_value = _search_response()

        section_asset_rows(_T, "ent-1", page_size=25)

        assert mock_client.search.call_count == 1
        assert mock_client.search.call_args.kwargs["index"] == f"entities_{_T}_read"

    def test_base_filters_match_context_summary_counts_asset_half(self, mock_client):
        """Count=list: with no chip filters, the row query's filter array
        is byte-equal to the counts body's asset-half filter array."""
        from infra.search_gateway import context_summary_counts, section_asset_rows

        mock_client.msearch.return_value = _msearch_response()
        mock_client.search.return_value = _search_response()

        context_summary_counts(_T, "ent-1")
        section_asset_rows(_T, "ent-1", page_size=25)

        counts_links_body = mock_client.msearch.call_args.kwargs["body"][3]
        row_filters = _filters(_search_body(mock_client))

        assert row_filters == _filters(counts_links_body)

    def test_asset_type_adds_term_on_the_counts_agg_field(self, mock_client):
        """The fixed type-filter chip filters the SAME field the by_type agg
        buckets on — a chip's rows always match its badge count."""
        from infra.search_gateway import context_summary_counts, section_asset_rows

        mock_client.msearch.return_value = _msearch_response()
        mock_client.search.return_value = _search_response()

        context_summary_counts(_T, "ent-1")
        section_asset_rows(_T, "ent-1", asset_type="video", page_size=25)

        counts_links_body = mock_client.msearch.call_args.kwargs["body"][3]
        agg_field = counts_links_body["aggs"]["by_type"]["terms"]["field"]
        row_filters = _filters(_search_body(mock_client))

        assert agg_field == "source_display.type"
        assert row_filters[2] == {"term": {agg_field: "video"}}

    def test_predicates_become_flat_object_terms(self, mock_client):
        from infra.search_gateway import section_asset_rows

        mock_client.search.return_value = _search_response()

        section_asset_rows(
            _T,
            "ent-1",
            predicates={"scene": "night", "camera": "A"},
            page_size=25,
        )

        filters = _filters(_search_body(mock_client))
        assert {"term": {"predicates.scene": "night"}} in filters
        assert {"term": {"predicates.camera": "A"}} in filters

    def test_no_chip_filters_means_exactly_two_terms(self, mock_client):
        from infra.search_gateway import section_asset_rows

        mock_client.search.return_value = _search_response()

        section_asset_rows(_T, "ent-1", page_size=25)

        assert len(_filters(_search_body(mock_client))) == 2

    def test_no_tombstone_filter_anywhere(self, mock_client):
        from infra.search_gateway import section_asset_rows

        mock_client.search.return_value = _search_response()

        section_asset_rows(
            _T,
            "ent-1",
            asset_type="video",
            predicates={"scene": "night"},
            page_size=25,
        )

        assert "tombstone" not in str(_search_body(mock_client))

    def test_title_sort_maps_to_asset_display_keyword(self, mock_client):
        from infra.search_gateway import section_asset_rows

        mock_client.search.return_value = _search_response()

        section_asset_rows(_T, "ent-1", sort_field="title", sort_order="asc", page_size=25)

        assert _search_body(mock_client)["sort"] == [
            {"source_display.title.keyword": {"order": "asc"}},
            {"relationship_id": {"order": "asc"}},
        ]

    def test_paging_mechanics_full_and_short_page(self, mock_client):
        from infra.search_gateway import section_asset_rows

        mock_client.search.return_value = _search_response(n=3, total=9)
        rows, next_search_after, total = section_asset_rows(_T, "ent-1", page_size=3)
        assert len(rows) == 3
        assert next_search_after == [1700000000002, "rel-2"]
        assert total == 9

        mock_client.search.return_value = _search_response(n=1, total=1)
        _, next_search_after, _ = section_asset_rows(_T, "ent-1", page_size=3)
        assert next_search_after is None

    def test_search_after_threads_into_body(self, mock_client):
        from infra.search_gateway import section_asset_rows

        mock_client.search.return_value = _search_response()

        section_asset_rows(_T, "ent-1", page_size=25, search_after=[1700000000002, "rel-2"])

        assert _search_body(mock_client)["search_after"] == [1700000000002, "rel-2"]

    def test_index_not_found_degrades_to_empty(self, mock_client):
        from infra.search_gateway import section_asset_rows

        mock_client.search.side_effect = Exception(
            "NotFoundError(404, 'index_not_found_exception', 'no such index')"
        )

        assert section_asset_rows(_T, "ent-1", page_size=25) == ([], None, 0)


class TestAssetRowsWordSearch:
    def test_search_matches_source_search_text_with_every_word(self, mock_client):
        from infra.search_gateway import section_asset_rows

        mock_client.search.return_value = _search_response()

        section_asset_rows(_T, "ent-1", page_size=25, search="sunset beach")

        inner = _search_body(mock_client)["query"]["bool"]["must"][0]["bool"]
        assert inner["must"] == [
            {"match": {"source_search_text": {"query": "sunset beach", "operator": "and"}}}
        ]

    def test_blank_search_adds_no_text_clause(self, mock_client):
        from infra.search_gateway import section_asset_rows

        mock_client.search.return_value = _search_response()

        section_asset_rows(_T, "ent-1", page_size=25, search="   ")

        assert "must" not in _search_body(mock_client)["query"]["bool"]["must"][0]["bool"]


# ---------------------------------------------------------------------------
# Two-hop rows — relationshipProfile.via
# ---------------------------------------------------------------------------


def _first_hop_hit(i: int) -> dict:
    """A FIRST-hop doc: production scene --represents--> the page scene (incoming)."""
    return {
        "_source": {
            "relationship_id": f"rel-rep-{i}",
            "source_id": f"pscn-{i}",
            "target_id": "nscn-1",
            "source_display": {"title": f"Production {i}", "type": "production-scene"},
        },
        "sort": [1700000000000 + i, f"rel-rep-{i}"],
    }


class TestViaRows:
    def test_two_bounded_searches_the_second_over_the_first_hops_counterparts(self, mock_client):
        from infra.search_gateway import VIA_FIRST_HOP_LIMIT, section_via_rows

        mock_client.search.side_effect = [
            {"hits": {"total": {"value": 2}, "hits": [_first_hop_hit(1), _first_hop_hit(2)]}},
            _search_response(n=1, total=1),
        ]

        page = section_via_rows(
            _T,
            "nscn-1",
            "represents",
            "incoming",
            "uses-location",
            "outgoing",
            page_size=25,
            counterpart_types=["location"],
        )

        assert mock_client.search.call_count == 2
        first = mock_client.search.call_args_list[0].kwargs["body"]
        # The first hop is the one-hop section's own filters, oldest first, bounded.
        assert first["size"] == VIA_FIRST_HOP_LIMIT
        assert {"term": {"target_id": "nscn-1"}} in _filters(first)
        assert {"term": {"relationship_type": "represents"}} in _filters(first)
        assert first["sort"][0] == {"created_at": {"order": "asc"}}

        second = mock_client.search.call_args_list[1].kwargs["body"]
        filters = _filters(second)
        assert {"terms": {"source_id": ["pscn-1", "pscn-2"]}} in filters
        assert {"term": {"relationship_type": "uses-location"}} in filters
        # counterpartTypes narrows the SECOND hop's far side.
        assert {"terms": {"target_display.type": ["location"]}} in filters
        # The page entity is never its own second-hop counterpart.
        inner = second["query"]["bool"]["must"][0]["bool"]
        assert inner["must_not"] == [{"term": {"target_id": "nscn-1"}}]
        assert second["size"] == 25

        assert page.total == 1
        assert set(page.intermediates) == {"pscn-1", "pscn-2"}
        assert page.intermediates["pscn-1"]["title"] == "Production 1"
        assert page.first_hop_truncated is False

    def test_an_empty_first_hop_issues_no_second_query(self, mock_client):
        from infra.search_gateway import section_via_rows

        mock_client.search.return_value = {"hits": {"total": {"value": 0}, "hits": []}}

        page = section_via_rows(
            _T,
            "nscn-1",
            "represents",
            "incoming",
            "uses-location",
            "outgoing",
            page_size=25,
        )

        assert mock_client.search.call_count == 1
        assert (page.rows, page.total, page.intermediates) == ([], 0, {})

    def test_more_first_hop_counterparts_than_the_limit_is_reported(self, mock_client):
        from infra.search_gateway import section_via_rows

        mock_client.search.side_effect = [
            {"hits": {"total": {"value": 250}, "hits": [_first_hop_hit(1)]}},
            _search_response(n=0, total=0),
        ]

        page = section_via_rows(
            _T,
            "nscn-1",
            "represents",
            "incoming",
            "uses-location",
            "outgoing",
            page_size=25,
        )

        assert page.first_hop_truncated is True

    def test_an_unknown_direction_is_refused(self, mock_client):
        from infra.search_gateway import section_via_rows

        with pytest.raises(ValueError):
            section_via_rows(
                _T,
                "nscn-1",
                "represents",
                "incoming",
                "uses-location",
                "sideways",
                page_size=25,
            )
        assert mock_client.search.call_count == 0
