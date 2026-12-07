"""Every observability route, driven through the real resolver.

**Why this file exists.** Every other test in this directory calls the service layer
directly. That left one whole layer untested — the resolver — and a bug lived there:
each route in ``routes/observability.py`` was annotated ``-> dict[str, Any]`` while
returning ``json_response(...)``, which is a Powertools ``Response`` whose body is a
JSON *string*. With ``enable_validation=True`` on the resolver, Powertools validates
the response against that annotation, the string fails, and the route answers
``422 {"detail": [{"loc": ["response"], "type": "dict_type"}]}`` *after* doing all its
work.

So the entire Platform Observability API returned 422 on a real deployment while the
whole suite was green, synth was clean and CloudFormation reported success. It was
found by calling the API. These tests are the cheap version of that call: they assert
the status code and the envelope for every route, with the services faked, so the
resolver itself is what is under test.

The assertion to keep is ``!= 422``, and specifically the *response* validation error.
A future route that returns a bare dict, a Pydantic model, or a ``Response`` is all
fine — what must never happen again is the framework rejecting the handler's own
output on the way out.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

DOMAIN = "assets"


@dataclass
class _FakeComposed:
    end: str = "2026-07-29T12:00:00Z"


class _FakeComposer:
    """Answers every call the routes make, with the smallest valid-shaped payload.

    Deliberately not a ``MagicMock``: a mock returns another mock for any attribute,
    which would let a route call something that does not exist and still pass. Every
    method here is one a route actually calls.
    """

    def __init__(self) -> None:
        self.config = SimpleNamespace(
            domains=[DOMAIN, "connectors"],
            resource_prefix="ml2",
            environment="dev",
            region="us-east-1",
        )
        self.scopes: list[Any] = []

    def compose(self, _window: str, *, scope: Any = None) -> _FakeComposed:
        """Records the scope so a test can assert the cheap path is actually taken."""
        self.scopes.append(scope)
        return _FakeComposed()

    def timeline_payload(self, _composed: _FakeComposed) -> dict[str, Any]:
        return {"buckets": [], "domains": []}

    def current_payload(self, _composed: _FakeComposed) -> dict[str, Any]:
        return {"domains": [], "band": "healthy"}

    def domain_payload(self, _composed: _FakeComposed, domain: str) -> dict[str, Any] | None:
        if domain not in self.config.domains:
            return None
        return {"domain": domain, "band": "healthy", "series": {}, "issues": [], "queues": []}

    def api_payload(self, _composed: _FakeComposed) -> dict[str, Any]:
        return {"requests": []}

    def queues_payload(self) -> dict[str, Any]:
        return {"queues": []}

    def service_detail(self, domain: str, _window: str) -> dict[str, Any] | None:
        if domain not in self.config.domains:
            return None
        return {"domain": domain, "functions": [], "queues": [], "window": _window}


class _FakeMarkers:
    def markers(self, _start, _end) -> list:
        return []

    def alarm_markers(self, _start, _end) -> list:
        return []

    def deploy_markers(self, _start, _end) -> list:
        return []


class _FakeS3Vectors:
    """Stands in for the S3 Vectors console adapter.

    Included here because this file's job is "no route answers 422", and the S3
    Vectors routes return the same ``json_response`` envelope through the same
    validating resolver — so they carry the same annotation hazard the observability
    routes were caught by.
    """

    def health_summary(self) -> dict[str, Any]:
        return {"id": "s3vectors", "name": "S3 Vectors", "band": "healthy", "metrics": {}}

    def list_presets(self) -> list[dict[str, Any]]:
        return [{"id": "list_indexes", "name": "List", "description": "d", "parameters": []}]

    def run_preset(self, tool_id: str, _params: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "tookMs": 1, "result": {"tool": tool_id}}

    def indexes_payload(self) -> dict[str, Any]:
        return {"bucket": "ml2-dev-vectors", "indexes": []}

    def index_detail_payload(self, index: str) -> dict[str, Any]:
        return {"index": {"indexName": index, "dimension": 384}}

    def query_index(self, **_kwargs) -> dict[str, Any]:
        return {"ok": True, "tookMs": 1, "result": {"vectors": []}}


@pytest.fixture
def routes(monkeypatch):
    """The route module with its dependencies faked, ready to resolve events."""
    import handler as handler_module
    from routes import observability as module
    from routes import s3vectors as s3vectors_module

    from shared_utilities.request_context import RequestContext

    composer = _FakeComposer()
    monkeypatch.setattr(module, "_health", lambda: composer)
    monkeypatch.setattr(module, "_marker_service", lambda: _FakeMarkers())
    monkeypatch.setattr(
        module,
        "require_observability_access",
        lambda: RequestContext(
            permissions=["platform.observability:read"], tenant_id="t-1", is_admin=True
        ),
    )
    monkeypatch.setattr(
        module,
        "run_domain_selftest",
        lambda domain, tenant_id=None: {"domain": domain, "band": "healthy", "checks": []},
    )

    # The console plane gates on platform admin rather than observability read.
    monkeypatch.setattr(s3vectors_module, "s3vectors_console", _FakeS3Vectors())
    monkeypatch.setattr(
        s3vectors_module,
        "require_platform_admin",
        lambda: RequestContext(
            permissions=["platform.console:execute"], tenant_id="t-1", is_admin=True
        ),
    )
    monkeypatch.setattr(
        s3vectors_module.audit,
        "record_command",
        lambda **_kwargs: None,
    )
    return handler_module


def _event(
    method: str, path: str, query: dict[str, str] | None = None, body: str | None = None
) -> dict[str, Any]:
    """A REST proxy event shaped the way API Gateway actually sends one.

    ``body`` defaults to ``{}`` for a POST, which suits every route whose request
    model is all-optional. Routes with a required field need a real body, or response
    validation would answer 422 for the request rather than the response — the
    opposite of what this file is testing.
    """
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


def _resolve(
    routes,
    method: str,
    path: str,
    query: dict[str, str] | None = None,
    body: str | None = None,
) -> dict[str, Any]:
    context = SimpleNamespace(
        function_name="test",
        memory_limit_in_mb=256,
        invoked_function_arn="arn:aws:lambda:us-east-1:123456789012:function:test",
        aws_request_id="test-request",
        get_remaining_time_in_millis=lambda: 30000,
    )
    return routes.app.resolve(_event(method, path, query, body), context)


ROUTES = [
    ("GET", "/platform/observability/timeline", None),
    ("GET", "/platform/observability/markers", None),
    ("GET", "/platform/observability/health", None),
    ("GET", f"/platform/observability/health/{DOMAIN}", None),
    ("GET", f"/platform/observability/service/{DOMAIN}", None),
    ("GET", "/platform/observability/metrics", None),
    ("GET", "/platform/observability/metrics", {"domain": DOMAIN}),
    ("GET", "/platform/observability/queues", None),
    ("POST", f"/platform/observability/selftest/{DOMAIN}", None),
    # S3 Vectors console. The query route is exercised separately because its
    # request model has a required field and an empty body would 422 on the
    # request, which is not what this guard is about.
    ("GET", "/platform/services/s3vectors/health", None),
    ("GET", "/platform/services/s3vectors/tools", None),
    ("GET", "/platform/services/s3vectors/indexes", None),
    ("GET", "/platform/services/s3vectors/indexes/vec-s3-0002", None),
    ("POST", "/platform/services/s3vectors/tools/list_indexes", None),
]


class TestNoRouteFailsResponseValidation:
    """The regression guard for the 422. One case per route."""

    @pytest.mark.parametrize(("method", "path", "query"), ROUTES)
    def test_the_route_answers_200(self, routes, method, path, query):
        response = _resolve(routes, method, path, query)
        assert response["statusCode"] == 200, response.get("body")

    @pytest.mark.parametrize(("method", "path", "query"), ROUTES)
    def test_the_route_never_answers_a_response_validation_error(self, routes, method, path, query):
        """Asserted separately from the 200 because this is the specific failure, and
        a future change that makes a route legitimately return 400 or 404 should not
        quietly take the 422 guard with it."""
        response = _resolve(routes, method, path, query)
        assert response["statusCode"] != 422

    def test_the_s3vectors_query_route_answers_200_with_a_valid_body(self, routes):
        """Its own case because ``index`` is required, so the shared empty body would
        fail request validation and say nothing about the response envelope."""
        response = _resolve(
            routes,
            "POST",
            "/platform/services/s3vectors/query",
            None,
            '{"index": "vec-s3-0002", "key": "asset-1", "topK": 5}',
        )
        assert response["statusCode"] == 200, response.get("body")
        assert response["statusCode"] != 422
        assert '"loc":["response"]' not in response["body"].replace(" ", "")

    @pytest.mark.parametrize(("method", "path", "query"), ROUTES)
    def test_the_body_is_the_platform_envelope(self, routes, method, path, query):
        """A 200 with the wrong body shape would still break every caller. ``data``
        is the invariant the frontend's client unwraps."""
        body = json.loads(_resolve(routes, method, path, query)["body"])
        assert "data" in body
        assert isinstance(body["data"], dict)


