"""The Google Cloud Storage profile: a signed Pub/Sub push → one hint on the connector's queue.

The push token is a real RS256 JWT signed by a key made in the test; the verifier reads
its key set from the test, not from Google. Every check has a delivery that passes it
and one that fails it, and a refused delivery queues nothing.
"""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from pydantic import ValidationError

from shared_utilities.webhooks.jwks import JwksCache
from shared_utilities.webhooks.verifiers import REGISTRY, JwtVerifier, evaluate_policy
from tests.webhooks.test_connector_management import CONNECTOR, QUEUE, ConnectorWorld
from tests.webhooks.test_management import TENANT, _trigger_request
from webhooks.domain.connector_notification import MAX_OBJECT_NAME_BYTES, NotificationInvalid
from webhooks.domain.gcs_notification import (
    SUBSCRIBED_EVENT_TYPES,
    build_hint,
    deduplication_id,
    group_key,
)
from webhooks.domain.management import (
    CreateEndpoint,
    ManagementError,
    UpdateConnectorEndpoint,
)
from webhooks.domain.models import EndpointKind

JSON = "application/json"
SENDER = "medialake-push-abcd1234@my-project.iam.gserviceaccount.com"
BUCKET = "customer-media-bucket"
ISSUER = "https://accounts.google.com"


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _int_b64u(value: int) -> str:
    return _b64u(value.to_bytes((value.bit_length() + 7) // 8, "big"))


def _rsa_key():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    numbers = key.public_key().public_numbers()
    jwk = {"kty": "RSA", "kid": "k1", "n": _int_b64u(numbers.n), "e": _int_b64u(numbers.e)}
    return key, jwk


GOOD_KEY, GOOD_JWK = _rsa_key()
OTHER_KEY, _ = _rsa_key()


def push_token(audience: str, *, now: int, key=GOOD_KEY, **claims) -> str:
    """A token as Pub/Sub signs it (Google's own push token carries these claims)."""
    body = {
        "iss": ISSUER,
        "aud": audience,
        "sub": "112233445566778899",
        "email": SENDER,
        "email_verified": True,
        "iat": now,
        "exp": now + 3600,
        **claims,
    }
    body = {k: v for k, v in body.items() if v is not None}
    header = _b64u(json.dumps({"alg": "RS256", "kid": "k1", "typ": "JWT"}).encode())
    payload = _b64u(json.dumps(body).encode())
    signing_input = f"{header}.{payload}".encode()
    signature = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{payload}.{_b64u(signature)}"


def push_body(
    *,
    event_type: str = "OBJECT_FINALIZE",
    name: str = "incoming/clip 01.mov",
    generation: str = "1700000000000001",
    message_id: str = "2070443601311540",
    attributes: dict | None = None,
    **extra_attributes,
) -> bytes:
    """A Pub/Sub push as Cloud Storage notifications produce it, with fields the hint drops."""
    merged = {
        "notificationConfig": "projects/_/buckets/customer-media-bucket/notificationConfigs/1",
        "eventType": event_type,
        "payloadFormat": "JSON_API_V1",
        "bucketId": BUCKET,
        "objectId": name,
        "objectGeneration": generation,
        "eventTime": "2026-12-19T00:01:02.123456Z",
        **extra_attributes,
    }
    if attributes is not None:
        merged = attributes
    document = {
        "message": {
            "attributes": merged,
            "data": base64.b64encode(b'{"name": "secret-from-data", "size": "1"}').decode(),
            "messageId": message_id,
            "publishTime": "2026-12-19T00:01:03.000Z",
        },
        "subscription": "projects/my-project/subscriptions/medialake-abcd1234",
    }
    return json.dumps(document).encode()


# ------------------------------------------------------------------------- build_hint


def test_the_hint_has_only_the_agreed_fields_and_none_of_the_rest():
    hint = build_hint(push_body(overwrittenByGeneration="1700000000000009"), JSON)
    assert hint.to_wire() == {
        "eventType": "OBJECT_FINALIZE",
        "bucket": BUCKET,
        "name": "incoming/clip 01.mov",
        "generation": "1700000000000001",
        "overwrittenByGeneration": "1700000000000009",
        "eventTime": "2026-12-19T00:01:02.123456Z",
        "messageId": "2070443601311540",
    }
    assert "secret-from-data" not in json.dumps(hint.to_wire())


def test_optional_fields_may_be_absent():
    attributes = {
        "eventType": "OBJECT_DELETE",
        "bucketId": BUCKET,
        "objectId": "a.mov",
        "objectGeneration": "5",
    }
    hint = build_hint(push_body(attributes=attributes), JSON)
    assert (hint.overwritten_by_generation, hint.event_time) == (None, None)


@pytest.mark.parametrize("event_type", sorted(SUBSCRIBED_EVENT_TYPES))
def test_every_subscribed_event_type_is_accepted(event_type):
    assert build_hint(push_body(event_type=event_type), JSON).event_type == event_type


def test_the_event_types_are_the_four_cloud_storage_sends():
    assert {
        "OBJECT_FINALIZE",
        "OBJECT_DELETE",
        "OBJECT_ARCHIVE",
        "OBJECT_METADATA_UPDATE",
    } == SUBSCRIBED_EVENT_TYPES


def _without(attribute: str) -> bytes:
    attributes = json.loads(push_body())["message"]["attributes"]
    del attributes[attribute]
    return push_body(attributes=attributes)


@pytest.mark.parametrize(
    ("body", "content_type", "code"),
    [
        (b"{", JSON, "body_not_json"),
        (b"[]", JSON, "body_not_json"),
        (b'{"message": 5}', JSON, "body_not_json"),
        (b'{"message": {"attributes": []}}', JSON, "body_not_json"),
        (push_body(), "text/plain", "body_not_json"),
        (push_body(event_type="OBJECT_EXPLODE"), JSON, "event_type_not_subscribed"),
        (push_body(event_type="object_finalize"), JSON, "event_type_not_subscribed"),
        (_without("eventType"), JSON, "event_type_not_subscribed"),
        (_without("bucketId"), JSON, "bucket_invalid"),
        (push_body(bucketId="UPPER_case"), JSON, "bucket_invalid"),
        (push_body(bucketId="../x"), JSON, "bucket_invalid"),
        (push_body(bucketId="a"), JSON, "bucket_invalid"),
        (push_body(bucketId=5), JSON, "bucket_invalid"),
        (_without("objectId"), JSON, "object_invalid"),
        (push_body(name=""), JSON, "object_invalid"),
        (push_body(name="a\nb"), JSON, "object_invalid"),
        (push_body(name="a\x00b"), JSON, "object_invalid"),
        (push_body(name="a\x7fb"), JSON, "object_invalid"),
        (push_body(name="a\x85b"), JSON, "object_invalid"),
        (push_body(name="a\ud800b"), JSON, "object_invalid"),
        (push_body(name="x" * (MAX_OBJECT_NAME_BYTES + 1)), JSON, "object_invalid"),
        (push_body(name="é" * 513), JSON, "object_invalid"),  # 1,026 bytes in 513 characters
        (push_body(name=7), JSON, "object_invalid"),
        (_without("objectGeneration"), JSON, "generation_invalid"),
        (push_body(generation="12a"), JSON, "generation_invalid"),
        (push_body(generation="1" * 21), JSON, "generation_invalid"),
        (push_body(generation=12), JSON, "generation_invalid"),
        (push_body(overwrittenByGeneration="x"), JSON, "generation_invalid"),
        (push_body(eventTime="yesterday"), JSON, "timestamp_invalid"),
        (push_body(message_id="../x"), JSON, "id_invalid"),
        (push_body(message_id=""), JSON, "id_invalid"),
        (b'{"message": {"attributes": {}}}', JSON, "event_type_not_subscribed"),
    ],
)
def test_a_body_that_is_not_a_hint_is_refused_with_a_stable_code(body, content_type, code):
    with pytest.raises(NotificationInvalid) as exc:
        build_hint(body, content_type)
    assert exc.value.code == code


def test_an_object_name_of_exactly_the_limit_is_accepted():
    assert build_hint(push_body(name="x" * MAX_OBJECT_NAME_BYTES), JSON).name
    assert build_hint(push_body(name="é" * 512), JSON).name  # 1,024 bytes


def test_a_name_with_spaces_unicode_and_slashes_is_kept_as_it_is():
    name = "a b/ü/日本語 #1 (final)?.mov"
    assert build_hint(push_body(name=name), JSON).name == name


def test_dedupe_is_the_message_id_and_survives_a_retry_with_other_bytes():
    hint = build_hint(push_body(), JSON)
    retry = build_hint(push_body(extra="other"), JSON)
    now = datetime(2026, 1, 1, tzinfo=UTC)
    first = deduplication_id(endpoint_id="whk_a", hint=hint, body=b"1", received=now)
    assert first == deduplication_id(endpoint_id="whk_a", hint=retry, body=b"2", received=now)
    assert len(first) == 64
    assert first != deduplication_id(endpoint_id="whk_b", hint=hint, body=b"1", received=now)
    other = build_hint(push_body(message_id="999"), JSON)
    assert first != deduplication_id(endpoint_id="whk_a", hint=other, body=b"1", received=now)


def test_the_group_is_one_of_64_from_the_object_name_and_stable():
    hint = build_hint(push_body(name="a.mov"), JSON)
    expected = str(hashlib.sha256(b"a.mov").digest()[0] % 64)
    assert group_key(hint) == expected == group_key(build_hint(push_body(name="a.mov"), JSON))
    groups = {group_key(build_hint(push_body(name=f"clips/{i}.mov"), JSON)) for i in range(400)}
    assert groups <= {str(n) for n in range(64)}
    assert len(groups) > 32  # spread, not one group


# ------------------------------------------------------------- policy and end to end


class GcsWorld(ConnectorWorld):
    """A connector world whose endpoint is a Google one, with a test key set."""

    def __init__(self) -> None:
        super().__init__()
        self.audience = ""

    def verify(self, policy, request, resolve):
        jwks = JwksCache(lambda _url: {"keys": [GOOD_JWK]}, clock=lambda: self.now[0])
        return evaluate_policy(
            policy, request, resolve, registry={**REGISTRY, "jwt": JwtVerifier(jwks)}
        )

    def connector_ingress(self):
        service = super().connector_ingress()
        service._verify = self.verify
        return service

    def create_gcs(self, *, context: bool = True, **overrides):
        created = self.create(profile="gcs_pubsub", secretArn=None, **overrides)
        endpoint = created.endpoint
        self.audience = f"https://hooks.appexample.com/hooks/{endpoint.endpoint_id}"
        if context:
            endpoint = self.set_context(endpoint, audience=self.audience, sender=SENDER)
        return endpoint

    def set_context(self, endpoint, **context):
        return self.service.update_connector_endpoint(
            TENANT,
            "connectors-service",
            endpoint.endpoint_id,
            UpdateConnectorEndpoint.model_validate({"profileContext": context}),
        ).endpoint

    def token(self, **claims) -> str:
        audience = claims.pop("audience", self.audience)
        return push_token(audience, now=self.now[0], **claims)

    def push(self, endpoint, body=None, *, token=None, headers=None):
        base = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token if token is not None else self.token()}",
        }
        base.update(headers or {})
        return self.connector_ingress().handle(
            endpoint_id=endpoint.endpoint_id,
            headers=base,
            body=push_body() if body is None else body,
            source_ip="198.51.100.1",
        )


