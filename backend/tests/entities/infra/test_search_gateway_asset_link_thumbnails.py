"""Unit tests for ``search_gateway.asset_link_art`` — the batch primary-asset
art (thumbnail + asset type) lookup behind entity cards.

The query BODY is what these pin, because the previous shape was wrong in a way no
result-level assertion could catch. It used two independent ``terms`` filters — one per
axis — which match the CROSS PRODUCT of the page's entities and the page's primary
assets. The post-filter loop discarded the mismatched pairs, so small pages looked
correct; but ``size`` is applied by OpenSearch *before* that loop runs, so on a page
where one asset is linked to many entities the legitimate (entity, its own primary)
docs could fall outside the window and those cards silently rendered a monogram.

Pairing the terms in the query is what makes the cap bound what it appears to bound.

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


def _hit(
    entity_id: str,
    asset_id: str,
    thumbnail: str | None,
    asset_type: str = "image",
    *,
    relationship_id: str = "rel-1",
    relationship_type: str = "contains-interview",
    metadata: dict | None = None,
) -> dict:
    return {
        "_source": {
            "target_id": entity_id,
            "source_id": asset_id,
            "source_display": {"thumbnail": thumbnail, "type": asset_type},
            "relationship_id": relationship_id,
            "relationship_type": relationship_type,
            "edge_metadata": metadata if metadata is not None else {},
        }
    }


class TestTheQueryMatchesExactPairs:
    def test_one_should_clause_per_pair_not_two_terms_filters(self, mock_client):
        from infra.search_gateway import asset_link_art

        mock_client.search.return_value = {"hits": {"hits": []}}

        asset_link_art(_T, {"e-1": "a-1", "e-2": "a-2"})

        body = mock_client.search.call_args.kwargs["body"]
        # Tenant and kind scoping stay hard filters (added by content_indexes).
        assert body["query"]["bool"]["filter"] == [
            {"term": {"tenant_id": _T}},
            {"term": {"document_kind": "relationship"}},
        ]
        bool_query = body["query"]["bool"]["must"][0]["bool"]
        # Only asset-sourced edges.
        assert bool_query["filter"] == [{"term": {"source_type": "asset"}}]
        # The pairs are `should` clauses with at least one required — NOT a pair of
        # `terms` filters, which is the cross-product shape.
        assert bool_query["minimum_should_match"] == 1
        assert bool_query["should"] == [
            {"bool": {"filter": [{"term": {"target_id": "e-1"}}, {"term": {"source_id": "a-1"}}]}},
            {"bool": {"filter": [{"term": {"target_id": "e-2"}}, {"term": {"source_id": "a-2"}}]}},
        ]
        assert not any("terms" in clause for clause in bool_query["filter"])

    def test_the_source_projection_carries_the_asset_type(self, mock_client):
        """The type is what lets a card render TYPED art — it must ride the same
        one query, not become a second lookup."""
        from infra.search_gateway import asset_link_art

        mock_client.search.return_value = {"hits": {"hits": []}}

        asset_link_art(_T, {"e-1": "a-1"})

        source = mock_client.search.call_args.kwargs["body"]["_source"]
        assert "source_display.type" in source
        assert "source_display.thumbnail" in source

    def test_a_shared_asset_does_not_widen_the_query(self, mock_client):
        """Two entities whose primaries are the SAME asset yield two pairs, not four.

        This is the page shape the old cross product blew up on.
        """
        from infra.search_gateway import asset_link_art

        mock_client.search.return_value = {"hits": {"hits": []}}

        asset_link_art(_T, {"e-1": "a-shared", "e-2": "a-shared"})

        should = mock_client.search.call_args.kwargs["body"]["query"]["bool"]["must"][0]["bool"][
            "should"
        ]
        assert len(should) == 2

    def test_no_search_is_issued_for_an_empty_page(self, mock_client):
        from infra.search_gateway import asset_link_art

        assert asset_link_art(_T, {}) == {}
        mock_client.search.assert_not_called()


def _art(
    thumbnail: str | None,
    asset_type: str | None,
    *,
    relationship_id: str | None = "rel-1",
    relationship_type: str | None = "contains-interview",
    start_time: object = None,
    end_time: object = None,
    guest_start_time: object = None,
    parts: list | None = None,
) -> dict:
    """The mapping shape ``asset_link_art`` returns, art plus the edge it came through."""
    return {
        "thumbnail": thumbnail,
        "asset_type": asset_type,
        "relationship_id": relationship_id,
        "relationship_type": relationship_type,
        "start_time": start_time,
        "end_time": end_time,
        "guest_start_time": guest_start_time,
        "parts": parts,
    }


class TestResultHandling:
    def test_maps_each_entity_to_its_own_primary_art(self, mock_client):
        from infra.search_gateway import asset_link_art

        mock_client.search.return_value = {
            "hits": {
                "hits": [
                    _hit("e-1", "a-1", "/media/thumb/a-1/320.webp", asset_type="video"),
                    _hit("e-2", "a-2", "/media/thumb/a-2/320.webp"),
                ]
            }
        }

        result = asset_link_art(_T, {"e-1": "a-1", "e-2": "a-2"})

        assert result == {
            "e-1": _art("/media/thumb/a-1/320.webp", "video"),
            "e-2": _art("/media/thumb/a-2/320.webp", "image"),
        }

    def test_still_discards_a_doc_whose_asset_is_not_that_entitys_primary(self, mock_client):
        """Defence in depth: the loop keeps its own check even though the query pairs.

        A stale or hand-crafted document must not be able to attach another asset's
        thumbnail to an entity.
        """
        from infra.search_gateway import asset_link_art

        mock_client.search.return_value = {
            "hits": {"hits": [_hit("e-1", "a-OTHER", "/media/thumb/wrong.webp")]}
        }

        assert asset_link_art(_T, {"e-1": "a-1"}) == {}

    def test_a_posterless_asset_still_yields_typed_art(self, mock_client):
        """A video whose poster the pipeline has not produced yet is playable art,
        not a monogram — the type rides even when the thumbnail is None."""
        from infra.search_gateway import asset_link_art

        mock_client.search.return_value = {
            "hits": {"hits": [_hit("e-1", "a-1", None, asset_type="video")]}
        }

        assert asset_link_art(_T, {"e-1": "a-1"}) == {"e-1": _art(None, "video")}

    def test_a_duplicate_doc_with_a_thumbnail_upgrades_a_posterless_one(self, mock_client):
        """One (entity, asset) pair projects once per relationship type; ordering
        luck must not decide whether the poster shows."""
        from infra.search_gateway import asset_link_art

        mock_client.search.return_value = {
            "hits": {
                "hits": [
                    _hit("e-1", "a-1", None, asset_type="video"),
                    _hit("e-1", "a-1", "/media/thumb/a-1/320.webp", asset_type="video"),
                ]
            }
        }

        result = asset_link_art(_T, {"e-1": "a-1"})

        assert result["e-1"] == _art("/media/thumb/a-1/320.webp", "video")

    def test_carries_the_edge_the_art_came_through(self, mock_client):
        """A card cues its inline player from this, so the link's type and its in/out
        point ride the same document the thumbnail does — no extra request."""
        from infra.search_gateway import asset_link_art

        mock_client.search.return_value = {
            "hits": {
                "hits": [
                    _hit(
                        "e-1",
                        "a-1",
                        "/media/thumb/a-1/320.webp",
                        asset_type="video",
                        relationship_id="rel-9",
                        metadata={"startTime": "00:09:29.219", "endTime": "00:10:22.679"},
                    )
                ]
            }
        }

        assert asset_link_art(_T, {"e-1": "a-1"}) == {
            "e-1": _art(
                "/media/thumb/a-1/320.webp",
                "video",
                relationship_id="rel-9",
                # VERBATIM: the producer's timecode string, parsed by the client.
                start_time="00:09:29.219",
                end_time="00:10:22.679",
            )
        }

    def test_among_several_links_the_EARLIEST_in_point_wins(self, mock_client):
        """A person who speaks eleven times is eleven edges from one asset; the card must
        cue to the first appearance, whatever order the hits arrive in."""
        from infra.search_gateway import asset_link_art

        mock_client.search.return_value = {
            "hits": {
                "hits": [
                    _hit(
                        "e-1",
                        "a-1",
                        "/t.webp",
                        "video",
                        relationship_id="late",
                        metadata={"startTime": "00:15:00.000"},
                    ),
                    _hit(
                        "e-1",
                        "a-1",
                        "/t.webp",
                        "video",
                        relationship_id="early",
                        metadata={"startTime": "00:02:00.000"},
                    ),
                    _hit(
                        "e-1",
                        "a-1",
                        "/t.webp",
                        "video",
                        relationship_id="mid",
                        metadata={"startTime": "00:09:00.000"},
                    ),
                ]
            }
        }

        result = asset_link_art(_T, {"e-1": "a-1"})

        assert result["e-1"]["relationship_id"] == "early"
        assert result["e-1"]["start_time"] == "00:02:00.000"

    def test_a_timed_edge_beats_an_untimed_one_whatever_the_order(self, mock_client):
        from infra.search_gateway import asset_link_art

        mock_client.search.return_value = {
            "hits": {
                "hits": [
                    _hit("e-1", "a-1", "/t.webp", "video", relationship_id="untimed"),
                    _hit(
                        "e-1",
                        "a-1",
                        "/t.webp",
                        "video",
                        relationship_id="timed",
                        metadata={"startTime": 42},
                    ),
                ]
            }
        }

        result = asset_link_art(_T, {"e-1": "a-1"})

        assert result["e-1"]["relationship_id"] == "timed"
        assert result["e-1"]["start_time"] == 42

    def test_carries_the_guest_start_and_parts_of_the_edge(self, mock_client):
        from infra.search_gateway import asset_link_art

        mock_client.search.return_value = {
            "hits": {
                "hits": [
                    _hit(
                        "e-1",
                        "a-1",
                        "/t.webp",
                        "video",
                        relationship_id="rel-9",
                        metadata={
                            "startTime": "00:02:42.000",
                            "endTime": "00:05:51.000",
                            "guestStartTime": "00:03:05.120",
                            "parts": [
                                {"startTime": "00:02:42.000", "endTime": "00:04:00.000"},
                                {"endTime": "00:04:10.000"},
                            ],
                        },
                    )
                ]
            }
        }

        result = asset_link_art("default", {"e-1": "a-1"})["e-1"]

        assert result["guest_start_time"] == "00:03:05.120"
        assert result["parts"] == [{"startTime": "00:02:42.000", "endTime": "00:04:00.000"}]

    def test_the_source_projection_asks_for_the_edge_fields(self, mock_client):
        from infra.search_gateway import asset_link_art

        mock_client.search.return_value = {"hits": {"hits": []}}
        asset_link_art(_T, {"e-1": "a-1"})

        source = mock_client.search.call_args.kwargs["body"]["_source"]
        assert "relationship_type" in source
        assert "edge_metadata" in source

    def test_degrades_to_empty_on_a_search_fault(self, mock_client):
        """A list page must never 500 because art is momentarily unresolvable."""
        from infra.search_gateway import asset_link_art

        mock_client.search.side_effect = RuntimeError("index_not_found_exception")

        assert asset_link_art(_T, {"e-1": "a-1"}) == {}