class TestCompositionIsScopedToWhatThePayloadRenders:
    """The cheap endpoint must not compose the whole platform to render four series.

    ``GET /metrics`` with no ``?domain=`` renders only the edge-level REST API series.
    It used to request a full composition — every domain's SEARCH expressions and
    every queue's metrics — and then read four values out of it, which measured ~3.3s
    of handler time. These assert the scope reaching the composer, because that is the
    only observable difference between the cheap path and the expensive one.
    """

    def test_platform_metrics_asks_for_the_api_only_scope(self, routes):
        from routes import observability as module
        from services.health_service import ComposeScope

        _resolve(routes, "GET", "/platform/observability/metrics")

        assert module._health().scopes == [ComposeScope.API_ONLY]

    def test_a_domain_scoped_metrics_read_still_needs_the_full_composition(self, routes):
        """A domain's series come off its timeline row, so this one cannot be scoped
        down — and asking for FULL is also what keeps it on the timeline's cache
        entry instead of minting a third."""
        from routes import observability as module

        _resolve(routes, "GET", "/platform/observability/metrics", {"domain": DOMAIN})

        assert module._health().scopes == [None]

    def test_the_timeline_uses_the_full_composition(self, routes):
        from routes import observability as module

        _resolve(routes, "GET", "/platform/observability/timeline")

        assert module._health().scopes == [None]