@pytest.fixture
def gw(moto_env):
    return GcsWorld()


def test_create_makes_a_jwt_policy_with_no_secret_and_no_context_yet(gw):
    endpoint = gw.create(profile="gcs_pubsub", secretArn=None).endpoint
    assert endpoint.kind is EndpointKind.CONNECTOR and endpoint.connector_profile == "gcs_pubsub"
    assert endpoint.secrets == []
    assert endpoint.profile_context.present() == {}
    assert endpoint.target.queue_url == QUEUE


def test_the_context_builds_the_policy_exactly_as_the_contract_says(gw):
    endpoint = gw.create_gcs()
    (spec,) = endpoint.auth.verifiers
    assert spec.type == "jwt"
    assert spec.config == {
        "issuer": "https://accounts.google.com",
        "jwksUrl": "https://www.googleapis.com/oauth2/v3/certs",
        "algorithms": ["RS256"],
        "audience": gw.audience,
        "requiredClaims": {"email": SENDER, "email_verified": True},
    }
    stored = gw.endpoints.get_for_tenant(TENANT, endpoint.endpoint_id)
    assert stored.profile_context.present() == {"audience": gw.audience, "sender": SENDER}


def test_a_secret_is_refused_for_a_profile_with_none_and_required_for_one_with_one(gw):
    with pytest.raises(ManagementError) as exc:
        gw.create(profile="gcs_pubsub")  # carries the TAMS key secret
    assert (exc.value.status, exc.value.code) == (422, "secret_invalid")
    with pytest.raises(ManagementError) as exc:
        gw.create(secretArn=None)  # tams without its key
    assert (exc.value.status, exc.value.code) == (422, "secret_invalid")


