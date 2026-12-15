"""The signed Search client and the rule job queue: requests, answers, failures."""

from __future__ import annotations

import json
import urllib.error

import pytest
from domain.rules_service import SearchCallError
from infra.rule_job_queue import SqsJobQueue, queue_url_from_arn
from infra.search_client import SignedSearchClient

from shared_utilities import service_urls

REF = "collection:c1:rule:r1"


@pytest.fixture(autouse=True)
def base_url(monkeypatch):
    monkeypatch.setenv(
        "PLATFORM_API_BASE_URL", "https://abc123.execute-api.us-east-1.amazonaws.com/v1"
    )
    service_urls.reset_cache()
    yield
    service_urls.reset_cache()


class Wire:
    def __init__(self, status=202, body=None, error=None):
        self.status, self.body, self.error = status, body, error
        self.requests: list[tuple[str, str, str, dict | None]] = []

    def __call__(self, method, url, tenant_id, payload):
        self.requests.append((method, url, tenant_id, json.loads(payload) if payload else None))
        if self.error:
            raise self.error
        return self.status, json.dumps(self.body if self.body is not None else {}).encode()


def client(wire):
    return SignedSearchClient("tenant-1", send=wire)


class TestRequests:
    def test_register_puts_the_version_and_the_document(self):
        wire = Wire(
            body={"data": {"savedMatchId": "sm_1", "backfillId": "bf1", "savedMatchVersion": 3}}
        )
        registration = client(wire).register(REF, 3, {"target": "asset"})
        method, url, tenant, payload = wire.requests[0]
        assert (method, tenant) == ("PUT", "tenant-1")
        assert url.endswith(f"/v1/search/saved-matches/{REF}")
        assert payload == {"savedMatchVersion": 3, "rule": {"target": "asset"}}
        assert (registration.saved_match_id, registration.backfill_id) == ("sm_1", "bf1")
        assert registration.saved_match_version == 3

    def test_backfill_deregister_and_preview(self):
        wire = Wire(
            body={"data": {"savedMatchId": "sm_1", "backfillId": "bf2", "savedMatchVersion": 1}}
        )
        assert client(wire).backfill(REF).backfill_id == "bf2"
        client(wire).deregister(REF)
        wire.body = {"data": {"target": "asset", "count": 9}}
        wire.status = 200
        assert client(wire).preview({"target": "asset"}) == {"target": "asset", "count": 9}
        assert [(m, u.rsplit("/v1", 1)[1]) for m, u, _, _ in wire.requests] == [
            ("POST", f"/search/saved-matches/{REF}/backfill"),
            ("DELETE", f"/search/saved-matches/{REF}"),
            ("POST", "/search/saved-matches/preview"),
        ]
        assert wire.requests[2][3] == {"rule": {"target": "asset"}}

    def test_a_request_is_signed_as_the_collections_service(self, monkeypatch):
        import infra.search_client as module

        captured = {}

        def fake_sign(request, *, credentials, region):
            captured["headers"] = dict(request.headers)
            captured["method"] = request.method
            request.headers["Authorization"] = "signed"

        class Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'{"data": {"count": 1, "target": "asset"}}'

        class Creds:
            def get_frozen_credentials(self):
                return object()

        monkeypatch.setattr("shared_utilities.service_signing.sign_platform_request", fake_sign)
        monkeypatch.setattr("botocore.session.Session.get_credentials", lambda self: Creds())
        monkeypatch.setattr(module.urllib.request, "urlopen", lambda req, timeout: Response())
        out = SignedSearchClient("tenant-9").preview({"target": "asset"})
        assert out["count"] == 1
        assert captured["headers"]["X-Source-Service"] == "CollectionsService"
        assert captured["headers"]["X-Tenant-ID"] == "tenant-9"


class TestFailures:
    def test_an_error_answer_keeps_searchs_code_message_and_details(self):
        body = {
            "error": {
                "code": "INVALID_RULE",
                "message": "The rule document is not valid.",
                "details": [{"field": "match", "message": "x"}],
            }
        }
        with pytest.raises(SearchCallError) as raised:
            client(Wire(status=400, body=body)).register(REF, 1, {})
        error = raised.value
        assert (error.status, error.code) == (400, "INVALID_RULE")
        assert error.details == [{"field": "match", "message": "x"}] and not error.unavailable

    def test_a_non_json_error_still_raises(self):
        wire = Wire(status=502)
        wire.body = None
        with pytest.raises(SearchCallError) as raised:
            client(wire).register(REF, 1, {})
        assert raised.value.code == "HTTP_502" and raised.value.unavailable

    @pytest.mark.parametrize("error", [urllib.error.URLError("dns"), TimeoutError(), OSError("x")])
    def test_no_answer_is_status_zero(self, error):
        with pytest.raises(SearchCallError) as raised:
            client(Wire(error=error)).deregister(REF)
        assert raised.value.status == 0 and raised.value.unavailable


class TestJobQueue:
    def test_sends_an_event_shaped_message_with_the_delay(self):
        sent = []

        class Sqs:
            def send_message(self, **kw):
                sent.append(kw)

        SqsJobQueue("https://q", client=Sqs()).send("t1", "c1", "r1", "delete", delay=15)
        (message,) = sent
        body = json.loads(message["MessageBody"])
        assert message["QueueUrl"] == "https://q" and message["DelaySeconds"] == 15
        assert body["detail-type"] == "CollectionRuleJob"
        assert body["detail"] == {
            "tenant_id": "t1",
            "collection_id": "c1",
            "rule_id": "r1",
            "job": "delete",
        }

    def test_no_queue_configured_is_an_error_not_a_silent_drop(self, monkeypatch):
        monkeypatch.delenv("COLLECTIONS_SAVED_MATCH_QUEUE_URL", raising=False)
        with pytest.raises(RuntimeError):
            SqsJobQueue(client=object()).send("t", "c", "r", "sweep")

    def test_queue_url_from_arn(self):
        assert (
            queue_url_from_arn("arn:aws:sqs:eu-west-1:111122223333:name")
            == "https://sqs.eu-west-1.amazonaws.com/111122223333/name"
        )
