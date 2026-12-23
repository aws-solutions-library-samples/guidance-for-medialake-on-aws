"""The Azure profile: an Event Grid delivery with the connector's key → one hint on its queue.

The proof is the connector's own key in ``x-medialake-key``. The handshake answers only
after that key passed. Every check has a delivery that passes it and one that fails it, and a
refused delivery queues nothing.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

import pytest

from shared_utilities.webhooks.verifiers import InboundRequest
from tests.webhooks.test_connector_management import CONNECTOR, KEY, QUEUE, ConnectorWorld
from tests.webhooks.test_management import TENANT
from webhooks.domain.azure_notification import (
    SUBSCRIBED_EVENT_TYPES,
    VALIDATION_EVENT_TYPE,
    NotificationInvalid,
    build_hint,
    deduplication_id,
    group_key,
    handshake,
)
from webhooks.domain.management import ManagementError, UpdateConnectorEndpoint
from webhooks.domain.models import EndpointKind

JSON = "application/json"
URL = "https://myaccount.blob.core.windows.net/media/incoming/clip%2001.mov"
CODE = "512d38b6-c7b8-40c8-89fe-f46f9e9622b6"


def event(event_type: str = "Microsoft.Storage.BlobCreated", *, url: object = URL, **data) -> dict:
    """One Event Grid event as storage sends it, with fields the hint must drop."""
    body = {
        "id": "831e1650-001e-001b-66ab-eeb76e069631",
        "topic": "/subscriptions/s/resourceGroups/rg/providers/Microsoft.Storage/storageAccounts/a",
        "subject": "/blobServices/default/containers/media/blobs/secret-subject.mov",
        "eventType": event_type,
        "eventTime": "2026-12-19T00:01:02.9584103Z",
        "data": {
            "api": "PutBlockList",
            "requestId": "831e1650-001e-001b-66ab-eeb76e000000",
            "eTag": "0x8D4BCC2E4835CD0",
            "contentType": "video/quicktime",
            "contentLength": 524288,
            "blobType": "BlockBlob",
            "url": url,
            "sequencer": "00000000000004420000000000028963",
            "storageDiagnostics": {"batchId": "b2c9"},
            **data,
        },
        "dataVersion": "",
        "metadataVersion": "1",
    }
    if url is None:
        del body["data"]["url"]
    return body


def body_of(*events: dict) -> bytes:
    return json.dumps(list(events or [event()])).encode()


def validation(code: object = CODE) -> dict:
    return {
        "id": "2d1781af-3a4c-4d7c-bd0c-e34b19da4e66",
        "topic": "/subscriptions/s/resourceGroups/rg/providers/Microsoft.Storage/storageAccounts/a",
        "subject": "",
        "eventType": VALIDATION_EVENT_TYPE,
        "eventTime": "2026-12-19T00:00:00.1234567Z",
        "data": {
            "validationCode": code,
            "validationUrl": "https://rp-eastus.eventgrid.azure.net/x",
        },
        "dataVersion": "2",
        "metadataVersion": "1",
    }


def request_of(body: bytes) -> InboundRequest:
    return InboundRequest(
        headers={}, body=body, source_ip="198.51.100.1", now=0, endpoint_id="whk_a"
    )


# ------------------------------------------------------------------------- build_hint


def test_the_hint_has_only_the_agreed_fields_and_none_of_the_rest():
    hint = build_hint(body_of(), JSON)
    assert hint.to_wire() == {
        "eventType": "Microsoft.Storage.BlobCreated",
        "url": URL,
        "eTag": "0x8D4BCC2E4835CD0",
        "sequencer": "00000000000004420000000000028963",
        "eventTime": "2026-12-19T00:01:02.9584103Z",
        "eventId": "831e1650-001e-001b-66ab-eeb76e069631",
        "blobType": "BlockBlob",
        "contentLength": 524288,
    }
    assert "secret-subject" not in json.dumps(hint.to_wire())


def test_a_delete_event_without_size_or_blob_type_is_accepted():
    document = event("Microsoft.Storage.BlobDeleted")
    for key in ("contentLength", "blobType", "eTag", "contentType"):
        del document["data"][key]
    hint = build_hint(body_of(document), JSON)
    assert (hint.content_length, hint.blob_type, hint.etag) == (None, None, None)


def test_the_event_types_are_created_and_deleted():
    assert {
        "Microsoft.Storage.BlobCreated",
        "Microsoft.Storage.BlobDeleted",
    } == SUBSCRIBED_EVENT_TYPES


def _drop(field: str) -> bytes:
    document = event()
    document.pop(field, None)
    return body_of(document)


@pytest.mark.parametrize(
    ("body", "content_type", "code"),
    [
        (b"{", JSON, "body_not_json"),
        (b'{"a": 1}', JSON, "body_not_json"),
        (b'"x"', JSON, "body_not_json"),
        (body_of(), "text/plain", "body_not_json"),
        (b"[]", JSON, "event_invalid"),
        (b"[5]", JSON, "event_invalid"),
        (body_of(event(), event()), JSON, "too_many_events"),
        (body_of(event("Microsoft.Storage.BlobRenamed")), JSON, "event_type_not_subscribed"),
        (body_of(event("Microsoft.Storage.BlobTierChanged")), JSON, "event_type_not_subscribed"),
        (_drop("eventType"), JSON, "event_type_not_subscribed"),
        (_drop("id"), JSON, "id_invalid"),
        (body_of({**event(), "id": "../x"}), JSON, "id_invalid"),
        (body_of({**event(), "id": 5}), JSON, "id_invalid"),
        (body_of(event(url=None)), JSON, "url_invalid"),
        (body_of(event(url=5)), JSON, "url_invalid"),
        (body_of(event(url="http://a.blob.core.windows.net/c/b")), JSON, "url_invalid"),
        (body_of(event(url="file:///etc/passwd")), JSON, "url_invalid"),
        (body_of(event(url=URL + "\n")), JSON, "url_invalid"),
        (body_of(event(url=URL + "\x00")), JSON, "url_invalid"),
        (body_of(event(url=URL + "\tx")), JSON, "url_invalid"),
        (body_of(event(url="https://a.example/" + "x" * 4096)), JSON, "url_invalid"),
        (body_of(event(eTag=5)), JSON, "etag_invalid"),
        (body_of(event(eTag="a\nb")), JSON, "etag_invalid"),
        (body_of(event(eTag="x" * 129)), JSON, "etag_invalid"),
        (body_of(event(sequencer="a b")), JSON, "sequencer_invalid"),
        (body_of(event(sequencer=7)), JSON, "sequencer_invalid"),
        (body_of({**event(), "eventTime": "yesterday"}), JSON, "timestamp_invalid"),
        (body_of(event(blobType="Block Blob")), JSON, "blob_type_invalid"),
        (body_of(event(contentLength="5")), JSON, "content_length_invalid"),
        (body_of(event(contentLength=-1)), JSON, "content_length_invalid"),
        (body_of(event(contentLength=True)), JSON, "content_length_invalid"),
        (body_of(event(contentLength=1.5)), JSON, "content_length_invalid"),
    ],
)
def test_a_body_that_is_not_a_hint_is_refused_with_a_stable_code(body, content_type, code):
    with pytest.raises(NotificationInvalid) as exc:
        build_hint(body, content_type)
    assert exc.value.code == code


@pytest.mark.parametrize(
    "name",
    [
        # Event Grid sends a blob's name as it is. A real delivery for the first of these
        # was refused with url_invalid, four times, because of its space.
        "edge/name with spaces.png",
        "edge/hash#percent%plus+and&.png",
        "edge/literal%20not-a-space.png",
        "edge/question?equals=semi;colon.png",
        "edge/ünïcödé-名前.png",
        "wide\u3000space and\u00a0no-break space.mov",
    ],
)
def test_a_blob_address_is_kept_as_event_grid_sent_it(name):
    url = f"https://myaccount.blob.core.windows.net/media/{name}"
    assert build_hint(body_of(event(url=url)), JSON).url == url


def test_a_validation_event_is_not_a_hint():
    with pytest.raises(NotificationInvalid) as exc:
        build_hint(body_of(validation()), JSON)
    assert exc.value.code == "event_type_not_subscribed"


def test_dedupe_is_the_event_id_and_survives_a_retry_with_other_bytes():
    hint = build_hint(body_of(), JSON)
    retry = build_hint(body_of(event(extra="other")), JSON)
    now = datetime(2026, 1, 1, tzinfo=UTC)
    first = deduplication_id(endpoint_id="whk_a", hint=hint, body=b"1", received=now)
    assert first == deduplication_id(endpoint_id="whk_a", hint=retry, body=b"2", received=now)
    assert len(first) == 64
    assert first != deduplication_id(endpoint_id="whk_b", hint=hint, body=b"1", received=now)
    other = build_hint(body_of({**event(), "id": "another"}), JSON)
    assert first != deduplication_id(endpoint_id="whk_a", hint=other, body=b"1", received=now)


def test_the_group_is_one_of_64_from_the_blob_address_and_stable():
    hint = build_hint(body_of(), JSON)
    assert group_key(hint) == str(hashlib.sha256(URL.encode()).digest()[0] % 64)
    groups = {
        group_key(build_hint(body_of(event(url=f"https://a.blob.core.windows.net/c/{i}")), JSON))
        for i in range(400)
    }
    assert groups <= {str(n) for n in range(64)} and len(groups) > 32


# -------------------------------------------------------------------------- handshake


def test_the_handshake_answers_a_validation_event_with_its_code():
    assert handshake(request_of(body_of(validation()))) == (200, {"validationResponse": CODE})


def test_the_handshake_ignores_every_other_delivery():
    assert handshake(request_of(body_of())) is None
    assert handshake(request_of(b"{")) is None
    assert handshake(request_of(b"[]")) is None
    # Two events are not a handshake, even when one of them is a validation event.
    assert handshake(request_of(body_of(validation(), event()))) is None


@pytest.mark.parametrize("code", [None, 5, "", "a b", "x" * 129, "../x"])
def test_a_validation_event_without_a_usable_code_is_refused(code):
    with pytest.raises(NotificationInvalid) as exc:
        handshake(request_of(body_of(validation(code))))
    assert exc.value.code == "validation_code_invalid"


# ------------------------------------------------------------- policy and end to end


class AzureWorld(ConnectorWorld):
    def create_azure(self, **overrides):
        return self.create(profile="azure_event_grid", **overrides).endpoint

    def send(self, endpoint, body=None, *, key=KEY, headers=None):
        base = {"Content-Type": "application/json; charset=utf-8"}
        if key is not None:
            base["x-medialake-key"] = key
        base.update(headers or {})
        return self.connector_ingress().handle(
            endpoint_id=endpoint.endpoint_id,
            headers=base,
            body=body_of() if body is None else body,
            source_ip="198.51.100.1",
        )


@pytest.fixture
def aw(moto_env):
    return AzureWorld()


def test_create_makes_a_bearer_policy_on_the_key_header_with_the_connector_key(aw):
    endpoint = aw.create_azure()
    assert (
        endpoint.kind is EndpointKind.CONNECTOR and endpoint.connector_profile == "azure_event_grid"
    )
    (spec,) = endpoint.auth.verifiers
    assert (spec.type, spec.config) == (
        "bearer",
        {"secretRef": "connector-key", "header": "x-medialake-key", "scheme": ""},
    )
    (secret,) = endpoint.secrets
    assert (secret.ref, secret.secret_arn, secret.grace_in_secret) == (
        "connector-key",
        aw.secret_arn,
        True,
    )
    assert endpoint.target.queue_url == QUEUE
    assert endpoint.profile_context.present() == {}


def test_create_refuses_another_connectors_key_a_missing_key_a_context_and_an_allowlist(aw):
    other = "deadbeef-3456-4789-abcd-ef0123456789"
    with pytest.raises(ManagementError) as exc:
        aw.create(profile="azure_event_grid", secretArn=aw.key_secret(TENANT, other))
    assert (exc.value.status, exc.value.code) == (422, "secret_invalid")
    with pytest.raises(ManagementError) as exc:
        aw.create(profile="azure_event_grid", secretArn=None)
    assert exc.value.code == "secret_invalid"
    with pytest.raises(ManagementError) as exc:
        aw.create(profile="azure_event_grid", profileContext={"audience": "https://x.example"})
    assert exc.value.code == "profile_context_unsupported"
    with pytest.raises(ManagementError) as exc:
        aw.create(profile="azure_event_grid", ipAllowlist=["203.0.113.0/24"])
    assert exc.value.code == "ip_allowlist_unsupported"


def test_a_valid_event_is_accepted_and_queued_once_in_the_blobs_group(aw):
    endpoint = aw.create_azure()
    response = aw.send(endpoint)
    assert (response.status, response.code) == (202, "ok")
    (sent,) = aw.queue.sent
    assert sent["group_id"] == f"{CONNECTOR}:{hashlib.sha256(URL.encode()).digest()[0] % 64}"
    assert sent["queue_url"] == QUEUE and sent["tenant_id"] == TENANT
    assert (
        sent["deduplication_id"]
        == hashlib.sha256(
            f"{endpoint.endpoint_id}|azure|831e1650-001e-001b-66ab-eeb76e069631".encode()
        ).hexdigest()
    )
    message = json.loads(sent["body"])
    assert message["kind"] == "azure.notification"
    assert (message["tenantId"], message["connectorId"]) == (TENANT, CONNECTOR)
    assert message["hint"]["url"] == URL
    assert KEY not in sent["body"] and "secret-subject" not in sent["body"]


def test_a_blob_deleted_event_is_accepted(aw):
    endpoint = aw.create_azure()
    assert aw.send(endpoint, body_of(event("Microsoft.Storage.BlobDeleted"))).status == 202


@pytest.mark.parametrize("body_name", ["event", "validation"])
@pytest.mark.parametrize("key", [None, "", "x" * 64, KEY + "x", KEY[:-1]])
def test_a_wrong_or_missing_key_gets_401_even_for_a_validation_event(aw, body_name, key):
    endpoint = aw.create_azure()
    body = body_of(validation() if body_name == "validation" else event())
    response = aw.send(endpoint, body, key=key)
    assert response.status == 401
    assert response.body == {"error": "unauthorized"}  # no validationResponse leaks
    assert aw.queue.sent == []


def test_the_key_in_another_header_does_not_count(aw):
    endpoint = aw.create_azure()
    response = aw.send(endpoint, key=None, headers={"x-api-key": KEY, "Authorization": KEY})
    assert response.status == 401
    assert aw.queue.sent == []


def test_a_validation_event_with_the_key_gets_200_and_its_code_and_queues_nothing(aw):
    endpoint = aw.create_azure()
    response = aw.send(endpoint, body_of(validation()))
    assert (response.status, response.code) == (200, "handshake")
    assert response.body == {"validationResponse": CODE}
    assert json.loads(response.to_api_gateway()["body"]) == {"validationResponse": CODE}
    assert aw.queue.sent == []


def test_a_bad_validation_event_with_the_key_gets_422_and_a_two_event_one_gets_422(aw):
    endpoint = aw.create_azure()
    response = aw.send(endpoint, body_of(validation("a b")))
    assert (response.status, response.code) == (422, "validation_code_invalid")
    response = aw.send(endpoint, body_of(validation(), event()))
    assert (response.status, response.code) == (422, "too_many_events")
    assert aw.queue.sent == []


def _paused(aw):
    endpoint = aw.create_azure()
    aw.service.update_connector_endpoint(
        TENANT, "connectors-service", endpoint.endpoint_id, UpdateConnectorEndpoint(status="paused")
    )
    return endpoint


def test_a_paused_endpoint_answers_a_verified_handshake_and_queues_nothing(aw):
    # Found on the first real Azure deployment: a connector that waits for its setup has a
    # paused endpoint, Event Grid's subscription check got 503 and the customer's template
    # failed, so the setup could never pass.
    endpoint = _paused(aw)
    response = aw.send(endpoint, body_of(validation()))
    assert (response.status, response.code) == (200, "handshake")
    assert response.body == {"validationResponse": CODE}
    assert aw.queue.sent == []


def test_a_paused_endpoint_takes_in_no_event_even_with_the_key(aw):
    endpoint = _paused(aw)
    response = aw.send(endpoint, body_of(event()))
    assert (response.status, response.code) == (503, "endpoint_paused")
    assert aw.queue.sent == []


@pytest.mark.parametrize("key", [None, "", "x" * 64, KEY + "x", KEY[:-1]])
def test_a_paused_endpoint_answers_503_to_a_handshake_without_the_right_key(aw, key):
    endpoint = _paused(aw)
    response = aw.send(endpoint, body_of(validation()), key=key)
    assert (response.status, response.code) == (503, "endpoint_paused")
    assert response.body == {"error": "unavailable"}  # no validationResponse leaks
    assert aw.queue.sent == []


@pytest.mark.parametrize(
    "body", [b"{", b"[]", body_of(validation("a b")), body_of(validation(), event())]
)
def test_a_paused_endpoint_answers_503_to_a_malformed_handshake_with_the_key(aw, body):
    endpoint = _paused(aw)
    response = aw.send(endpoint, body)
    assert (response.status, response.code) == (503, "endpoint_paused")
    assert aw.queue.sent == []


def test_a_keyed_malformed_body_gets_422_and_queues_nothing(aw):
    endpoint = aw.create_azure()
    for body, code in (
        (b"{", "body_not_json"),
        (b'{"a": 1}', "body_not_json"),
        (b"[]", "event_invalid"),
        (body_of(event(), event()), "too_many_events"),
        (body_of(event("Microsoft.Storage.BlobTierChanged")), "event_type_not_subscribed"),
        (body_of(event(url="http://x.example/a")), "url_invalid"),
    ):
        response = aw.send(endpoint, body)
        assert (response.status, response.code) == (422, code)
    assert aw.queue.sent == []


def test_a_body_over_the_endpoint_limit_gets_413_before_the_key_is_read(aw):
    endpoint = aw.create_azure()
    response = aw.send(endpoint, b"[" + b" " * 65_536 + b"]", key="wrong")
    assert (response.status, response.code) == (413, "body_too_large")
    assert aw.queue.sent == []
    assert aw.send(endpoint, b"[" + b" " * 65_534 + b"]", key="wrong").status == 401


def test_one_blobs_events_share_a_group_and_others_may_not(aw):
    endpoint = aw.create_azure()
    for index, name in enumerate(("a", "a", "b", "c", "d", "e")):
        document = {**event(url=f"https://a.blob.core.windows.net/c/{name}"), "id": f"e{index}"}
        assert aw.send(endpoint, body_of(document)).status == 202
    groups = [m["group_id"] for m in aw.queue.sent]
    assert groups[0] == groups[1]
    assert len(set(groups)) > 1


def test_the_tams_and_box_endpoints_keep_one_group_per_connector(aw):
    endpoint = aw.create().endpoint  # the default profile
    assert aw.deliver(endpoint.endpoint_id).status == 202
    assert aw.queue.sent[-1]["group_id"] == CONNECTOR


def test_a_handshake_is_not_counted_as_a_delivery_but_an_accepted_event_is(aw, monkeypatch):
    from webhooks.ingress import handler as module

    counted: list[str] = []

    class Recorder:
        def __init__(self, *_args, **_kwargs) -> None: ...

        def webhook_delivery(self, outcome: str) -> None:
            counted.append(outcome)

        def webhook_verify_failure(self) -> None:
            counted.append("verify_failure")

    monkeypatch.setattr(module, "LiveSourceMetrics", Recorder)
    endpoint = aw.create_azure()
    module._connector_metrics(aw.send(endpoint, body_of(validation())))
    assert counted == []
    module._connector_metrics(aw.send(endpoint))
    assert counted == ["accepted"]
    module._connector_metrics(aw.send(endpoint, key="wrong"))
    assert counted == ["accepted", "rejected", "verify_failure"]