def test_an_ip_allowlist_is_refused_for_google(gw):
    with pytest.raises(ManagementError) as exc:
        gw.create(profile="gcs_pubsub", secretArn=None, ipAllowlist=["203.0.113.0/24"])
    assert exc.value.code == "ip_allowlist_unsupported"


def test_a_valid_push_is_accepted_and_queued_once_in_the_objects_group(gw):
    endpoint = gw.create_gcs()
    response = gw.push(endpoint)
    assert (response.status, response.code) == (202, "ok")
    (sent,) = gw.queue.sent
    expected_group = f"{CONNECTOR}:{hashlib.sha256(b'incoming/clip 01.mov').digest()[0] % 64}"
    assert sent["group_id"] == expected_group
    assert sent["queue_url"] == QUEUE and sent["tenant_id"] == TENANT
    assert (
        sent["deduplication_id"]
        == hashlib.sha256(f"{endpoint.endpoint_id}|gcs|2070443601311540".encode()).hexdigest()
    )
    message = json.loads(sent["body"])
    assert message["kind"] == "gcs.notification"
    assert (message["tenantId"], message["connectorId"]) == (TENANT, CONNECTOR)
    assert message["hint"]["name"] == "incoming/clip 01.mov"
    assert "secret-from-data" not in sent["body"] and "Bearer" not in sent["body"]


