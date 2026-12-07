"""``POST /search/telemetry``.

Two properties of this route are unusual and both are deliberate, so both are pinned:

1. **It always answers 202**, even for a body it drops. A client cannot fix a telemetry
   rejection, and a 4xx would train it to retry a write that is on no critical path.
2. **It does not resolve a profile.** Every other route in this module does. The caller already
   searched and the plan it is reporting is in the body, so resolving again would add a DynamoDB
   read to a bookkeeping call and could 503 the write on a tenant whose profile was unpublished
   between the search and the report — losing exactly the events from a misconfigured
   environment, which are the ones worth having.

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

_ROUTE = "routes.content_search"


def _event(body):
    path = "/search/telemetry"
    return {
        "httpMethod": "POST",
        "path": path,
        "resource": path,
        "pathParameters": None,
        "queryStringParameters": {},
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "r",
            "identity": {"sourceIp": "127.0.0.1"},
            "httpMethod": "POST",
            "path": path,
            "resourcePath": path,
        },
        "stageVariables": None,
    }


@pytest.fixture
def wired():
    with (
        patch(f"{_ROUTE}.profile_store") as store,
        patch(f"{_ROUTE}.search_gateway") as gateway,
        patch(f"{_ROUTE}.get_current_context") as ctx_fn,
    ):
        gateway.record_telemetry.return_value = True
        ctx = MagicMock()
        ctx.tenant_id = "t-1"
        ctx.user_id = "u-1"
        ctx.has_permission.return_value = True
        ctx_fn.return_value = ctx
        yield store, gateway


def _post(body):
    from handler import app

    return app.resolve(_event(body), None)


def _data(resp):
    return json.loads(resp["body"])["data"]


IMPRESSION = {
    "kind": "impression",
    "impressionId": "imp-1",
    "query": "sunset",
    "rows": [{"docId": "a1", "position": 0}],
}


class TestRecording:
    def test_an_impression_is_written(self, wired):
        _store, gateway = wired
        resp = _post(IMPRESSION)
        assert resp["statusCode"] == 202
        assert _data(resp)["recorded"] is True
        document = gateway.record_telemetry.call_args.args[0]
        assert document["kind"] == "impression"
        assert document["rows"] == [{"doc_id": "a1", "position": 0}]

    def test_a_click_is_written_and_joins_the_impression(self, wired):
        _store, gateway = wired
        resp = _post({"kind": "click", "impressionId": "imp-1", "docId": "a1", "position": 0})
        assert resp["statusCode"] == 202
        document = gateway.record_telemetry.call_args.args[0]
        assert document["impression_id"] == "imp-1"
        assert document["position"] == 0

    def test_the_tenant_comes_from_the_context(self, wired):
        _store, gateway = wired
        _post({**IMPRESSION, "tenantId": "t-attacker"})
        assert gateway.record_telemetry.call_args.args[0]["tenant_id"] == "t-1"

    def test_reports_a_failed_write_honestly_rather_than_claiming_success(self, wired):
        _store, gateway = wired
        gateway.record_telemetry.return_value = False
        assert _data(_post(IMPRESSION))["recorded"] is False

    def test_the_reformulation_chain_survives_the_route(self, wired):
        """The route passes the body through verbatim, and this is what pins that.

        The chain fields were added after the route, so nothing in the route mentions them by
        name — which is correct, and also exactly why an allowlist added here later would drop
        them silently. The write is fire-and-forget, so nothing downstream would complain.
        """
        _store, gateway = wired
        _post(
            {
                **IMPRESSION,
                "searchSessionId": "sess-1",
                "querySequence": 0,
                "previousQuery": "sunse",
            }
        )
        document = gateway.record_telemetry.call_args.args[0]
        assert document["search_session_id"] == "sess-1"
        assert document["query_sequence"] == 0
        assert document["previous_query"] == "sunse"


class TestItNeverFailsTheCaller:
    @pytest.mark.parametrize(
        "body",
        [
            pytest.param({}, id="empty"),
            pytest.param({"kind": "impression"}, id="no-impression-id"),
            pytest.param({"kind": "hover", "impressionId": "i"}, id="unknown-kind"),
            pytest.param({"kind": "click", "impressionId": "i"}, id="click-without-position"),
        ],
    )
    def test_a_useless_body_is_202_and_records_nothing(self, wired, body):
        _store, gateway = wired
        resp = _post(body)
        assert resp["statusCode"] == 202
        assert _data(resp)["recorded"] is False
        assert gateway.record_telemetry.call_count == 0

    def test_an_absent_body_is_202(self, wired):
        assert _post(None)["statusCode"] == 202

    @pytest.mark.parametrize("body", [[{"a": 1}], "nope", 7])
    def test_a_non_object_body_is_still_a_400(self, wired, body):
        """The one thing that IS the caller's fault: malformed JSON goes through the same
        `_body_mapping` guard as every other route rather than being silently swallowed."""
        assert _post(body)["statusCode"] == 400


class TestItDoesNotResolveAProfile:
    def test_no_profile_lookup_happens(self, wired):
        store, _gateway = wired
        _post(IMPRESSION)
        assert store.list_profiles.call_count == 0
        assert store.latest_binding_projection.call_count == 0

    def test_an_unpublished_profile_does_not_503_the_write(self, wired):
        """The events from a misconfigured environment are the ones most worth having."""
        store, gateway = wired
        store.list_profiles.return_value = []
        store.get_default_profile_id.return_value = None
        resp = _post(IMPRESSION)
        assert resp["statusCode"] == 202
        assert gateway.record_telemetry.call_count == 1
