"""Connector endpoints on the ingress: a verified store delivery → one hint on its queue."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from shared_utilities.webhooks.verifiers import AuthPolicy, SecretMaterial, VerifierSpec
from tests.webhooks import connector_fixtures as fx
from tests.webhooks.fakes import (
    FakeBodies,
    FakeEndpoints,
    FakeLedger,
    FakePublisher,
    FakeQueue,
    FakeRateLimiter,
    FakeSecrets,
    FakeSettings,
)
from webhooks.domain.connector_notification import (
    CONNECTOR_HINT_MAPPING,
    SUBSCRIBED_EVENT_TYPES,
    NotificationInvalid,
    build_hint,
)
from webhooks.domain.ids import new_endpoint_id
from webhooks.domain.ingress import IngressService
from webhooks.domain.models import (
    Endpoint,
    EndpointKind,
    EndpointSecret,
    EndpointStatus,
    EndpointTarget,
    PlatformWebhookLimits,
    TenantWebhookSettings,
)

TENANT = "tenant-a"
CONNECTOR = "c0ffee12-3456-4789-abcd-ef0123456789"
QUEUE = "https://sqs.us-east-1.amazonaws.com/123456789012/ml2-dev-connector-c0ffee12-hooks.fifo"
ARN = (
    "arn:aws:secretsmanager:us-east-1:123456789012:secret:"
    f"ml2-dev/{TENANT}/connector/{CONNECTOR}/webhook-key-AbC123"
)
KEY = "k" * 64
NOW = datetime(2026, 11, 9, 12, 0, 5, tzinfo=UTC)
HEADERS = {"Content-Type": "application/json", "x-api-key": KEY}


def connector_endpoint(**overrides) -> Endpoint:
    base = {
        "endpoint_id": new_endpoint_id(),
        "tenant_id": TENANT,
        "kind": EndpointKind.CONNECTOR,
        "status": EndpointStatus.ACTIVE,
        "target": EndpointTarget(connector_id=CONNECTOR, queue_url=QUEUE),
        "auth": AuthPolicy(
            verifiers=[
                VerifierSpec(
                    type="bearer",
                    config={"secretRef": "tams-key", "header": "x-api-key", "scheme": ""},
                )
            ]
        ),
        "secrets": [EndpointSecret(ref="tams-key", secret_arn=ARN, grace_in_secret=True)],
        "mapping": CONNECTOR_HINT_MAPPING,
        "rate_per_second": 200,
        "max_body_bytes": 65_536,
    }
    base.update(overrides)
    return Endpoint(**base)


class Harness:
    def __init__(self, *endpoints: Endpoint, settings=None, platform=None, queue=None):
        self.endpoint = endpoints[0] if endpoints else connector_endpoint()
        self.endpoints = FakeEndpoints({e.endpoint_id: e for e in (self.endpoint, *endpoints)})
        self.settings = FakeSettings(settings or {})
        self.secrets = FakeSecrets({ARN: SecretMaterial(KEY)})
        self.ledger = FakeLedger()
        self.bodies = FakeBodies()
        self.publisher = FakePublisher()
        self.rate = FakeRateLimiter()
        self.queue = FakeQueue() if queue is None else queue
        self.now = [NOW]
        self.service = IngressService(
            endpoints=self.endpoints,
            settings=self.settings,
            secrets=self.secrets,
            ledger=self.ledger,
            bodies=self.bodies,
            publisher=self.publisher,
            rate_limiter=self.rate,
            platform=platform or PlatformWebhookLimits(),
            clock=lambda: self.now[0],
            queue_sender=self.queue,
        )

    def call(self, body=None, headers=None, endpoint=None, ip="198.51.100.1"):
        return self.service.handle(
            endpoint_id=(endpoint or self.endpoint).endpoint_id,
            headers=HEADERS if headers is None else headers,
            body=fx.delivery("flows/segments_added") if body is None else body,
            source_ip=ip,
        )

    def message(self, index: int = -1) -> dict:
        return json.loads(self.queue.sent[index]["body"])


# --------------------------------------------------------------------------- accept


@pytest.mark.parametrize("event_type", sorted(SUBSCRIBED_EVENT_TYPES))
def test_every_subscribed_store_event_is_accepted(event_type):
    h = Harness()
    resp = h.call(fx.delivery(event_type))
    assert resp.status == 202, resp.code
    assert resp.body == {"deliveryId": resp.body["deliveryId"], "status": "accepted"}
    (sent,) = h.queue.sent
    assert sent["queue_url"] == QUEUE
    assert sent["group_id"] == CONNECTOR
    assert sent["tenant_id"] == h.endpoint.tenant_id
    assert len(sent["deduplication_id"]) == 64
    message = h.message()
    assert message["kind"] == "tams.notification"
    assert message["hint"]["eventType"] == event_type
    assert message["hint"]["eventTimestamp"] == fx.EVENT_TIMESTAMP
    assert message["hint"]["flowId"] or message["hint"]["sourceId"]


def test_the_hint_carries_the_mapped_subject_only():
    h = Harness()
    assert h.call(fx.delivery("flows/updated")).status == 202
    hint = h.message()["hint"]
    assert hint == {
        "eventType": "flows/updated",
        "eventTimestamp": fx.EVENT_TIMESTAMP,
        "flowId": fx.FLOW_ID,
        "sourceId": fx.SOURCE_ID,
        "timerange": None,
    }
    # Nothing of the Flow document (its tags, its essence) rides the message.
    assert "tag-000" not in h.queue.sent[0]["body"]


def test_segments_added_maps_its_one_segments_timerange():
    h = Harness()
    assert h.call().status == 202
    assert h.message()["hint"]["timerange"] == fx.TIMERANGE
    assert h.message()["hint"]["flowId"] == fx.FLOW_ID


def test_a_flow_with_100_tags_is_well_under_the_cap():
    body = fx.delivery("flows/updated")
    assert len(body) < 65_536 // 4
    assert Harness().call(body).status == 202


def test_tenant_and_connector_come_from_the_record_never_the_body():
    h = Harness()
    body = fx.delivery(
        "flows/segments_added",
        tenantId="tenant-b",
        connectorId="other-connector",
        tenant_id="tenant-b",
        queue_url="https://sqs.us-east-1.amazonaws.com/123456789012/evil.fifo",
    )
    assert h.call(body).status == 202
    (sent,) = h.queue.sent
    assert sent["queue_url"] == QUEUE
    assert sent["group_id"] == CONNECTOR
    message = h.message()
    assert message["tenantId"] == TENANT
    assert message["connectorId"] == CONNECTOR
    assert message["endpointId"] == h.endpoint.endpoint_id


def test_no_ledger_claim_no_body_copy_no_publish():
    h = Harness()
    assert h.call().status == 202
    assert h.ledger.entries == {}
    assert h.bodies.puts == []
    assert h.publisher.published == []


# --------------------------------------------------------------------- refusals


def test_unknown_and_revoked_are_404():
    h = Harness()
    assert h.call(endpoint=connector_endpoint()).status == 404
    revoked = connector_endpoint(status=EndpointStatus.REVOKED)
    h2 = Harness(revoked)
    assert h2.call().status == 404
    assert h2.queue.sent == []


def test_platform_disabled_is_503():
    h = Harness(platform=PlatformWebhookLimits(enabled=False))
    resp = h.call()
    assert (resp.status, resp.code) == (503, "webhooks_disabled")
    assert h.queue.sent == []


def test_paused_is_503_with_retry_after():
    h = Harness(connector_endpoint(status=EndpointStatus.PAUSED))
    resp = h.call()
    assert resp.status == 503
    assert resp.headers["Retry-After"] == "60"
    assert resp.connector_id == CONNECTOR


def test_body_over_64_kib_is_413_before_any_secret_read():
    h = Harness()
    resp = h.call(b"{" + b" " * 65_536 + b"}")
    assert (resp.status, resp.code) == (413, "body_too_large")
    assert h.secrets.reads == []
    assert h.rate.limit_hits == {}


def test_the_record_cap_applies_even_when_the_platform_allows_more():
    h = Harness(connector_endpoint(max_body_bytes=2048))
    assert h.call(fx.delivery("flows/updated")).status == 413


def test_rate_limited_before_any_secret_read():
    h = Harness()
    h.rate.deny = {"E#"}
    resp = h.call()
    assert (resp.status, resp.headers["Retry-After"]) == (429, "1")
    assert h.secrets.reads == []
    h.rate.deny = {"TC#"}
    assert h.call().status == 429


def test_connector_buckets_are_tc_and_e_never_the_tenants_general_bucket():
    settings = {TENANT: TenantWebhookSettings(rate_per_endpoint_rps=1, rate_per_tenant_rps=2)}
    h = Harness(settings=settings)
    assert h.call().status == 202
    assert h.rate.limits == {f"TC#{TENANT}": 400, f"E#{h.endpoint.endpoint_id}": 200}
    assert not any(key.startswith("T#") for key in h.rate.limit_hits)


def test_missing_wrong_and_unavailable_keys_are_401_and_enqueue_nothing():
    h = Harness()
    assert h.call(headers={"Content-Type": "application/json"}).code == "credential_missing"
    wrong = {"Content-Type": "application/json", "x-api-key": "x" * 64}
    resp = h.call(headers=wrong)
    assert (resp.status, resp.code) == (401, "credential_mismatch")
    h.secrets.values.clear()  # FakeSecrets raises KeyError: the secret is gone
    assert h.call().code == "secret_unavailable"
    assert h.queue.sent == []
    assert ("credential_mismatch", 401) in h.ledger.rejections


def test_a_secrets_manager_error_answers_500_and_enqueues_nothing():
    class Denied:
        reads: list = []

        def material(self, secret, now):
            raise RuntimeError("AccessDeniedException")

    h = Harness()
    h.service._secrets = Denied()
    response = h.call()
    assert response.status == 500
    assert response.code == "secret_unreadable"
    assert response.body == {"error": "internal_error"}
    assert response.connector_id == CONNECTOR
    assert response.error_detail == "RuntimeError"
    assert h.queue.sent == []


def test_a_policy_without_the_header_key_never_enqueues():
    """Fail closed: even a policy that evaluates ok must have verified the key itself."""
    endpoint = connector_endpoint(
        auth=AuthPolicy(verifiers=[VerifierSpec(type="url_secret", config={"acknowledged": True})])
    )
    h = Harness(endpoint)
    resp = h.call(headers={"Content-Type": "application/json"})
    assert (resp.status, resp.code) == (401, "key_not_verified")
    assert h.queue.sent == []


def test_the_optional_ip_allowlist_refuses_another_source_even_with_the_key():
    endpoint = connector_endpoint(
        auth=AuthPolicy(
            verifiers=[
                VerifierSpec(
                    type="bearer",
                    config={"secretRef": "tams-key", "header": "x-api-key", "scheme": ""},
                ),
                VerifierSpec(type="ip_allowlist", config={"cidrs": ["203.0.113.0/24"]}),
            ]
        )
    )
    h = Harness(endpoint)
    assert h.call(ip="198.51.100.1").status == 401
    assert h.call(ip="203.0.113.7").status == 202


def test_a_queue_that_is_not_this_connectors_is_refused():
    other = QUEUE.replace("c0ffee12", "deadbeef")
    h = Harness(connector_endpoint(target=EndpointTarget(connector_id=CONNECTOR, queue_url=other)))
    resp = h.call()
    assert (resp.status, resp.code) == (500, "connector_target_invalid")
    assert h.queue.sent == []


def test_no_queue_sender_fails_closed():
    h = Harness()
    h.service._queue = None
    assert h.call().status == 500


def test_send_message_failure_is_500_and_the_store_retries():
    class Refused(Exception):
        code = "AWS.SimpleQueueService.NonExistentQueue"

    h = Harness(queue=FakeQueue(fail=Refused()))
    resp = h.call()
    assert (resp.status, resp.code) == (500, "enqueue_failed")
    assert resp.error_detail == "Refused:AWS.SimpleQueueService.NonExistentQueue"
    assert resp.body == {"error": "internal_error"}


# ------------------------------------------------------------- tenant settings


def test_tenant_disabled_still_accepts_a_connector_but_not_a_trigger():
    from tests.webhooks.test_ingress import Harness as TriggerHarness

    disabled = {TENANT: TenantWebhookSettings(enabled=False)}
    assert Harness(settings=disabled).call().status == 202
    assert TriggerHarness(settings=disabled).call().status == 503


def test_tenant_require_signature_does_not_lock_tams_out():
    h = Harness(settings={TENANT: TenantWebhookSettings(require_signature=True)})
    assert h.call().status == 202


# ------------------------------------------------------------------------ dedupe ids


def test_segments_deleted_collapses_per_flow_per_10_seconds():
    h = Harness()
    body_a = fx.delivery("flows/segments_deleted")
    body_b = fx.delivery(
        "flows/segments_deleted", event={"flow_id": fx.FLOW_ID, "timerange": "[1:0_2:0)"}
    )
    h.now[0] = datetime(2026, 11, 9, 12, 0, 0, tzinfo=UTC)
    h.call(body_a)
    h.now[0] += timedelta(seconds=9)
    h.call(body_b)
    h.now[0] += timedelta(seconds=1)  # 12:00:10, the next window
    h.call(body_a)
    ids = [s["deduplication_id"] for s in h.queue.sent]
    assert ids[0] == ids[1] != ids[2]


def test_other_events_dedupe_on_the_body():
    h = Harness()
    h.call(fx.delivery("flows/segments_added"))
    h.now[0] += timedelta(seconds=30)
    h.call(fx.delivery("flows/segments_added"))
    h.call(fx.delivery("flows/updated"))
    ids = [s["deduplication_id"] for s in h.queue.sent]
    assert ids[0] == ids[1] != ids[2]


# ----------------------------------------------------------------- validator


@pytest.mark.parametrize(
    ("body", "content_type", "code"),
    [
        (b"not json", "application/json", "body_not_json"),
        (b"[1, 2]", "application/json", "body_not_json"),
        (fx.delivery("flows/deleted"), "text/plain", "body_not_json"),
        (
            json.dumps({"event_type": "flows/renamed", "event": {"flow_id": fx.FLOW_ID}}).encode(),
            "application/json",
            "event_type_not_subscribed",
        ),
        (
            json.dumps({"event": {"flow_id": fx.FLOW_ID}}).encode(),
            "application/json",
            "event_type_not_subscribed",
        ),
        (
            fx.delivery("flows/deleted", event_timestamp="yesterday"),
            "application/json",
            "timestamp_invalid",
        ),
        (
            fx.delivery("flows/deleted", event_timestamp="2026-11-09T12:00:00Z" + "0" * 30),
            "application/json",
            "timestamp_invalid",
        ),
        (
            fx.delivery("flows/deleted", event_timestamp="2026-13-09T12:00:00Z"),
            "application/json",
            "timestamp_invalid",
        ),
        (
            fx.delivery("flows/deleted", event={"flow_id": "not-a-uuid"}),
            "application/json",
            "id_invalid",
        ),
        (
            fx.delivery("sources/deleted", event={"source_id": 42}),
            "application/json",
            "id_invalid",
        ),
        (fx.delivery("flows/deleted", event={}), "application/json", "subject_missing"),
        (
            fx.delivery(
                "flows/segments_deleted", event={"flow_id": fx.FLOW_ID, "timerange": "yesterday"}
            ),
            "application/json",
            "timerange_invalid",
        ),
        (
            fx.delivery(
                "flows/segments_deleted",
                event={"flow_id": fx.FLOW_ID, "timerange": "[" + "1" * 70 + ":0_)"},
            ),
            "application/json",
            "timerange_invalid",
        ),
    ],
)
def test_validator_rules(body, content_type, code):
    with pytest.raises(NotificationInvalid) as exc:
        build_hint(body, content_type)
    assert exc.value.code == code
    h = Harness()
    resp = h.call(body, headers={"Content-Type": content_type, "x-api-key": KEY})
    assert (resp.status, resp.code) == (422, code)
    assert h.queue.sent == []


def test_validator_accepts_an_absent_timestamp_and_fractional_seconds():
    assert (
        build_hint(
            json.dumps({"event_type": "flows/deleted", "event": {"flow_id": fx.FLOW_ID}}).encode(),
            "application/json",
        ).event_timestamp
        is None
    )
    assert (
        build_hint(
            fx.delivery("flows/deleted", event_timestamp="2026-11-09T12:00:00.123+01:00"),
            "application/json; charset=utf-8",
        ).flow_id
        == fx.FLOW_ID
    )