def test_two_objects_may_land_in_different_groups_and_one_object_in_one(gw):
    endpoint = gw.create_gcs()
    for name in ("a.mov", "a.mov", "b.mov", "c.mov", "d.mov", "e.mov"):
        assert gw.push(endpoint, push_body(name=name, message_id=name + "x")).status == 202
    groups = [m["group_id"] for m in gw.queue.sent]
    assert groups[0] == groups[1]
    assert all(g.startswith(f"{CONNECTOR}:") for g in groups)
    assert len(set(groups)) > 1


@pytest.mark.parametrize(
    ("claims", "code"),
    [
        ({"audience": "https://hooks.appexample.com/hooks/whk_other"}, "audience_mismatch"),
        ({"email": "attacker@other.iam.gserviceaccount.com"}, "claim_mismatch"),
        ({"email": None}, "claim_mismatch"),
        ({"email_verified": False}, "claim_mismatch"),
        ({"email_verified": "true"}, "claim_mismatch"),
        ({"email_verified": None}, "claim_mismatch"),
        ({"iss": "https://evil.example"}, "issuer_mismatch"),
        ({"exp": 1_799_990_000, "iat": 1_799_980_000}, "token_expired"),
    ],
)
def test_a_token_that_fails_a_check_gets_401_and_queues_nothing(gw, claims, code):
    endpoint = gw.create_gcs()
    response = gw.push(endpoint, token=gw.token(**claims))
    assert (response.status, response.code) == (401, code)
    assert gw.queue.sent == []


