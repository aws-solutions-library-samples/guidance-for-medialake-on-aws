"""Browse, Trash search and Activity reads under the lifecycle rules."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

T = "tnt_0123456789abcdef"


@pytest.fixture()
def client():
    fake = MagicMock()
    with patch("infra.search_gateway._client", return_value=fake):
        yield fake


def _body(client) -> dict:
    return client.search.call_args.kwargs["body"]


def _query(body: dict) -> dict:
    """The caller's query: content_indexes nests it under ``bool.must``."""
    return body["query"]["bool"]["must"][0]


# ---------------------------------------------------------------------------
# The search gateway
# ---------------------------------------------------------------------------


class TestDefaultQueriesHideTrashAndPurging:
    HIDDEN = [{"terms": {"status": ["deleted", "purging"]}}]

    def test_browse(self, client):
        from infra.search_gateway import browse_entities

        client.search.return_value = {"hits": {"hits": []}}
        browse_entities(T)
        assert _query(_body(client))["bool"]["must_not"] == self.HIDDEN

    def test_search(self, client):
        from infra.search_gateway import search_entities

        client.search.return_value = {"hits": {"hits": []}}
        search_entities(T, query="ada")
        assert _query(_body(client))["bool"]["must_not"] == self.HIDDEN

    def test_facets(self, client):
        from infra.search_gateway import entity_facet_counts

        client.search.return_value = {
            "hits": {"total": {"value": 0}},
            "aggregations": {"by_type": {"buckets": []}},
        }
        entity_facet_counts(T)
        assert _query(_body(client))["bool"]["must_not"] == self.HIDDEN

    @pytest.mark.parametrize("call", ["browse_entities", "search_entities"])
    def test_an_explicit_status_opts_in(self, client, call):
        import infra.search_gateway as gw

        client.search.return_value = {"hits": {"hits": []}}
        getattr(gw, call)(T, status="deleted")
        assert "must_not" not in _query(_body(client))["bool"]
        assert {"term": {"status": "deleted"}} in _query(_body(client))["bool"]["filter"]


class TestBrowseOrder:
    def test_updated_desc_then_entity_id_asc(self, client):
        from infra.search_gateway import browse_entities

        client.search.return_value = {"hits": {"hits": []}}
        browse_entities(T)
        assert _body(client)["sort"] == [
            {"updated_at": {"order": "desc", "missing": "_last"}},
            {"entity_id": {"order": "asc"}},
        ]

    def test_the_cursor_carries_both_sort_values(self, client):
        from infra.search_gateway import browse_entities

        hits = [
            {"_source": {"entity_id": f"e{i}"}, "sort": [1_700_000_000_000 - i, f"e{i}"]}
            for i in range(3)
        ]
        client.search.return_value = {"hits": {"hits": hits}}
        _docs, after = browse_entities(T, limit=2)
        assert after == [1_700_000_000_000 - 1, "e1"]
        client.search.return_value = {"hits": {"hits": []}}
        browse_entities(T, limit=2, cursor=after)
        assert _body(client)["search_after"] == after


class TestSearchFailuresAreUnavailableNotEmpty:
    @pytest.mark.parametrize(
        "failure",
        [TimeoutError("read timed out"), ConnectionError("refused"), RuntimeError("shard failure")],
    )
    def test_any_exception(self, client, failure):
        from infra.search_gateway import SearchUnavailableError, browse_entities, search_entities

        client.search.side_effect = failure
        with pytest.raises(SearchUnavailableError):
            browse_entities(T)
        with pytest.raises(SearchUnavailableError):
            search_entities(T, query="x")

    @pytest.mark.parametrize(
        "response",
        [
            {"timed_out": True, "hits": {"hits": []}},
            {"_shards": {"failed": 1}, "hits": {"hits": []}},
        ],
    )
    def test_a_partial_answer_is_not_an_answer(self, client, response):
        from infra.search_gateway import SearchUnavailableError, browse_entities

        client.search.return_value = response
        with pytest.raises(SearchUnavailableError):
            browse_entities(T)

    def test_reads_go_through_the_tenant_read_alias(self, client):
        """Never a concrete revision: a reindex swaps the alias underneath the reader."""
        from infra.search_gateway import browse_entities

        client.search.return_value = {"hits": {"hits": []}}
        browse_entities(T)
        assert client.search.call_args.kwargs["index"] == f"entities_{T}_read"
        assert _body(client)["query"]["bool"]["filter"] == [
            {"term": {"tenant_id": T}},
            {"term": {"document_kind": "entity"}},
        ]


