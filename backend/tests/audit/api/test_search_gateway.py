"""Unit tests for the Activity API's OpenSearch read gateway.

The query shape against the activity-events index: alias/env resolution,
tiebroken sort + opaque cursor round-trip, facet aggregation parsing, the
single-event read, and error mapping.
"""

import importlib
import sys
from unittest.mock import MagicMock, patch

import pytest

from audit.api.models import ActivityQueryRequest
from audit.api.search_gateway import (
    ACTIVITY_EVENTS_READ_ALIAS,
    decode_cursor,
    encode_cursor,
    facet_activity_events,
    get_activity_event,
    search_activity_events,
)


def _q(**over) -> ActivityQueryRequest:
    base = {"tenant_id": "tenant-1", "page_size": 2}
    base.update(over)
    return ActivityQueryRequest(**base)


def _client(response):
    client = MagicMock()
    client.search.return_value = response
    return client


def _hit(event_id: str, ts: str) -> dict:
    return {
        "_source": {"event_id": event_id, "tenant_id": "tenant-1", "timestamp": ts},
        "sort": [ts, event_id],
    }


class TestListQueryShape:
    def test_queries_the_read_alias(self):
        with patch("audit.api.search_gateway._get_client") as gc:
            gc.return_value = _client({"hits": {"hits": []}})
            search_activity_events(_q())
            assert gc.return_value.search.call_args[1]["index"] == ACTIVITY_EVENTS_READ_ALIAS

    def test_sort_is_timestamp_then_event_id(self):
        """The event_id tiebreak is what makes search_after lossless inside one
        millisecond — a burst of pipeline events shares timestamps routinely."""
        with patch("audit.api.search_gateway._get_client") as gc:
            gc.return_value = _client({"hits": {"hits": []}})
            search_activity_events(_q())
            body = gc.return_value.search.call_args[1]["body"]
            assert [next(iter(s)) for s in body["sort"]] == ["timestamp", "event_id"]

    def test_full_page_yields_a_cursor_that_resumes_after_the_last_hit(self):
        hits = [_hit("evt-2", "2026-01-01T00:00:00Z"), _hit("evt-1", "2026-01-01T00:00:00Z")]
        with patch("audit.api.search_gateway._get_client") as gc:
            gc.return_value = _client({"hits": {"hits": hits}})
            result = search_activity_events(_q(page_size=2))
        assert decode_cursor(result["next_cursor"]) == ["2026-01-01T00:00:00Z", "evt-1"]

        # Feeding the cursor back produces a search_after at exactly those values.
        with patch("audit.api.search_gateway._get_client") as gc:
            gc.return_value = _client({"hits": {"hits": []}})
            search_activity_events(_q(page_size=2, cursor=result["next_cursor"]))
            body = gc.return_value.search.call_args[1]["body"]
            assert body["search_after"] == ["2026-01-01T00:00:00Z", "evt-1"]

    def test_short_page_means_no_cursor(self):
        """A page shorter than page_size is the last page; a cursor would invite
        one guaranteed-empty extra round trip per listing."""
        with patch("audit.api.search_gateway._get_client") as gc:
            gc.return_value = _client({"hits": {"hits": [_hit("evt-1", "t1")]}})
            result = search_activity_events(_q(page_size=2))
        assert result["next_cursor"] is None

    def test_malformed_cursor_raises_value_error(self):
        with pytest.raises(ValueError, match="cursor"):
            search_activity_events(_q(cursor="not-base64-json"))
        with pytest.raises(ValueError, match="cursor"):
            decode_cursor(encode_cursor([1, 2, 3]))  # wrong arity

    def test_non_scalar_cursor_elements_raise_value_error(self):
        """A crafted cursor with nested values must be a 400 (ValueError), not
        whatever OpenSearch does with an object in search_after."""
        with pytest.raises(ValueError, match="cursor"):
            decode_cursor(encode_cursor([{"ts": 1}, "evt-1"]))
        with pytest.raises(ValueError, match="cursor"):
            decode_cursor(encode_cursor([["2026-01-01"], "evt-1"]))
        with pytest.raises(ValueError, match="cursor"):
            decode_cursor(encode_cursor([None, "evt-1"]))


