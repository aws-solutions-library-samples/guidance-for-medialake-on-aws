"""The backfill's read of the content index: the query, the cursor and the point-in-time view."""

from __future__ import annotations

import pytest
from infra.backfill_scan import PIT_KEEP_ALIVE, OpenSearchContentScan

_T = "tnt_0000000000000001"
_QUERY = {"terms": {"asset_type": ["video"]}}


class _Missing(Exception):
    status_code = 404


class FakeOpenSearch:
    """Serves ``doc_id`` order pages out of a dict, under views it numbers."""

    def __init__(self, documents: dict[str, int]) -> None:
        self.documents = dict(sorted(documents.items()))
        self.pits: list[str] = []
        self.live: set[str] = set()
        self.searches: list[dict] = []
        self.deleted: list[list[str]] = []

    def create_pit(self, index, keep_alive):
        self.created_for = (index, keep_alive)
        pit = f"pit-{len(self.pits) + 1}"
        self.pits.append(pit)
        self.live.add(pit)
        return {"pit_id": pit}

    def search(self, body, **_):
        self.searches.append(body)
        pit = body["pit"]["id"]
        if pit not in self.live:
            raise _Missing("search_context_missing_exception: No search context found")
        after = body.get("search_after")
        ids = [d for d in self.documents if after is None or d > after[0]]
        chosen = ids[: body["size"]]
        return {
            "pit_id": pit,
            "hits": {
                "hits": [
                    {"_id": d, "_source": {"doc_id": d, "doc_seq": self.documents[d]}}
                    for d in chosen
                ]
            },
        }

    def delete_pit(self, body):
        self.deleted.append(body["pit_id"])


def _scan(documents):
    client = FakeOpenSearch(documents)
    return client, OpenSearchContentScan(client)


def test_the_first_page_opens_a_view_on_the_read_alias_and_sorts_on_doc_id():
    client, scan = _scan({f"d{i}": i for i in range(3)})
    page = scan.page(_T, "asset", _QUERY, after=None, pit_id=None, size=2)

    assert client.created_for == ("assets_" + _T + "_read", PIT_KEEP_ALIVE)
    body = client.searches[0]
    assert body["sort"] == [{"doc_id": "asc"}]
    assert "search_after" not in body and body["size"] == 2
    assert body["pit"] == {"id": "pit-1", "keep_alive": PIT_KEEP_ALIVE}
    assert page.documents == [("d0", 0), ("d1", 1)]
    assert (page.after, page.pit_id, page.last) == ("d1", "pit-1", False)


def test_a_hit_names_the_asset_id_and_the_cursor_stays_the_index_doc_id():
    # The indexers write ``_id`` and ``doc_id`` as ``{tenant}:{id}``. A hit must name the bare
    # asset id (what Collections stores as the item and what DocumentIndexed carries); found in
    # the deploy validation, where rule-fed items referenced ``ASSET#{tenant}:{id}``.
    client, scan = _scan({f"{_T}:a{i}": i for i in range(3)})
    page = scan.page(_T, "asset", _QUERY, after=None, pit_id=None, size=2)
    assert page.documents == [("a0", 0), ("a1", 1)]
    assert page.after == f"{_T}:a1"
    following = scan.page(_T, "asset", _QUERY, after=page.after, pit_id=page.pit_id, size=2)
    assert following.documents == [("a2", 2)]


def test_the_query_is_scoped_to_the_tenant_and_kind_and_to_live_documents():
    client, scan = _scan({"d0": 0})
    scan.page(_T, "entity", _QUERY, after=None, pit_id=None, size=10)
    text = str(client.searches[0]["query"])
    assert _T in text  # the tenant clause
    assert "entity" in text  # the document-kind clause
    assert "terms" in text and "asset_type" in text  # the rule
    assert "deleted_at" in text or "must_not" in text  # lifecycle exclusions are applied


def test_the_cursor_is_the_last_doc_id_and_a_short_page_is_the_last():
    client, scan = _scan({f"d{i}": i for i in range(3)})
    first = scan.page(_T, "asset", _QUERY, after=None, pit_id=None, size=2)
    second = scan.page(_T, "asset", _QUERY, after=first.after, pit_id=first.pit_id, size=2)
    assert client.searches[1]["search_after"] == ["d1"]
    assert second.documents == [("d2", 2)] and second.last is True
    assert len(client.pits) == 1  # the view was reused


def test_an_empty_page_is_last_and_keeps_the_cursor():
    _, scan = _scan({})
    page = scan.page(_T, "asset", _QUERY, after="d5", pit_id=None, size=10)
    assert (page.documents, page.after, page.last) == ([], "d5", True)


def test_an_expired_view_is_reopened_and_the_scan_continues_after_the_same_doc_id():
    client, scan = _scan({f"d{i}": i for i in range(5)})
    page = scan.page(_T, "asset", _QUERY, after="d1", pit_id="pit-gone", size=10)
    assert [d for d, _ in page.documents] == ["d2", "d3", "d4"]
    assert page.pit_id == "pit-1" and len(client.pits) == 1


def test_a_document_without_doc_seq_reports_zero():
    client, scan = _scan({"d0": 0})
    client.documents["d0"] = None
    assert scan.page(_T, "asset", _QUERY, after=None, pit_id=None, size=5).documents == [("d0", 0)]


def test_other_errors_are_not_swallowed():
    client, scan = _scan({"d0": 0})

    def boom(body, **_):
        raise RuntimeError("cluster red")

    client.search = boom
    with pytest.raises(RuntimeError):
        scan.page(_T, "asset", _QUERY, after=None, pit_id=None, size=5)


def test_close_deletes_the_view_and_never_raises():
    client, scan = _scan({})
    scan.close("pit-1")
    scan.close(None)
    assert client.deleted == [["pit-1"]]

    def boom(body):
        raise RuntimeError("gone")

    client.delete_pit = boom
    scan.close("pit-2")
