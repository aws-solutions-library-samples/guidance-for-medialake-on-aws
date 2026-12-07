"""IngressService — the full request → WebhookReceived path over in-memory ports."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime

import pytest

from shared_utilities.trigger_envelope import parse_envelope
from shared_utilities.webhooks.verifiers import AuthPolicy, SecretMaterial, VerifierSpec
from tests.webhooks.fakes import (
    FakeBodies,
    FakeEndpoints,
    FakeLedger,
    FakePublisher,
    FakeRateLimiter,
    FakeSecrets,
    FakeSettings,
)
from webhooks.domain.ids import new_endpoint_id
from webhooks.domain.ingress import CLAIM_TAKEOVER_SECONDS, IngressService
from webhooks.domain.models import (
    Endpoint,
    EndpointKind,
    EndpointMapping,
    EndpointSecret,
    EndpointStatus,
    EndpointTarget,
    PlatformWebhookLimits,
    TenantWebhookSettings,
)

TENANT = "tenant-a"
SECRET = "jira-secret"
ARN = "arn:aws:secretsmanager:us-east-1:1:secret:ml2-dev/tenant-a/integration/int-1-abc"
NOW = datetime(2026, 10, 2, 12, 0, tzinfo=UTC)
BODY = (
    b'{"webhookEvent":"jira:issue_created","issue":{"key":"MED-42","fields":{"labels":["video"]}}}'
)


def _sig(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _endpoint(**overrides) -> Endpoint:
    base = {
        "endpoint_id": new_endpoint_id(),
        "tenant_id": TENANT,
        "kind": EndpointKind.TRIGGER,
        "status": EndpointStatus.ACTIVE,
        "target": EndpointTarget(pipeline_id="pipe-abc", trigger_instance_id="n_hook"),
        "auth": AuthPolicy(verifiers=[VerifierSpec(type="jira", config={"secretRef": "int-1"})]),
        "secrets": [EndpointSecret(ref="int-1", secret_arn=ARN)],
        "mapping": EndpointMapping(params={"issueKey": "issue.key"}),
    }
    base.update(overrides)
    return Endpoint(**base)


class Harness:
    def __init__(self, endpoint: Endpoint | None = None, **kw):
        self.endpoint = endpoint or _endpoint()
        self.endpoints = FakeEndpoints({self.endpoint.endpoint_id: self.endpoint})
        self.settings = FakeSettings(kw.pop("settings", {}))
        self.secrets = FakeSecrets({ARN: SecretMaterial(SECRET)})
        self.ledger = FakeLedger()
        self.bodies = FakeBodies()
        self.publisher = FakePublisher()
        self.rate = FakeRateLimiter()
        self.now = [kw.pop("now", NOW)]
        self.service = IngressService(
            endpoints=self.endpoints,
            settings=self.settings,
            secrets=self.secrets,
            ledger=self.ledger,
            bodies=self.bodies,
            publisher=self.publisher,
            rate_limiter=self.rate,
            platform=kw.pop("platform", PlatformWebhookLimits()),
            clock=lambda: self.now[0],
        )

    def call(self, body=BODY, headers=None, endpoint_id=None, ip="198.51.100.1"):
        headers = (
            {"Content-Type": "application/json", "X-Hub-Signature": _sig(body)}
            if headers is None
            else headers
        )
        return self.service.handle(
            endpoint_id=endpoint_id or self.endpoint.endpoint_id,
            headers=headers,
            body=body,
            source_ip=ip,
        )


class TestAccept:
    def test_verified_request_publishes_one_event_and_returns_ids(self):
        h = Harness()
        resp = h.call()
        assert resp.status == 202, resp.code
        assert resp.body["deliveryId"].startswith("dlv_")
        assert resp.body["executionId"].startswith("pipe-abc-")

        (detail,) = h.publisher.published
        assert detail["tenant_id"] == TENANT
        assert detail["kind"] == "trigger"
        assert detail["pipeline_id"] == "pipe-abc"
        assert detail["trigger_instance_id"] == "n_hook"
        assert detail["execution_name"] == resp.body["executionId"]
        assert detail["fields"] == {"issueKey": "MED-42"}
        # The raw body is in S3, not on the event.
        assert "MED-42" not in json.dumps(detail["body"])
        assert h.bodies.puts[0]["body"] == BODY

        envelope = parse_envelope(detail["envelope"])
        assert envelope["origin"]["kind"] == "webhook"
        assert envelope["origin"]["deliveryId"] == resp.body["deliveryId"]
        assert envelope["subjects"] == []

    def test_tenant_comes_from_the_record_not_the_request(self):
        h = Harness()
        body = b'{"tenant_id":"tenant-b","issue":{"key":"X-1"}}'
        resp = h.call(
            body=body,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature": _sig(body),
                "X-Tenant-Id": "tenant-b",
            },
        )
        assert resp.status == 202
        assert h.publisher.published[0]["tenant_id"] == TENANT

    def test_subject_and_location_mapping(self):
        h = Harness(
            _endpoint(
                mapping=EndpointMapping(
                    params={"issueKey": "issue.key"},
                    subject="assets[].id",
                    location="media.url",
                )
            )
        )
        body = b'{"issue":{"key":"K"},"assets":[{"id":"a-1"},{"id":"a-2"}],"media":{"url":"https://x/y.mp4"}}'
        resp = h.call(body=body)
        assert resp.status == 202, resp.code
        env = h.publisher.published[0]["envelope"]
        assert [s["assetId"] for s in env["subjects"]] == ["a-1", "a-2"]
        assert env["params"]["source_location"] == "https://x/y.mp4"
        # A location never becomes the subject.
        parse_envelope(env)


class TestDedupe:
    def test_retry_returns_original_ids_and_publishes_once(self):
        h = Harness()
        first = h.call()
        second = h.call()
        assert second.status == 202
        assert second.code == "duplicate"
        assert second.body == first.body
        assert len(h.publisher.published) == 1

    def test_idempotency_key_distinguishes_identical_bodies(self):
        h = Harness()
        headers = {"Content-Type": "application/json", "X-Hub-Signature": _sig(BODY)}
        a = h.call(headers={**headers, "Idempotency-Key": "a"})
        b = h.call(headers={**headers, "Idempotency-Key": "b"})
        assert a.body["executionId"] != b.body["executionId"]
        assert len(h.publisher.published) == 2

    def test_publish_failure_is_500_and_retry_reuses_ids(self):
        h = Harness()
        h.publisher.fail = True
        failed = h.call()
        assert failed.status == 500
        h.publisher.fail = False
        retried = h.call()
        assert retried.status == 202
        (detail,) = h.publisher.published
        stored = next(iter(h.ledger.entries.values()))
        assert detail["delivery_id"] == stored.delivery_id == retried.body["deliveryId"]

    def test_in_flight_claim_is_not_republished(self):
        h = Harness()
        h.publisher.fail = True  # leave the claim pending by failing… then reset status
        h.call()
        entry = next(iter(h.ledger.entries.values()))
        entry.status = "pending"
        h.publisher.fail = False
        resp = h.call()
        assert resp.code == "duplicate"
        assert h.publisher.published == []

    def test_abandoned_claim_is_taken_over(self):
        h = Harness()
        h.publisher.fail = True
        h.call()
        next(iter(h.ledger.entries.values())).status = "pending"
        h.publisher.fail = False
        h.now[0] = NOW.replace(second=CLAIM_TAKEOVER_SECONDS + 1)
        resp = h.call(headers={"Content-Type": "application/json", "X-Hub-Signature": _sig(BODY)})
        assert resp.status == 202
        assert len(h.publisher.published) == 1


class TestRefusals:
    def test_malformed_and_unknown_ids_are_404_without_lookup(self):
        h = Harness()
        assert h.call(endpoint_id="../../etc").status == 404
        assert h.call(endpoint_id=new_endpoint_id()).status == 404
        assert h.ledger.rejections == []  # nothing written for a 404

    def test_revoked_and_expired_are_404(self):
        assert Harness(_endpoint(status=EndpointStatus.REVOKED)).call().status == 404
        expired = _endpoint(expires_at=int(NOW.timestamp()) - 1)
        assert Harness(expired).call().code == "endpoint_expired"

    def test_bad_signature_is_401_and_publishes_nothing(self):
        h = Harness()
        resp = h.call(headers={"Content-Type": "application/json", "X-Hub-Signature": "sha256=00"})
        assert resp.status == 401
        assert resp.body == {"error": "unauthorized"}
        assert h.publisher.published == []
        assert h.ledger.rejections == [("signature_mismatch", 401)]

    def test_paused_is_503_with_retry_after(self):
        resp = Harness(_endpoint(status=EndpointStatus.PAUSED)).call()
        assert resp.status == 503
        assert resp.headers["Retry-After"] == "60"

    def test_disabled_is_503_without_retry_after(self):
        resp = Harness(_endpoint(status=EndpointStatus.DISABLED)).call()
        assert resp.status == 503
        assert "Retry-After" not in resp.headers

    def test_tenant_disabled(self):
        h = Harness(settings={TENANT: TenantWebhookSettings(enabled=False)})
        assert h.call().code == "webhooks_disabled"

    def test_oversize_body(self):
        h = Harness(platform=PlatformWebhookLimits(max_body_bytes=1024))
        body = b"{" + b" " * 2000 + b"}"
        assert h.call(body=body).status == 413

    def test_rate_limited_before_secrets_are_read(self):
        h = Harness()
        h.rate.deny = {"E#"}
        resp = h.call()
        assert resp.status == 429
        assert h.secrets.reads == []

    def test_mapping_failure_is_422(self):
        h = Harness()
        body = b"not json"
        assert (
            h.call(
                body=body,
                headers={"Content-Type": "application/json", "X-Hub-Signature": _sig(body)},
            ).status
            == 422
        )

    def test_tightened_tenant_settings_apply_to_existing_endpoints(self):
        endpoint = _endpoint(
            auth=AuthPolicy(
                verifiers=[VerifierSpec(type="url_secret", config={"acknowledged": True})]
            ),
            secrets=[],
        )
        allowed = Harness(
            endpoint,
            platform=PlatformWebhookLimits(allow_url_secret_auth=True),
            settings={TENANT: TenantWebhookSettings(allow_url_secret_auth=True)},
        )
        assert allowed.call(headers={"Content-Type": "application/json"}).status == 202

        revoked = Harness(
            endpoint,
            platform=PlatformWebhookLimits(allow_url_secret_auth=True),
            settings={TENANT: TenantWebhookSettings(allow_url_secret_auth=False)},
        )
        resp = revoked.call(headers={"Content-Type": "application/json"})
        assert resp.status == 401
        assert resp.code == "url_secret_not_allowed"


@pytest.mark.parametrize("kind", [EndpointKind.PROVIDER])
def test_non_trigger_kinds_carry_no_envelope_or_execution(kind):
    # A connector endpoint never publishes: it enqueues a hint once the store's header
    # key is verified (test_connector_ingress.py).
    h = Harness(_endpoint(kind=kind, target=EndpointTarget(integration_id="int-9")))
    resp = h.call()
    assert resp.status == 202
    assert "executionId" not in resp.body
    detail = h.publisher.published[0]
    assert "envelope" not in detail
    assert detail["integration_id"] == "int-9"
