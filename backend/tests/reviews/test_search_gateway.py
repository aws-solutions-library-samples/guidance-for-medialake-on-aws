"""Search-gateway guardrail tests.

The gateway is the sole criteria→query compiler. These tests assert the two
security-critical invariants on EVERY composed query:

1. the ``tenant_id`` term filter from context is present on every query the
   gateway issues (the OpenSearch analogue of the DynamoDB tenant-
   prefix test), and
2. the visibility clause is present on listing/filter queries for a
   non-admin caller (and absent — replaced by the tenant term alone — for an
   admin, who sees all). Visibility is queue membership, assignment, request or
   mention.
"""

from __future__ import annotations

import pytest
from domain.models import Filter, FilterAssignee, FilterCriteria, Priority, ReviewStatus
from infra import search_gateway

from shared_utilities.request_context import RequestContext


class _FakeClient:
    """Records every search body so tests can assert the composed query."""

    def __init__(self, hits=None, aggs=None):
        self.bodies: list[dict] = []
        self._hits = hits or []
        self._aggs = aggs or {}

    def search(self, *, index, body):
        self.bodies.append(body)
        return {
            "hits": {"hits": self._hits},
            "aggregations": self._aggs,
        }


@pytest.fixture
def fake_client(monkeypatch):
    client = _FakeClient()
    monkeypatch.setattr(search_gateway, "_get_client", lambda: client)
    return client


def _ctx(**kw) -> RequestContext:
    base = {"tenant_id": "tenant-A", "user_id": "u1", "teams": ["team-x"], "permissions": []}
    base.update(kw)
    return RequestContext(**base)


def _all_filters(body: dict) -> list[dict]:
    return body["query"]["bool"]["filter"]


def _has_tenant_term(body: dict, tenant_id: str) -> bool:
    return any(f.get("term", {}).get("tenant_id") == tenant_id for f in _all_filters(body))


def _has_visibility_clause(body: dict) -> bool:
    return any("bool" in f and "should" in f.get("bool", {}) for f in _all_filters(body))


# --- Tenant term on every composed query ---------------------------


def test_search_reviews_carries_tenant_term(fake_client):
    search_gateway.search_reviews(_ctx(), page_size=10)
    assert fake_client.bodies, "no query issued"
    assert _has_tenant_term(fake_client.bodies[-1], "tenant-A")


def _filter(**criteria) -> Filter:
    return Filter(
        filter_id="f1", tenant_id="tenant-A", name="F", criteria=FilterCriteria(**criteria)
    )


def test_a_filter_compiles_its_criteria(fake_client):
    flt = _filter(
        review_types=["legal_compliance"],
        priorities=[Priority.URGENT],
        queue_ids=["identity"],
        statuses=[ReviewStatus.PENDING],
    )
    search_gateway.search_filter(flt, _ctx(), member_queue_ids=["identity"], page_size=10)
    body = fake_client.bodies[-1]
    assert _has_tenant_term(body, "tenant-A")
    filters = _all_filters(body)
    assert {"terms": {"type_id": ["legal_compliance"]}} in filters
    assert {"terms": {"queue_id": ["identity"]}} in filters
    assert {"terms": {"status": ["pending"]}} in filters
    # Priorities compile to the LABEL facet ``priority_label`` (FIX-1/B1), never
    # the sort-only ``priority_ordinal``.
    assert {"terms": {"priority_label": ["urgent"]}} in filters
    assert not any("priority" in (f.get("terms") or {}) for f in filters)


def test_an_unassigned_filter_matches_open_unassigned_reviews(fake_client):
    search_gateway.search_filter(_filter(assignee=FilterAssignee.UNASSIGNED), _ctx())
    filters = _all_filters(fake_client.bodies[-1])
    assert {"term": {"unassigned": True}} in filters
    assert {"terms": {"status": ["pending", "in_progress"]}} in filters


def test_a_me_filter_matches_my_open_assignments(fake_client):
    search_gateway.search_filter(_filter(assignee=FilterAssignee.ME), _ctx())
    filters = _all_filters(fake_client.bodies[-1])
    assert {"term": {"assignees": "u1"}} in filters
    assert {"terms": {"status": ["pending", "in_progress"]}} in filters


def test_badge_counts_count_per_queue_and_per_filter(fake_client):
    """A queue badge counts its open reviews with unassigned and overdue sub-counts; a
    filter badge applies the filter's criteria over the same visible base."""
    fake_client._aggs = {
        "q:general": {"doc_count": 5, "unassigned": {"doc_count": 2}, "overdue": {"doc_count": 1}},
        "f:f1": {"doc_count": 3},
    }
    counts = search_gateway.badge_counts(
        _ctx(), queue_ids=["general"], filters=[_filter(review_types=["identity"])]
    )
    body = fake_client.bodies[-1]
    assert _has_tenant_term(body, "tenant-A")
    queue_filters = body["aggs"]["q:general"]["filter"]["bool"]["filter"]
    assert {"term": {"queue_id": "general"}} in queue_filters
    assert {"terms": {"status": ["pending", "in_progress"]}} in queue_filters
    assert body["aggs"]["f:f1"]["filter"]["bool"]["filter"] == [
        {"terms": {"type_id": ["identity"]}}
    ]
    assert counts == {
        "queues": {"general": {"open": 5, "unassigned": 2, "overdue": 1}},
        "filters": {"f1": 3},
    }