class TestTrashSearch:
    def test_only_trash_documents_by_name_soonest_purge_first(self, client):
        from infra.search_gateway import search_trash

        client.search.return_value = {"hits": {"hits": []}}
        search_trash(T, query="ada", limit=10)
        body = _body(client)
        assert {"term": {"status": "deleted"}} in _query(body)["bool"]["filter"]
        assert {"term": {"tenant_id": T}} in _query(body)["bool"]["filter"]
        assert _query(body)["bool"]["must"] == [
            {"match": {"name": {"query": "ada", "fuzziness": "AUTO"}}}
        ]
        assert body["sort"][0] == {"purge_at": {"order": "asc", "missing": "_last"}}
        assert body["size"] == 11

    def test_no_query_lists_every_trash_document(self, client):
        from infra.search_gateway import search_trash

        client.search.return_value = {"hits": {"hits": []}}
        search_trash(T)
        assert _query(_body(client))["bool"]["must"] == [{"match_all": {}}]

    def test_the_cursor_round_trips(self, client):
        from infra.search_gateway import search_trash

        hits = [
            {"_source": {"entity_id": f"e{i}"}, "sort": [f"2026-12-0{i}", f"e{i}"]}
            for i in range(3)
        ]
        client.search.return_value = {"hits": {"hits": hits}}
        docs, after = search_trash(T, limit=2)
        assert len(docs) == 2 and after == ["2026-12-01", "e1"]
        search_trash(T, limit=2, cursor=after)
        assert _body(client)["search_after"] == after

    def test_an_unavailable_index_raises(self, client):
        from infra.search_gateway import SearchUnavailableError, search_trash

        client.search.side_effect = RuntimeError("down")
        with pytest.raises(SearchUnavailableError):
            search_trash(T, query="x")


# ---------------------------------------------------------------------------
# The routes
# ---------------------------------------------------------------------------