class TestFacets:
    _RESPONSE = {
        "hits": {"hits": []},
        "aggregations": {
            "action_type": {"buckets": [{"key": "deleted", "doc_count": 3}]},
            "resource_type": {"buckets": [{"key": "team", "doc_count": 3}]},
            "severity": {"buckets": [{"key": "info", "doc_count": 2}]},
            "source": {"buckets": []},
            "detail_type": {"buckets": []},
            "actor_id": {
                "buckets": [
                    {
                        "key": "user:u-1",
                        "doc_count": 3,
                        "label": {
                            "hits": {
                                "hits": [
                                    {"_source": {"actor_label": "Ann Smith", "actor_type": "user"}}
                                ]
                            }
                        },
                    }
                ]
            },
        },
    }

    def test_buckets_become_value_count_pairs(self):
        with patch("audit.api.search_gateway._get_client") as gc:
            gc.return_value = _client(self._RESPONSE)
            facets = facet_activity_events(_q())
        assert facets["action_type"] == [{"value": "deleted", "count": 3}]
        assert facets["severity"] == [{"value": "info", "count": 2}]

    def test_actor_facet_carries_the_label_beside_the_id(self):
        """The UID is the filter value; the label is what a human reads. Two
        users named Ann Smith therefore stay two distinct facet entries."""
        with patch("audit.api.search_gateway._get_client") as gc:
            gc.return_value = _client(self._RESPONSE)
            facets = facet_activity_events(_q())
        assert facets["actor_id"] == [
            {"value": "user:u-1", "count": 3, "label": "Ann Smith", "actor_type": "user"}
        ]

    def test_facets_run_size_zero(self):
        with patch("audit.api.search_gateway._get_client") as gc:
            gc.return_value = _client(self._RESPONSE)
            facet_activity_events(_q())
            assert gc.return_value.search.call_args[1]["body"]["size"] == 0


class TestGetById:
    def test_tenant_scoped_read_terms_on_both(self):
        with patch("audit.api.search_gateway._get_client") as gc:
            gc.return_value = _client({"hits": {"hits": [_hit("evt-1", "t1")]}})
            record = get_activity_event("evt-1", tenant_id="tenant-1", platform_scope=False)
            body = gc.return_value.search.call_args[1]["body"]
        assert record["event_id"] == "evt-1"
        assert {"term": {"event_id": "evt-1"}} in body["query"]["bool"]["must"]
        assert {"term": {"tenant_id": "tenant-1"}} in body["query"]["bool"]["must"]

    def test_missing_event_returns_none(self):
        with patch("audit.api.search_gateway._get_client") as gc:
            gc.return_value = _client({"hits": {"hits": []}})
            assert get_activity_event("nope", tenant_id="tenant-1", platform_scope=False) is None

    def test_scopeless_read_is_denied(self):
        with pytest.raises(Exception) as exc_info:
            get_activity_event("evt-1", tenant_id=None, platform_scope=False)
        assert type(exc_info.value).__name__ == "FgacDenialError"


class TestAliasResolution:
    def _reload(self):
        return importlib.reload(sys.modules["audit.api.search_gateway"])

    def test_default_alias(self, monkeypatch):
        monkeypatch.delenv("ACTIVITY_EVENTS_READ_ALIAS", raising=False)
        module = self._reload()
        try:
            assert module.ACTIVITY_EVENTS_READ_ALIAS == "activity-events-read"
        finally:
            self._reload()

    def test_env_override(self, monkeypatch):
        monkeypatch.setenv("ACTIVITY_EVENTS_READ_ALIAS", "custom-activity-read")
        module = self._reload()
        try:
            assert module.ACTIVITY_EVENTS_READ_ALIAS == "custom-activity-read"
        finally:
            monkeypatch.delenv("ACTIVITY_EVENTS_READ_ALIAS", raising=False)
            self._reload()


class TestErrorMapping:
    def test_authorization_exception_maps_to_fgac_denial(self):
        from opensearchpy.exceptions import AuthorizationException

        with patch("audit.api.search_gateway._get_client") as gc:
            client = MagicMock()
            client.search.side_effect = AuthorizationException(403, "denied")
            gc.return_value = client
            with pytest.raises(Exception) as exc_info:
                search_activity_events(_q())
        assert type(exc_info.value).__name__ == "FgacDenialError"

    def test_other_opensearch_errors_map_to_opensearch_error(self):
        from opensearchpy.exceptions import OpenSearchException

        with patch("audit.api.search_gateway._get_client") as gc:
            client = MagicMock()
            client.search.side_effect = OpenSearchException("boom")
            gc.return_value = client
            with pytest.raises(Exception) as exc_info:
                search_activity_events(_q())
        assert type(exc_info.value).__name__ == "OpenSearchError"