def test_a_token_signed_by_another_key_gets_401(gw):
    endpoint = gw.create_gcs()
    response = gw.push(endpoint, token=gw.token(key=OTHER_KEY))
    assert (response.status, response.code) == (401, "signature_mismatch")
    assert gw.queue.sent == []


def test_a_token_for_one_endpoint_does_not_work_on_another(gw):
    first = gw.create_gcs()
    token = gw.token()
    assert gw.push(first, token=token).status == 202
    gw.service.delete_connector_endpoint(TENANT, "connectors-service", first.endpoint_id)
    second = gw.create_gcs()
    gw.queue.sent.clear()
    response = gw.push(second, token=token)
    assert (response.status, response.code) == (401, "audience_mismatch")
    assert gw.queue.sent == []


def test_no_token_a_malformed_token_or_no_bearer_scheme_gets_401(gw):
    endpoint = gw.create_gcs()
    for headers in (
        {"Authorization": ""},
        {"Authorization": "Bearer not-a-jwt"},
        {"Authorization": "Basic " + gw.token()},
        {"Authorization": gw.token()},
    ):
        response = gw.push(endpoint, token="x", headers=headers)
        assert response.status == 401, headers
    assert gw.queue.sent == []


def test_a_valid_token_on_a_malformed_body_gets_422_and_queues_nothing(gw):
    endpoint = gw.create_gcs()
    for body, code in (
        (b"{", "body_not_json"),
        (push_body(event_type="OBJECT_EXPLODE"), "event_type_not_subscribed"),
        (push_body(name="a\nb"), "object_invalid"),
        (push_body(name="x" * 1025), "object_invalid"),
    ):
        response = gw.push(endpoint, body)
        assert (response.status, response.code) == (422, code)
    assert gw.queue.sent == []


def test_a_body_over_the_endpoint_limit_gets_413_before_the_token_is_read(gw):
    endpoint = gw.create_gcs()
    assert endpoint.max_body_bytes == 65_536
    response = gw.push(endpoint, b"x" * 65_537, token="not-even-a-token")
    assert (response.status, response.code) == (413, "body_too_large")
    assert gw.queue.sent == []
    # At the limit the body is read, so the same bad token then gets 401.
    assert gw.push(endpoint, b"x" * 65_536, token="not-even-a-token").status == 401


@pytest.mark.parametrize("given", [{}, {"audience": True}, {"sender": True}])
def test_an_endpoint_missing_its_audience_or_sender_refuses_every_delivery(gw, given):
    endpoint = gw.create_gcs(context=False)
    gw.audience = f"https://hooks.appexample.com/hooks/{endpoint.endpoint_id}"
    context = {}
    if given.get("audience"):
        context["audience"] = gw.audience
    if given.get("sender"):
        context["sender"] = SENDER
    if context:
        endpoint = gw.set_context(endpoint, **context)
    # A token that would pass if the missing value were taken from anywhere.
    for token in (gw.token(), gw.token(audience="x"), gw.token(email="x@y.example")):
        response = gw.push(endpoint, token=token)
        assert (response.status, response.code) == (401, "profile_context_missing")
    assert gw.queue.sent == []


