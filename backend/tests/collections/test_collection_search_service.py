"""The index-backed listing path: paging, store re-read, and degradation.

These cover the behaviours that made the previous DynamoDB path unusable at scale, so each
one names the failure it prevents:

* A cursor is issued when a page is full and withheld when it is not. The scan path could
  not express that difference — its overflow cursor was ``None`` on the first page, which
  also means "exhausted", so everything past page one was unreachable.
* Order is decided by the index, not re-sorted locally, so it holds ACROSS pages. The scan
  path sorted in Python over the candidates it had collected, which orders a page rather
  than a result set.
* An unsupported sort field is an error. Falling through to a default is how a caller's
  requested order was silently ignored while the request succeeded.
* A backend failure degrades to the scan; it never fails the read.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

_src = str(Path(__file__).resolve().parents[2] / "src" / "collections")
if _src not in sys.path:
    sys.path.insert(0, _src)

from domain import collection_search as cs  # noqa: E402
from domain.services import Caller, CollectionsService  # noqa: E402


class _FakeRepo:
    """Store of record. Only the two methods the index path touches."""

    tenant_id = "t1"

    def __init__(self, records: dict[str, Any]) -> None:
        self._records = records
        self.scanned = False

    def get_collection(self, collection_id: str) -> Any:
        return self._records.get(collection_id)

    def list_collections(self, *, limit: int = 50, cursor: str | None = None):
        self.scanned = True
        return list(self._records.values()), None


def _record(collection_id: str) -> Any:
    from domain.models import Collection

    return Collection.model_validate(
        {
            "tenant_id": "t1",
            "collection_id": collection_id,
            "name": collection_id,
            "status": "active",
            "owner_id": "u1",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
            "created_by": "u1",
        }
    )


CALLER = Caller("u1", is_tenant_admin=True)


def _service(records: list[str], searcher: Any) -> tuple[CollectionsService, _FakeRepo]:
    repo = _FakeRepo({cid: _record(cid) for cid in records})
    return CollectionsService(repo, searcher=searcher), repo


class TestPagingAcrossTheIndex:
    def test_a_full_page_issues_a_cursor(self) -> None:
        def searcher(body: dict[str, Any], cursor: str | None):
            assert body["size"] == 2
            return ([{"collection_id": "a"}, {"collection_id": "b"}], "CURSOR")

        service, _ = _service(["a", "b"], searcher)
        items, next_cursor = service.list_collections(CALLER, limit=2)
        assert [c.collection_id for c in items] == ["a", "b"]
        assert next_cursor == "CURSOR"

    def test_a_short_page_withholds_the_cursor(self) -> None:
        """A cursor for an exhausted set is a 'load more' that never finishes."""
        service, _ = _service(["a"], lambda body, cursor: ([{"collection_id": "a"}], None))
        _, next_cursor = service.list_collections(CALLER, limit=50)
        assert next_cursor is None

    def test_the_cursor_is_passed_through_unchanged(self) -> None:
        seen: list[str | None] = []

        def searcher(body: dict[str, Any], cursor: str | None):
            seen.append(cursor)
            return ([], None)

        service, _ = _service([], searcher)
        service.list_collections(CALLER, limit=10, cursor="OPAQUE")
        assert seen == ["OPAQUE"]

    def test_index_order_is_preserved_not_resorted(self) -> None:
        """The index decides order, so it holds across page boundaries."""
        service, _ = _service(
            ["c", "a", "b"],
            lambda body, cursor: (
                [{"collection_id": "c"}, {"collection_id": "a"}, {"collection_id": "b"}],
                None,
            ),
        )
        items, _ = service.list_collections(CALLER, limit=10, sort_by="name", sort_order="asc")
        assert [c.collection_id for c in items] == ["c", "a", "b"]


class TestTheStoreRemainsAuthoritative:
    def test_each_hit_is_re_read_from_the_store(self) -> None:
        service, repo = _service(["a"], lambda body, cursor: ([{"collection_id": "a"}], None))
        items, _ = service.list_collections(CALLER, limit=10)
        # Served from the record, not the index document.
        assert items[0] is repo.get_collection("a")

    def test_a_hit_the_store_no_longer_has_is_dropped(self) -> None:
        """A delete that has not propagated must not resurrect a collection."""
        service, _ = _service(
            ["a"],
            lambda body, cursor: (
                [{"collection_id": "a"}, {"collection_id": "deleted"}],
                None,
            ),
        )
        items, _ = service.list_collections(CALLER, limit=10)
        assert [c.collection_id for c in items] == ["a"]

    def test_a_document_without_an_id_is_ignored(self) -> None:
        service, _ = _service(["a"], lambda body, cursor: ([{}, {"collection_id": "a"}], None))
        items, _ = service.list_collections(CALLER, limit=10)
        assert [c.collection_id for c in items] == ["a"]


class TestDegradation:
    def test_a_backend_failure_falls_back_to_the_scan(self) -> None:
        def exploding(body: dict[str, Any], cursor: str | None):
            raise RuntimeError("index unavailable")

        service, repo = _service(["a"], exploding)
        items, _ = service.list_collections(CALLER, limit=10)
        assert repo.scanned is True, "an index outage must not fail the listing"
        assert [c.collection_id for c in items] == ["a"]

    def test_no_searcher_configured_uses_the_scan(self) -> None:
        service, repo = _service(["a"], None)
        service.list_collections(CALLER, limit=10)
        assert repo.scanned is True

    def test_an_unsupported_sort_field_is_an_error_not_a_fallback(self) -> None:
        """Falling back would silently reorder the caller's results."""
        service, repo = _service(["a"], lambda body, cursor: ([], None))
        with pytest.raises(cs.UnsupportedSortField):
            service.list_collections(CALLER, limit=10, sort_by="colour")
        assert repo.scanned is False


class TestTenantScopeReachesTheQuery:
    def test_the_body_is_scoped_to_the_repository_tenant(self) -> None:
        captured: dict[str, Any] = {}

        def searcher(body: dict[str, Any], cursor: str | None):
            captured.update(body)
            return ([], None)

        service, _ = _service([], searcher)
        service.list_collections(CALLER, limit=10)
        filters = captured["query"]["bool"]["filter"]
        assert {"term": {"tenant_id": "t1"}} in filters
        assert {"term": {"status": "active"}} in filters
