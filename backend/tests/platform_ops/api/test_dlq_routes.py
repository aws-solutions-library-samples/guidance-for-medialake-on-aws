"""The DLQ inbox list routes, driven through the real resolver.

These pin route-layer behaviours that the service-level suite cannot see, because
it never exercises query-string handling:

1. **"Any status" is a real spelling.** The filter dropdown offered "Any status",
   the UI spelled it by omitting the parameter, and the server defaults an absent
   status to pending — so "any" showed pending. ``status=any`` now widens the scope
   server-side, including across GSI1's per-status partitions.
2. **Search is a search.** ``search=asset`` must find ``ASSET_NOT_FOUND`` — the
   previous shape routed the search box through the exact-match ``errorCode``
   filter, where typing anything but the literal code matched nothing.
3. **The headline count agrees with the rows.** ``totalItems`` was computed before
   the filters ran, so a filtered inbox said "3 groups, 500 messages".
4. **A group drill-down inherits the status filter**, so expanding a row lists the
   population its count was computed from.
5. **A dry-run discard is a dry run wherever the flag was put.** Replay reads
   ``dryRun`` from the query string (the edge authorizer cannot see a body);
   discard read it from the body only, so ``?dryRun=true`` on a discard *executed*.
"""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace
from typing import Any

import pytest

from shared_utilities.dlq_events import group_id

DOMAIN = "entities"


def _stored(
    status: str = "pending",
    error_code: str = "ASSET_NOT_FOUND",
    queue_name: str = "ml2-dev-entities-index-dlq",
    severity: str = "HIGH",
    n: int = 0,
) -> dict[str, Any]:
    """A stored item as the repository returns it."""
    return {
        "SK": f"DLQEVENT#{DOMAIN}#processing#{status}-{error_code}-{n}",
        "tenant_id": "t-1",
        "domain": DOMAIN,
        "queue_name": queue_name,
        "dlq_kind": "redrive",
        "error_code": error_code,
        "retryability": "retryable",
        "failure_class": "processing",
        "severity": severity,
        "status": status,
        "attempt_count": 1,
        "first_seen_at": "2026-07-01T00:00:00+00:00",
        "last_seen_at": "2026-07-02T00:00:00+00:00",
        "payload_truncated": False,
        "taxonomy_version": 1,
        "replay_target_url": "https://sqs.us-east-1.amazonaws.com/1/q",
        "original_message": "{}",
    }


class _FakeRepo:
    """In-memory stand-in honouring the repository's paging contract.

    Cursors are plain offsets, which is enough: the routes treat the repository's
    cursor as opaque, and what is under test is the route's own walk across
    statuses, not DynamoDB's paging.
    """

    def __init__(self, items_by_status: dict[str, list[dict[str, Any]]]) -> None:
        self.items_by_status = items_by_status
        self.collect_calls: list[dict[str, Any]] = []
        self.group_calls: list[dict[str, Any]] = []

    def _page(self, items, limit, cursor):
        offset = int(cursor) if cursor else 0
        page = items[offset : offset + limit]
        following = offset + limit
        return page, (str(following) if following < len(items) else None)

    def collect(self, *, tenant_id=None, domain=None, status="pending", cap):
        self.collect_calls.append({"domain": domain, "status": status, "cap": cap})
        if status is None:
            items = [item for stored in self.items_by_status.values() for item in stored]
        else:
            items = self.items_by_status.get(status, [])
        return items[:cap]

    def list_by_status(self, *, tenant_id, status="pending", limit=50, cursor=None):
        return self._page(self.items_by_status.get(status, []), limit, cursor)

    def list_by_domain(self, *, domain, limit=50, cursor=None, status=None):
        items = [
            item
            for stored in self.items_by_status.values()
            for item in stored
            if item["domain"] == domain and (not status or item["status"] == status)
        ]
        return self._page(items, limit, cursor)

    def list_by_group(self, *, domain, error_code, limit=50, cursor=None, status=None):
        self.group_calls.append({"domain": domain, "error_code": error_code, "status": status})
        items = [
            item
            for stored in self.items_by_status.values()
            for item in stored
            if item["domain"] == domain
            and item["error_code"] == error_code
            and (not status or item["status"] == status)
        ]
        return self._page(items, limit, cursor)