def test_the_stored_policy_of_a_contextless_endpoint_cannot_pass_either(gw):
    """Even if the ingress guard were skipped, the stored policy is unsatisfiable."""
    endpoint = gw.create_gcs(context=False)
    from shared_utilities.webhooks.verifiers import InboundRequest

    inbound = InboundRequest(
        headers={"Authorization": f"Bearer {push_token('x', now=gw.now[0])}"},
        body=b"{}",
        source_ip="198.51.100.1",
        now=gw.now[0],
        endpoint_id=endpoint.endpoint_id,
    )
    assert not gw.verify(
        endpoint.auth, inbound, lambda ref: (_ for _ in ()).throw(KeyError(ref))
    ).ok


def test_the_context_is_stored_returned_and_audited_without_a_secret(gw):
    endpoint = gw.create_gcs()
    from webhooks.domain.management import endpoint_view

    view = endpoint_view(endpoint, "https://hooks.appexample.com")
    assert view["profileContext"] == {"audience": gw.audience, "sender": SENDER}
    assert view["secrets"] == []
    update_audit = [a for a in gw.audit if a[0] == "WebhookEndpointUpdated"][-1]
    assert "audience" not in json.dumps(update_audit) and SENDER not in json.dumps(update_audit)


def test_an_update_keeps_the_fields_it_does_not_send(gw):
    endpoint = gw.create_gcs()
    changed = gw.set_context(endpoint, sender="medialake-push-ffff0000@p2.iam.gserviceaccount.com")
    assert changed.profile_context.audience == gw.audience
    assert changed.profile_context.sender.startswith("medialake-push-ffff0000")
    assert changed.auth.verifiers[0].config["requiredClaims"]["email"] == (
        changed.profile_context.sender
    )
    assert gw.push(changed).status == 401  # the old sender no longer passes


def test_a_profile_without_context_fields_refuses_a_context(gw):
    tams = gw.create().endpoint
    for fields in ({"audience": "https://x.example"}, {"sender": "a@b.example"}):
        with pytest.raises(ManagementError) as exc:
            gw.set_context(tams, **fields)
        assert (exc.value.status, exc.value.code) == (422, "profile_context_unsupported")
    with pytest.raises(ManagementError):
        gw.create(
            connectorId="aaaaaaaa-3456-4789-abcd-ef0123456789",
            queueUrl=QUEUE.replace("c0ffee12", "aaaaaaaa"),
            secretArn=gw.key_secret(TENANT, "aaaaaaaa-3456-4789-abcd-ef0123456789"),
            profileContext={"audience": "https://x.example"},
        )


def test_a_context_update_keeps_the_stored_ip_allowlist(gw):
    tams = gw.create(ipAllowlist=["203.0.113.0/24"]).endpoint
    kept = gw.service.update_connector_endpoint(
        TENANT, "connectors-service", tams.endpoint_id, UpdateConnectorEndpoint(profileContext={})
    ).endpoint
    assert [v.type for v in kept.auth.verifiers] == ["bearer", "ip_allowlist"]
    assert kept.auth.verifiers[1].config == {"cidrs": ["203.0.113.0/24"]}


def test_only_the_connector_routes_take_a_context(gw):
    plain = _trigger_request().model_dump()
    assert CreateEndpoint.model_validate(plain)
    with pytest.raises(ValidationError):
        CreateEndpoint.model_validate({**plain, "profileContext": {"audience": "https://x"}})
    with pytest.raises(ValidationError):
        UpdateConnectorEndpoint.model_validate({"profileContext": {"audience": ""}})
    with pytest.raises(ValidationError):
        UpdateConnectorEndpoint.model_validate({"profileContext": {"secret": "x"}})


def test_a_paused_endpoint_answers_503_and_queues_nothing(gw):
    endpoint = gw.create_gcs()
    gw.service.update_connector_endpoint(
        TENANT, "connectors-service", endpoint.endpoint_id, UpdateConnectorEndpoint(status="paused")
    )
    response = gw.push(endpoint)
    assert response.status == 503
    assert gw.queue.sent == []
