"""Tenant erasure of the OpenSearch activity-events documents."""

from __future__ import annotations

import pytest
from domain.exceptions import FgacDenialError, OpenSearchError
from infra import search_erasure
from opensearchpy.exceptions import AuthorizationException, OpenSearchException

KEPT = ["TenantDeleted", "TenantDeletionRequested", "TenantDataErased", "TenantErasureVerified"]


DENIED = "no permissions for [indices:admin/refresh]"


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(search_erasure.time, "sleep", lambda _s: None)


def _no_refresh(kw):
    """The activity-audit role holds no indices:admin/refresh: asking for one is a 403."""
    if kw.get("refresh"):
        raise AuthorizationException(403, DENIED)


class FakeClient:
    def __init__(self, *, remaining=0, failures=None, deleted=(3, 0), kept_hits=()):
        self.dbq: list[dict] = []
        self.bulk_bodies: list[list] = []
        self._deleted = list(deleted)
        self._remaining = [remaining] if isinstance(remaining, int) else list(remaining)
        self.counts = 0
        self._failures = failures or []
        self._kept = list(kept_hits)

    def delete_by_query(self, index, body, **kw):
        _no_refresh(kw)
        self.dbq.append({"index": index, "body": body, **kw})
        n = self._deleted.pop(0) if self._deleted else 0
        return {"deleted": n, "version_conflicts": 0, "failures": self._failures}

    def count(self, index, body):
        self.counts += 1
        i = min(self.counts - 1, len(self._remaining) - 1)
        return {"count": self._remaining[i]}

    def search(self, index, body, **_kw):
        return {"hits": {"hits": self._kept}}

    def bulk(self, body, **kw):
        _no_refresh(kw)
        self.bulk_bodies.append(body)
        return {"errors": False, "items": []}


def test_deletes_the_tenant_from_every_generation_except_the_kept_events():
    """Every pattern is swept — including the legacy pre-rebuild families, whose
    indexes still hold tenant PII on an upgraded deployment (a wildcard matching
    no index is a no-op)."""
    client = FakeClient()
    deleted = search_erasure.erase_tenant_search_documents(client, "t-1")
    assert {c["index"] for c in client.dbq} == set(search_erasure.INDEX_PATTERNS)
    assert set(search_erasure.INDEX_PATTERNS) == {
        "activity-events-*",
        "audit-logs-*",
        "activity-logs-*",
    }
    query = client.dbq[0]["body"]["query"]["bool"]
    assert query["filter"] == [{"term": {"tenant_id": "t-1"}}]
    assert query["must_not"] == [{"terms": {"detail_type": KEPT}}]
    assert deleted == 3


def test_delete_by_query_is_bounded_and_does_not_slice():
    client = FakeClient()
    search_erasure.erase_tenant_search_documents(client, "t-1")
    call = client.dbq[0]
    assert call["max_docs"] == search_erasure.BATCH_DOCS
    assert call["conflicts"] == "proceed"
    assert call["wait_for_completion"] is True
    assert "slices" not in call


def test_repeats_until_a_pass_deletes_nothing():
    client = FakeClient(deleted=(5000, 2000, 0, 0, 0))
    assert search_erasure.erase_tenant_search_documents(client, "t-1") == 7000
    assert len([c for c in client.dbq if c["index"] == "activity-events-*"]) == 3


def test_a_bulk_failure_in_the_delete_raises():
    client = FakeClient(failures=[{"cause": {"type": "cluster_block_exception"}}])
    with pytest.raises(OpenSearchError):
        search_erasure.erase_tenant_search_documents(client, "t-1")


def test_documents_left_after_the_passes_raise_after_bounded_count_retries():
    client = FakeClient(remaining=2)
    with pytest.raises(OpenSearchError, match="remain"):
        search_erasure.erase_tenant_search_documents(client, "t-1")
    assert client.counts == search_erasure.COUNT_TRIES


def test_the_count_waits_for_the_deletes_to_become_visible():
    client = FakeClient(remaining=[4, 2, 0])
    assert search_erasure.erase_tenant_search_documents(client, "t-1") == 3
    # Two non-zero counts then the refresh lands, plus one clean count for each
    # of the remaining (legacy) patterns.
    assert client.counts == 3 + (len(search_erasure.INDEX_PATTERNS) - 1)


def test_intermediate_counts_log_below_error_and_only_the_final_failure_raises(caplog):
    import logging

    client = FakeClient(remaining=[4, 2, 0])
    with caplog.at_level(logging.INFO):
        search_erasure.erase_tenant_search_documents(client, "t-1")
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


class LateIndex:
    """Documents indexed around the delete and searchable only at a later refresh."""

    def __init__(self, searchable, late):
        self.searchable = searchable
        self.late = late

    def delete_by_query(self, index, body, **_kw):
        n, self.searchable = self.searchable, 0
        return {"deleted": n, "version_conflicts": 0, "failures": []}

    def count(self, index, body):
        self.searchable, self.late = self.searchable + self.late, 0  # the refresh lands
        return {"count": self.searchable}

    def search(self, index, body, **_kw):
        return {"hits": {"hits": []}}


