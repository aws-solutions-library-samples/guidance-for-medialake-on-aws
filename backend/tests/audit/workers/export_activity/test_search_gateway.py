"""The export worker's query semantics must equal the API's.

An export of a filtered list has to contain exactly what the list showed, so
the worker's filter builder mirrors ``audit/api/search_gateway._filters``.
They are separate files by packaging necessity (flat ``/var/task``; the API
bundle and the worker bundle share no audit module), so these tests pin the
behaviour both ways: clause-for-clause equality on a representative query, plus
the worker-specific paging contract.
"""

from unittest.mock import MagicMock, patch

import pytest

from audit.api.models import ActivityQueryRequest
from audit.api.search_gateway import _filters as api_filters
from audit.workers.export_activity.search_gateway import build_filters, fetch_page

_QUERY = {
    "tenant_id": "tenant-1",
    "detail_type": "TeamDeleted",
    "source": "media-lake.teams",
    "actor_id": "user:u-1",
    "actor_type": "user",
    "action_type": "deleted",
    "resource_type": "team",
    "resource_id": "team-1",
    "severity": "warning",
    "q": "ann",
    "created_after": "2026-01-01",
    "created_before": "2026-02-01",
    "include_auth_decisions": False,
}


class TestParityWithTheApi:
    def test_same_clauses_for_the_same_query(self):
        api_must, api_must_not = api_filters(ActivityQueryRequest(**_QUERY))
        worker_must, worker_must_not = build_filters(dict(_QUERY))
        assert worker_must == api_must
        assert worker_must_not == api_must_not

    def test_same_clauses_for_a_platform_scope_query(self):
        query = {"tenant_id": None, "platform_scope": True, "include_auth_decisions": True}
        api_must, api_must_not = api_filters(ActivityQueryRequest(**query))
        worker_must, worker_must_not = build_filters(query)
        assert worker_must == api_must
        assert worker_must_not == api_must_not

    def test_scopeless_export_is_denied(self):
        with pytest.raises(Exception) as exc_info:
            build_filters({})
        assert type(exc_info.value).__name__ == "FgacDenialError"


class TestFetchPage:
    def _client(self, hits):
        client = MagicMock()
        client.search.return_value = {"hits": {"hits": hits}}
        return client

    def test_full_page_returns_the_last_sort_for_resume(self):
        hits = [
            {"_source": {"event_id": "evt-2"}, "sort": ["t2", "evt-2"]},
            {"_source": {"event_id": "evt-1"}, "sort": ["t1", "evt-1"]},
        ]
        with patch("audit.workers.export_activity.search_gateway._get_client") as gc:
            gc.return_value = self._client(hits)
            docs, next_after = fetch_page({"tenant_id": "tenant-1"}, None, 2)
        assert [d["event_id"] for d in docs] == ["evt-2", "evt-1"]
        assert next_after == ["t1", "evt-1"]

    def test_short_page_ends_the_stream(self):
        hits = [{"_source": {"event_id": "evt-1"}, "sort": ["t1", "evt-1"]}]
        with patch("audit.workers.export_activity.search_gateway._get_client") as gc:
            gc.return_value = self._client(hits)
            _, next_after = fetch_page({"tenant_id": "tenant-1"}, None, 2)
        assert next_after is None

    def test_search_after_is_passed_through(self):
        with patch("audit.workers.export_activity.search_gateway._get_client") as gc:
            gc.return_value = self._client([])
            fetch_page({"tenant_id": "tenant-1"}, ["t9", "evt-9"], 2)
            body = gc.return_value.search.call_args[1]["body"]
        assert body["search_after"] == ["t9", "evt-9"]
        assert [next(iter(s)) for s in body["sort"]] == ["timestamp", "event_id"]