def _event(method: str, path: str, query: dict[str, str] | None = None, body: str | None = None):
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "headers": {"Content-Type": "application/json"},
        "multiValueHeaders": {},
        "queryStringParameters": query,
        "multiValueQueryStringParameters": None,
        "pathParameters": None,
        "stageVariables": None,
        "body": body if body is not None else ("{}" if method == "POST" else None),
        "isBase64Encoded": False,
        "requestContext": {
            "requestId": "test-request",
            "stage": "v1",
            "httpMethod": method,
            "path": f"/v1{path}",
            "resourcePath": path,
            "identity": {"sourceIp": "127.0.0.1"},
            "authorizer": {
                "principalId": "u-1",
                "tenantId": "t-1",
                "permissions": json.dumps(["platform.observability:read"]),
                "principalType": "USER",
            },
        },
    }


def _resolve(handler_module, method, path, query=None, body=None) -> dict[str, Any]:
    context = SimpleNamespace(
        function_name="test",
        memory_limit_in_mb=256,
        invoked_function_arn="arn:aws:lambda:us-east-1:123456789012:function:test",
        aws_request_id="test-request",
        get_remaining_time_in_millis=lambda: 30000,
    )
    return handler_module.app.resolve(_event(method, path, query, body), context)


def _data(response: dict[str, Any]) -> dict[str, Any]:
    assert response["statusCode"] == 200, response.get("body")
    return json.loads(response["body"])["data"]


@pytest.fixture
def inbox(monkeypatch):
    """The DLQ routes with the repository and the auth gate faked."""
    import handler as handler_module
    from routes import dlq as module

    from shared_utilities.request_context import RequestContext

    monkeypatch.setattr(
        module,
        "require_observability_access",
        lambda: RequestContext(
            permissions=["platform.observability:read"], tenant_id="t-1", is_admin=True
        ),
    )
    fake = _FakeRepo(
        {
            "pending": [
                _stored(n=0),
                _stored(n=1, severity="LOW", error_code="TIMEOUT", queue_name="ml2-dev-other-q"),
                _stored(n=2),
            ],
            "replaying": [_stored(status="replaying", n=0)],
            "resolved": [],
            "discarded": [_stored(status="discarded", n=0, error_code="TIMEOUT")],
        }
    )
    monkeypatch.setattr(module, "_repository", fake)
    return handler_module, fake


GROUPS = "/platform/observability/dlq/groups"
EVENTS = "/platform/observability/dlq/events"


class TestGroupStatusScope:
    def test_an_absent_status_still_means_pending(self, inbox):
        """The inbox is a work queue: a caller who said nothing gets the rows that
        need a decision, not four states of history."""
        handler, fake = inbox
        data = _data(_resolve(handler, "GET", GROUPS))
        assert {call["status"] for call in fake.collect_calls} == {"pending"}
        assert data["totalItems"] == 3

    def test_status_any_spans_every_lifecycle_state(self, inbox):
        """Selecting "Any status" must send ``status=any``: an absent status
        defaults to pending, so omitting it would silently show only pending
        items."""
        handler, fake = inbox
        data = _data(_resolve(handler, "GET", GROUPS, {"status": "any"}))
        assert data["totalItems"] == 5
        statuses = [call["status"] for call in fake.collect_calls]
        assert "pending" in statuses and "discarded" in statuses

    def test_status_any_survives_the_in_app_filters(self, inbox):
        """`status=any` must be scope-widening, not a clause — left in the filter
        set it would exact-match item statuses and silently empty the inbox."""
        handler, _ = inbox
        data = _data(_resolve(handler, "GET", GROUPS, {"status": "any"}))
        assert len(data["groups"]) > 0


class TestGroupHeadlineCount:
    def test_total_items_reflects_the_filtered_view(self, inbox):
        """ "3 groups, 500 messages" under a filter was the raw scope count being
        reported next to filtered rows."""
        handler, _ = inbox
        data = _data(_resolve(handler, "GET", GROUPS, {"severity": "LOW"}))
        assert len(data["groups"]) == 1
        assert data["totalItems"] == 1