def test_summary_mirrors_listing_scope(fake_client):
    """meta.summary aggregates over the SAME composed filters as the
    listing it accompanies — one projection query, one source for tiles."""
    search_gateway.summary(_ctx())
    body = fake_client.bodies[-1]
    assert body["size"] == 0
    assert _has_tenant_term(body, "tenant-A")
    assert {"statuses", "overdue", "unassigned", "unstaffed"} <= set(body["aggs"])
    assert not any("status" in (f.get("terms") or {}) for f in _all_filters(body))

    search_gateway.summary(_ctx(), queue_id="identity")
    assert {"term": {"queue_id": "identity"}} in _all_filters(fake_client.bodies[-1])

    search_gateway.summary(_ctx(), requested_by="u1")
    assert {"term": {"requested_by": "u1"}} in _all_filters(fake_client.bodies[-1])


def test_every_composed_query_is_tenant_prefixed(fake_client):
    """Exercise all gateway entry points; assert tenant term on each."""
    search_gateway.search_reviews(_ctx())
    search_gateway.search_filter(_filter(), _ctx())
    search_gateway.summary(_ctx())
    search_gateway.badge_counts(_ctx(), queue_ids=["general"], filters=[_filter()])
    assert len(fake_client.bodies) == 4
    assert all(_has_tenant_term(b, "tenant-A") for b in fake_client.bodies)


# --- FIX-1/B1: priority contract (ordinal sorts, label filters) --------------


def test_sort_uses_priority_ordinal_not_label(fake_client):
    """The sort key is the ordinal (P0..P3), never the label facet."""
    search_gateway.search_reviews(_ctx(), page_size=10)
    sort = fake_client.bodies[-1]["sort"]
    sort_fields = [next(iter(clause)) for clause in sort]
    assert "priority_ordinal" in sort_fields
    assert "priority_label" not in sort_fields
    assert "priority" not in sort_fields


def test_request_priority_filter_matches_label_docs(fake_client):
    """A request priority filter compiles to the LABEL facet so it matches the
    projection (which stores ``priority_label``), not the ordinal (B1)."""
    search_gateway.search_reviews(_ctx(), request_filters={"priority": "urgent"}, page_size=10)
    filters = _all_filters(fake_client.bodies[-1])
    assert any(f.get("term", {}).get("priority_label") == "urgent" for f in filters)
    assert not any("priority" in (f.get("term") or {}) for f in filters)


def test_outward_items_expose_priority_label_as_priority(monkeypatch):
    """The OUTWARD contract keeps ``priority`` = label; the internal split
    fields (``priority_ordinal``/``priority_label``) never leak (B1)."""
    source = {
        "id": "r1",
        "tenant_id": "tenant-A",
        "priority_ordinal": "P0",
        "priority_label": "urgent",
    }
    hits = [{"_source": source, "sort": [1]}]

    class _Client:
        def search(self, *, index, body):
            return {"hits": {"hits": hits}, "aggregations": {}}

    monkeypatch.setattr(search_gateway, "_get_client", lambda: _Client())
    page = search_gateway.search_reviews(_ctx())
    item = page["items"][0]
    assert item["priority"] == "urgent"
    assert "priority_label" not in item
    assert "priority_ordinal" not in item


# --- Visibility clause on listings -----------------------------------


def test_non_admin_listing_sees_their_queues_assignments_requests_and_mentions(fake_client):
    search_gateway.search_reviews(_ctx(permissions=[]), member_queue_ids=["identity", "general"])
    body = fake_client.bodies[-1]
    assert _has_visibility_clause(body)
    should = next(f["bool"]["should"] for f in _all_filters(body) if "bool" in f)
    assert {"term": {"assignees": "u1"}} in should
    assert {"term": {"requested_by": "u1"}} in should
    assert {"term": {"mentioned_users": "u1"}} in should
    assert {"terms": {"queue_id": ["identity", "general"]}} in should
    # Teams never grant visibility directly: only through queue membership.
    assert not any("team_id" in (c.get("terms") or {}) for c in should)


def test_a_caller_in_no_queue_sees_only_their_own(fake_client):
    search_gateway.search_reviews(_ctx(permissions=[]), member_queue_ids=[])
    should = next(f["bool"]["should"] for f in _all_filters(fake_client.bodies[-1]) if "bool" in f)
    assert not any("queue_id" in (c.get("terms") or {}) for c in should)


def test_admin_listing_sees_all_tenant_no_visibility_clause(fake_client):
    search_gateway.search_reviews(_ctx(permissions=["reviews:admin"]))
    body = fake_client.bodies[-1]
    # tenant term still bounds the query; no per-user visibility should clause.
    assert _has_tenant_term(body, "tenant-A")
    assert not _has_visibility_clause(body)


def test_filter_query_has_visibility_clause_for_non_admin(fake_client):
    search_gateway.search_filter(_filter(), _ctx(permissions=[]), member_queue_ids=["general"])
    assert _has_visibility_clause(fake_client.bodies[-1])


# --- Unavailability surfaces as the typed 503 -------------------------


def test_opensearch_failure_raises_search_unavailable(monkeypatch):
    from domain.errors import SearchUnavailableError
    from opensearchpy.exceptions import OpenSearchException

    class _Boom:
        def search(self, **_):
            raise OpenSearchException("cluster down")

    monkeypatch.setattr(search_gateway, "_get_client", lambda: _Boom())
    with pytest.raises(SearchUnavailableError) as exc:
        search_gateway.search_reviews(_ctx())
    assert exc.value.status_code == 503
    assert exc.value.error_code == "SEARCH_UNAVAILABLE"