def _event(path: str, query: dict | None = None) -> dict:
    return {
        "httpMethod": "GET",
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": query or None,
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": T, "sub": "user-1"}},
            "requestId": "r",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def _call(path: str, query: dict | None = None):
    import api.handler

    response = api.handler.handler(_event(path, query), MagicMock())
    raw = json.loads(response["body"]) if response.get("body") else {}
    return response["statusCode"], raw


@pytest.fixture()
def list_route():
    import api.handler  # noqa: F401

    with (
        patch("routes.list_entities.get_current_context") as ctx,
        patch("routes.list_entities._repository") as repo,
        patch("routes.thumbnail_resolution.asset_link_art", return_value={}),
        patch("routes.list_entities.browse_entities") as browse,
        patch("routes.list_entities.search_entities") as search,
        patch("routes.list_entities.link_totals_many", return_value={}),
    ):
        ctx.return_value = MagicMock(tenant_id=T, user_id="user-1")
        repo.get_entity_types.return_value = []
        repo.list_entity_types.return_value = []
        browse.return_value = ([], None)
        search.return_value = []
        yield browse, search


class TestListEntities:
    @pytest.mark.parametrize("params", [{}, {"q": "ada"}])
    def test_an_unavailable_projection_is_503_search_unavailable(self, list_route, params):
        from infra.search_gateway import SearchUnavailableError

        browse, search = list_route
        browse.side_effect = search.side_effect = SearchUnavailableError("down")
        status, body = _call("/entities", params)
        assert status == 503
        assert body["error"]["code"] == "SEARCH_UNAVAILABLE"

    def test_an_unexpected_error_is_not_swallowed_as_503(self, list_route):
        browse, _search = list_route
        browse.side_effect = RuntimeError("a bug")
        # Only a projection failure is a 503; a defect still surfaces as a defect.
        try:
            status, _body_ = _call("/entities")
        except RuntimeError:
            return
        assert status == 500

    def test_the_next_cursor_pages_with_both_sort_values(self, list_route):
        browse, _search = list_route
        browse.return_value = ([], [1_700_000_000_000, "e9"])
        status, body = _call("/entities")
        assert status == 200
        cursor = body["data"]["pagination"]["nextCursor"]
        assert cursor
        _call("/entities", {"cursor": cursor})
        assert browse.call_args.kwargs["cursor"] == [1_700_000_000_000, "e9"]

    def test_a_cursor_from_the_old_name_sort_is_refused(self, list_route):
        from routes.browse_cursor import browse_binding, encode_browse_cursor

        browse, _search = list_route
        old = encode_browse_cursor(["Ada", "e1"], binding=browse_binding(T, "user-1", {}))
        status, body = _call("/entities", {"cursor": old})
        assert status == 400 and "cursor" in json.dumps(body)
        browse.assert_not_called()

    def test_a_cursor_of_the_wrong_width_is_refused(self, list_route):
        from routes.browse_cursor import browse_binding, encode_browse_cursor
        from routes.list_entities import _BROWSE_ORDER

        browse, _search = list_route
        binding = browse_binding(T, "user-1", {"_order": _BROWSE_ORDER})
        status, _body_ = _call(
            "/entities", {"cursor": encode_browse_cursor(["only-one"], binding=binding)}
        )
        assert status == 400
        browse.assert_not_called()


@pytest.fixture()
def trash_route():
    import api.handler  # noqa: F401

    with (
        patch("routes.trash.get_current_context") as ctx,
        patch("routes.trash._repository") as repo,
        patch("routes.trash.search_trash") as search,
    ):
        ctx.return_value = MagicMock(tenant_id=T, user_id="user-1")
        repo.list_trash.return_value = []
        repo.batch_get.return_value = {}
        search.return_value = ([], None)
        yield repo, search


def _core(entity_id: str, status: str = "deleted") -> dict:
    return {
        "entity_id": entity_id,
        "tenant_id": T,
        "name": f"Name {entity_id}",
        "entity_type_id": "person",
        "status": status,
        "purge_at": "2026-12-17T00:00:00.000000Z",
        "created_at": "2026-11-01T00:00:00.000000Z",
        "updated_at": "2026-11-17T00:00:00.000000Z",
    }


class TestTrashList:
    def test_without_q_the_authoritative_index_is_read_not_search(self, trash_route):
        repo, search = trash_route
        repo.list_trash.return_value = ["2026-12-17T00:00:00.000000Z#e1"]
        repo.batch_get.return_value = {"e1": _core("e1")}
        status, body = _call("/entities/trash")
        assert status == 200
        search.assert_not_called()
        assert [i["entityId"] for i in body["data"]["items"]] == ["e1"]

    def test_q_searches_names_and_returns_the_authoritative_rows(self, trash_route):
        repo, search = trash_route
        search.return_value = ([{"entity_id": "e1"}, {"entity_id": "e2"}], None)
        repo.batch_get.return_value = {"e1": _core("e1"), "e2": _core("e2")}
        status, body = _call("/entities/trash", {"q": "  Name  "})
        assert status == 200
        assert search.call_args.kwargs["query"] == "Name"
        repo.list_trash.assert_not_called()
        assert [i["entityId"] for i in body["data"]["items"]] == ["e1", "e2"]

    def test_a_restored_or_purged_entity_lagging_in_the_index_is_dropped(self, trash_route):
        repo, search = trash_route
        search.return_value = (
            [{"entity_id": "e1"}, {"entity_id": "e2"}, {"entity_id": "e3"}],
            None,
        )
        repo.batch_get.return_value = {"e1": _core("e1", "active"), "e2": _core("e2", "purging")}
        _status, body = _call("/entities/trash", {"q": "x"})
        assert body["data"]["items"] == []

    def test_the_search_cursor_is_bound_to_the_query(self, trash_route):
        repo, search = trash_route
        search.return_value = ([{"entity_id": "e1"}], ["2026-12-17", "e1"])
        repo.batch_get.return_value = {"e1": _core("e1")}
        _status, body = _call("/entities/trash", {"q": "ada"})
        cursor = body["data"]["nextCursor"]
        assert cursor
        search.return_value = ([], None)
        assert _call("/entities/trash", {"q": "ada", "cursor": cursor})[0] == 200
        assert search.call_args.kwargs["cursor"] == ["2026-12-17", "e1"]
        # Another query, or none, cannot reuse it.
        assert _call("/entities/trash", {"q": "bob", "cursor": cursor})[0] == 400
        assert _call("/entities/trash", {"cursor": cursor})[0] == 400

    def test_an_unavailable_projection_is_503_but_the_plain_list_still_works(self, trash_route):
        from infra.search_gateway import SearchUnavailableError

        repo, search = trash_route
        search.side_effect = SearchUnavailableError("down")
        status, body = _call("/entities/trash", {"q": "ada"})
        assert status == 503 and body["error"]["code"] == "SEARCH_UNAVAILABLE"
        assert _call("/entities/trash")[0] == 200
        repo.list_trash.assert_called_once()

    def test_an_overlong_query_is_a_400(self, trash_route):
        _repo, search = trash_route
        assert _call("/entities/trash", {"q": "x" * 201})[0] == 400
        search.assert_not_called()