class TestMarkersAreNoLongerOnTheTimelineRequest:
    """The timeline must not wait on CloudFormation history to return its bands.

    Marker collection walks ``DescribeStackEvents`` per stack against an API that
    throttles account-wide; measured on the deployed stack it overran its own 5s
    budget and the timeline rendered unmarked anyway after paying the wait. The
    annotations now come from their own request.
    """

    def test_the_timeline_does_not_collect_markers(self, routes, monkeypatch):
        from routes import observability as module

        called = False

        class _Exploding:
            def markers(self, _start, _end):
                nonlocal called
                called = True
                return []

        monkeypatch.setattr(module, "_marker_service", lambda: _Exploding())
        response = _resolve(routes, "GET", "/platform/observability/timeline")

        assert response["statusCode"] == 200
        assert called is False

    def test_the_timeline_still_carries_the_markers_key(self, routes):
        """Kept in the contract so a client reads an empty collection rather than
        having to special-case an absent field."""
        body = json.loads(_resolve(routes, "GET", "/platform/observability/timeline")["body"])

        assert body["data"]["markers"] == []

    def test_the_markers_endpoint_returns_them(self, routes):
        body = json.loads(_resolve(routes, "GET", "/platform/observability/markers")["body"])

        assert body["data"]["markers"] == []
        assert body["data"]["window"] == "24h"


class TestRealErrorsStillSurface:
    """The fix must not have been "stop validating anything"."""

    def test_an_unknown_domain_is_a_404_not_a_422(self, routes):
        response = _resolve(routes, "GET", "/platform/observability/health/nope")
        assert response["statusCode"] == 404

    def test_an_unknown_domain_selftest_is_a_404(self, routes):
        response = _resolve(routes, "POST", "/platform/observability/selftest/nope")
        assert response["statusCode"] == 404

    def test_an_unsupported_window_is_a_400(self, routes):
        """``?window=3y`` is refused rather than silently answered with the default,
        so a caller is never told about 24 hours when it asked for three years."""
        response = _resolve(routes, "GET", "/platform/observability/timeline", {"window": "3y"})
        assert response["statusCode"] == 400


class TestExplicitRanges:
    """``from``/``to`` — the brush-to-zoom path."""

    def test_a_range_is_answered_under_its_range_key(self, routes):
        now = datetime.now(UTC)
        start = int((now - timedelta(hours=2)).timestamp())
        end = int((now - timedelta(hours=1)).timestamp())
        response = _resolve(
            routes,
            "GET",
            "/platform/observability/service/" + DOMAIN,
            {"from": str(start), "to": str(end)},
        )
        assert response["statusCode"] == 200
        assert json.loads(response["body"])["data"]["window"] == f"range:{start}-{end}"

    def test_a_range_overrides_the_window_label(self, routes):
        now = datetime.now(UTC)
        start = int((now - timedelta(hours=2)).timestamp())
        end = int((now - timedelta(hours=1)).timestamp())
        response = _resolve(
            routes,
            "GET",
            "/platform/observability/markers",
            {"window": "7d", "from": str(start), "to": str(end)},
        )
        assert json.loads(response["body"])["data"]["window"].startswith("range:")

    def test_a_bad_range_is_a_400(self, routes):
        response = _resolve(
            routes,
            "GET",
            "/platform/observability/timeline",
            {"from": "2026-10-03T11:00:00Z", "to": "2026-10-03T10:00:00Z"},
        )
        assert response["statusCode"] == 400

    def test_a_range_bypasses_the_persisted_snapshot(self, routes, monkeypatch):
        from routes import observability as module

        def boom():
            raise AssertionError("snapshot cache consulted for a custom range")

        monkeypatch.setattr(module, "_snapshots", boom)
        now = datetime.now(UTC)
        response = _resolve(
            routes,
            "GET",
            "/platform/observability/timeline",
            {
                "from": str(int((now - timedelta(hours=3)).timestamp())),
                "to": str(int(now.timestamp())),
            },
        )
        assert response["statusCode"] == 200


class TestMarkerKinds:
    """Alarms and deploys can be fetched separately, so alarms are not held behind
    the CloudFormation walk."""

    @pytest.mark.parametrize("kind", ["alarm", "deploy"])
    def test_one_kind_is_answered(self, routes, kind):
        response = _resolve(routes, "GET", "/platform/observability/markers", {"kind": kind})
        assert response["statusCode"] == 200
        assert json.loads(response["body"])["data"]["kind"] == kind

    def test_no_kind_still_returns_both(self, routes):
        body = json.loads(_resolve(routes, "GET", "/platform/observability/markers")["body"])
        assert body["data"]["kind"] == "all"

    def test_an_unknown_kind_is_a_400(self, routes):
        response = _resolve(routes, "GET", "/platform/observability/markers", {"kind": "x"})
        assert response["statusCode"] == 400
