"""Entity browse from the search projection."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest


def _hit(entity_id: str, name: str) -> dict:
    return {"_source": {"entity_id": entity_id, "name": name}, "sort": [name, entity_id]}


@pytest.fixture()
def client():
    fake = MagicMock()
    with patch("infra.search_gateway._client", return_value=fake):
        yield fake


class TestBrowseQuery:
    def test_sorted_tenant_filtered_and_excludes_deleted(self, client):
        from infra.search_gateway import browse_entities

        client.search.return_value = {"hits": {"hits": []}}
        browse_entities(
            "tnt_0123456789abcdef",
            entity_type="person",
            lifecycle_states=frozenset({"active"}),
            limit=10,
        )
        body = client.search.call_args.kwargs["body"]
        assert body["size"] == 11
        assert body["sort"][0] == {"updated_at": {"order": "desc", "missing": "_last"}}
        assert body["sort"][-1] == {"entity_id": {"order": "asc"}}
        filters = body["query"]["bool"]["must"][0]["bool"]["filter"]
        assert {"term": {"tenant_id": "tnt_0123456789abcdef"}} in filters
        assert {"term": {"entity_type_id": "person"}} in filters
        # Trash and an in-progress purge are both hidden by default.
        assert body["query"]["bool"]["must"][0]["bool"]["must_not"] == [
            {"terms": {"status": ["deleted", "purging"]}}
        ]
        assert "search_after" not in body

    def test_an_explicit_status_lifts_the_deleted_exclusion(self, client):
        from infra.search_gateway import browse_entities

        client.search.return_value = {"hits": {"hits": []}}
        browse_entities("tnt_0123456789abcdef", status="deleted")
        assert (
            "must_not"
            not in client.search.call_args.kwargs["body"]["query"]["bool"]["must"][0]["bool"]
        )

    def test_next_cursor_only_when_more_rows_exist(self, client):
        from infra.search_gateway import browse_entities

        client.search.return_value = {
            "hits": {"hits": [_hit("e1", "A"), _hit("e2", "B"), _hit("e3", "C")]}
        }
        docs, after = browse_entities("tnt_0123456789abcdef", limit=2)
        assert [d["entity_id"] for d in docs] == ["e1", "e2"]
        assert after == ["B", "e2"]

        client.search.return_value = {"hits": {"hits": [_hit("e3", "C")]}}
        docs, after = browse_entities("tnt_0123456789abcdef", limit=2, cursor=["B", "e2"])
        assert after is None
        assert client.search.call_args.kwargs["body"]["search_after"] == ["B", "e2"]

    def test_a_missing_index_is_not_an_empty_page(self, client):
        from infra.search_gateway import SearchUnavailableError, browse_entities

        client.search.side_effect = RuntimeError("index_not_found_exception")
        with pytest.raises(SearchUnavailableError):
            browse_entities("tnt_0123456789abcdef")


class TestBrowseCursor:
    _B = {"r": "browse", "t": "t1", "u": "u1", "f": {"type": "person"}}

    def test_round_trip_and_binding(self):
        from routes.browse_cursor import CursorError, decode_browse_cursor, encode_browse_cursor

        cursor = encode_browse_cursor(["B", "e2"], binding=self._B)
        assert decode_browse_cursor(cursor, binding=self._B) == ["B", "e2"]
        for other in (
            {**self._B, "t": "t2"},
            {**self._B, "u": "u2"},
            {**self._B, "f": {"type": "place"}},
        ):
            with pytest.raises(CursorError):
                decode_browse_cursor(cursor, binding=other)

    def test_a_tampered_position_is_rejected(self):
        import base64
        import json

        from routes.browse_cursor import CursorError, decode_browse_cursor, encode_browse_cursor

        cursor = encode_browse_cursor(["B", "e2"], binding=self._B)
        token = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        token["a"] = ["Z", "e9"]
        forged = base64.urlsafe_b64encode(json.dumps(token).encode()).decode().rstrip("=")
        with pytest.raises(CursorError):
            decode_browse_cursor(forged, binding=self._B)

    @pytest.mark.parametrize("bad", ["not-base64!", "eyJ2IjogMn0", "e30"])
    def test_malformed_cursors_are_rejected(self, bad):
        from routes.browse_cursor import CursorError, decode_browse_cursor

        with pytest.raises(CursorError):
            decode_browse_cursor(bad, binding=self._B)

    def test_no_cursor(self):
        from routes.browse_cursor import decode_browse_cursor, encode_browse_cursor

        assert encode_browse_cursor(None, binding=self._B) is None
        assert decode_browse_cursor(None, binding=self._B) is None