def test_documents_that_become_searchable_after_the_delete_are_deleted_in_a_new_round(caplog):
    """Reproduces the leftover ERROR: a document the delete could not see shows up in a later
    count, and waiting never removes it, so every count of the old loop failed."""
    import logging

    client = LateIndex(searchable=3, late=2)
    with caplog.at_level(logging.INFO):
        deleted = search_erasure.erase_tenant_search_documents(client, "t-1")
    assert deleted == 5
    assert client.searchable == 0
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_no_call_asks_for_a_refresh():
    client = FakeClient(
        kept_hits=[{"_index": "activity-events-000001", "_id": "e1", "_source": {}}]
    )
    search_erasure.erase_tenant_search_documents(client, "t-1")
    assert all("refresh" not in c for c in client.dbq)
    assert not hasattr(client, "refresh") and client.bulk_bodies


def test_a_refresh_request_would_be_denied():
    with pytest.raises(AuthorizationException):
        FakeClient().delete_by_query("activity-events-*", {}, refresh=True)


def test_a_denied_delete_is_a_fgac_denial():
    class Denied(FakeClient):
        def delete_by_query(self, *a, **k):
            raise AuthorizationException(
                403, "no permissions for [indices:data/write/delete/byquery]"
            )

    with pytest.raises(FgacDenialError):
        search_erasure.erase_tenant_search_documents(Denied(), "t-1")


def test_a_kept_event_is_rewritten_without_personal_fields():
    hit = {
        "_index": "activity-events-000001",
        "_id": "e1",
        "_source": {
            "event_id": "e1",
            "tenant_id": "t-1",
            "detail_type": "TenantDeletionRequested",
            "actor_id": "user:u-ann",
            "actor_label": "Ann Smith",
            "resource_id": "t-1",
            "resource_label": "Acme",
            "summary": "Ann Smith requested_deletion tenant Acme",
            "detail": {"tenant_id": "t-1", "requested_by": "ann@example.com", "name": "Acme"},
        },
    }
    client = FakeClient(kept_hits=[hit])
    search_erasure.erase_tenant_search_documents(client, "t-1")
    action, doc = client.bulk_bodies[0]
    assert action == {"index": {"_index": "activity-events-000001", "_id": "e1"}}
    assert doc["detail"] == {"tenant_id": "t-1", "requested_by": ""}
    # Who acted stays, by id only: the kept row records who deleted the tenant.
    assert doc["actor_id"] == "user:u-ann"
    assert doc["actor_label"] == "" and doc["resource_label"] == ""
    assert doc["summary"] == "TenantDeletionRequested"
    assert "ann@example.com" not in str(doc) and "Acme" not in str(doc)
    assert "Ann Smith" not in str(doc)


class TransportError(OpenSearchException):
    """An HTTP failure carrying the status the real client's TransportError exposes."""

    def __init__(self, status_code, *args):
        super().__init__(status_code, *args)
        self.status_code = status_code


class _Busy(FakeClient):
    """Answers 429 (scroll contexts exhausted) the first ``busy`` delete calls."""

    def __init__(self, busy, **kw):
        super().__init__(**kw)
        self.busy = busy
        self.attempts = 0

    def delete_by_query(self, index, body, **kw):
        self.attempts += 1
        if self.attempts <= self.busy:
            raise TransportError(
                429, "too_many_requests", "too many scroll contexts. Must be <= 500"
            )
        return super().delete_by_query(index, body, **kw)


def test_delete_by_query_holds_small_short_lived_scroll_contexts():
    client = FakeClient()
    search_erasure.erase_tenant_search_documents(client, "t-1")
    call = client.dbq[0]
    assert call["scroll_size"] == search_erasure.SCROLL_SIZE <= 500
    assert call["scroll"] == search_erasure.SCROLL_KEEPALIVE
    assert {c["index"] for c in client.dbq} == set(search_erasure.INDEX_PATTERNS)


def test_a_429_is_retried_with_a_warning_per_retry_and_no_error(caplog, monkeypatch):
    pauses = []
    monkeypatch.setattr(search_erasure.time, "sleep", pauses.append)
    client = _Busy(busy=3)
    with caplog.at_level("INFO"):
        deleted = search_erasure.erase_tenant_search_documents(client, "t-1")
    assert deleted == 3
    assert len([r for r in caplog.records if r.levelname == "WARNING"]) == 3
    assert not [r for r in caplog.records if r.levelname == "ERROR"]
    assert len(pauses) == 3
    for n, pause in enumerate(pauses):
        assert 0 <= pause <= min(search_erasure.RETRY_429_CAP, search_erasure.RETRY_429_BASE * 2**n)


def test_a_429_that_never_clears_logs_one_error_and_raises(caplog):
    client = _Busy(busy=10_000)
    with caplog.at_level("INFO"), pytest.raises(OpenSearchError):
        search_erasure.erase_tenant_search_documents(client, "t-1")
    assert client.attempts == search_erasure.RETRY_429_TRIES
    assert len([r for r in caplog.records if r.levelname == "ERROR"]) == 1
    assert len([r for r in caplog.records if r.levelname == "WARNING"]) == (
        search_erasure.RETRY_429_TRIES - 1
    )


def test_a_non_429_failure_is_not_retried():
    class _Broken(FakeClient):
        calls = 0

        def delete_by_query(self, index, body, **kw):
            _Broken.calls += 1
            raise TransportError(500, "boom")

    with pytest.raises(OpenSearchError):
        search_erasure.erase_tenant_search_documents(_Broken(), "t-1")
    assert _Broken.calls == 1


def test_refuses_the_default_tenant():
    with pytest.raises(ValueError):
        search_erasure.erase_tenant_search_documents(FakeClient(), "default")