class TestSearch:
    def test_search_is_a_case_insensitive_substring_on_the_error_code(self, inbox):
        handler, _ = inbox
        data = _data(_resolve(handler, "GET", GROUPS, {"search": "asset"}))
        assert [group["errorCode"] for group in data["groups"]] == ["ASSET_NOT_FOUND"]

    def test_search_also_looks_at_the_queue_name(self, inbox):
        """The placeholder promises "Error code or queue"; the queue half never
        worked because nothing was ever matched against it."""
        handler, _ = inbox
        data = _data(_resolve(handler, "GET", GROUPS, {"search": "other-q"}))
        assert [group["errorCode"] for group in data["groups"]] == ["TIMEOUT"]

    def test_the_error_code_filter_stays_exact(self, inbox):
        """`errorCode=` is an API contract, not a search box — substring semantics
        belong to `search` alone."""
        handler, _ = inbox
        data = _data(_resolve(handler, "GET", GROUPS, {"errorCode": "ASSET"}))
        assert data["groups"] == []


class TestGroupDrilldown:
    def test_the_member_listing_inherits_the_status_filter(self, inbox):
        """Expanding a pending-scoped row must list the population its count was
        computed from, not the group's full history."""
        handler, fake = inbox
        gid = group_id(DOMAIN, "ASSET_NOT_FOUND")
        data = _data(_resolve(handler, "GET", EVENTS, {"groupId": gid, "status": "pending"}))
        assert fake.group_calls[-1]["status"] == "pending"
        assert all(item["status"] == "pending" for item in data["items"])

    def test_status_any_lists_every_member(self, inbox):
        handler, fake = inbox
        gid = group_id(DOMAIN, "TIMEOUT")
        data = _data(_resolve(handler, "GET", EVENTS, {"groupId": gid, "status": "any"}))
        assert fake.group_calls[-1]["status"] is None
        assert {item["status"] for item in data["items"]} == {"pending", "discarded"}


class TestAnyStatusPagination:
    """`status=any` without a domain has no single index to walk — GSI1 embeds the
    status in its partition key — so the route pages across the four statuses under
    one composite cursor."""

    def test_one_page_fills_across_a_status_boundary(self, inbox):
        handler, _ = inbox
        data = _data(_resolve(handler, "GET", EVENTS, {"status": "any", "pageSize": "4"}))
        assert len(data["items"]) == 4
        assert {item["status"] for item in data["items"]} == {"pending", "replaying"}
        assert data["pagination"]["nextCursor"]

    def test_the_cursor_walks_the_whole_scope_without_repeats(self, inbox):
        handler, _ = inbox
        seen: list[str] = []
        cursor: str | None = None
        for _ in range(10):
            query = {"status": "any", "pageSize": "2"}
            if cursor:
                query["cursor"] = cursor
            data = _data(_resolve(handler, "GET", EVENTS, query))
            seen.extend(item["eventId"] for item in data["items"])
            cursor = data["pagination"]["nextCursor"]
            if not cursor:
                break
        assert len(seen) == 5
        assert len(set(seen)) == 5

    def test_a_corrupt_cursor_restarts_rather_than_failing(self, inbox):
        """Matches the repository's own cursor policy: the cursor is a value only we
        mint, so a bad one is our bug and a restarted read beats a 500."""
        handler, _ = inbox
        bad = base64.urlsafe_b64encode(b'{"nope": true}').decode()
        data = _data(
            _resolve(handler, "GET", EVENTS, {"status": "any", "pageSize": "4", "cursor": bad})
        )
        assert len(data["items"]) == 4


class TestDiscardDryRunPlacement:
    def test_dry_run_in_the_query_string_is_honoured(self, inbox):
        """Replay reads `dryRun` from the query because the edge authorizer cannot
        see a body. A client that learned that spelling and applied it to discard
        used to have its *preview* execute — the one outcome a dry run exists to
        prevent."""
        handler, _ = inbox
        gid = group_id(DOMAIN, "ASSET_NOT_FOUND")
        response = _resolve(
            handler,
            "POST",
            f"/platform/observability/dlq/groups/{gid}/discard",
            {"dryRun": "true"},
            body=json.dumps({"reason": "cleanup"}),
        )
        data = _data(response)
        assert data["dryRun"] is True
        # The group's actionable members: two pending plus one replaying.
        assert data["matched"] == 3
