"""The Box connector profile: signed Box V2 webhook → one hint on the connector's queue.

Box keys live in the Box Integration's one secret (``webhookSigningKeyPrimary`` /
``...Secondary``). The end-to-end tests use moto's Secrets Manager and the real reader,
so a named secret field is exercised for real. Signatures are the vectors in
``contracts/webhooks/signature-vectors.json`` (computed with openssl).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.webhooks.test_connector_management import (
    CONNECTOR,
    QUEUE,
    ConnectorWorld,
)
from tests.webhooks.test_management import TENANT
from webhooks.domain.box_notification import (
    SUBSCRIBED_TRIGGERS,
    NotificationInvalid,
    build_hint,
    deduplication_id,
)
from webhooks.domain.management import (
    CreateConnectorEndpoint,
    ManagementError,
    UpdateConnectorEndpoint,
)
from webhooks.domain.models import EndpointKind

VECTOR = json.loads(
    (
        Path(__file__).resolve().parents[3] / "contracts" / "webhooks" / "signature-vectors.json"
    ).read_text()
)["box"][1]
BODY = VECTOR["body"].encode()
PRIMARY, SECONDARY = VECTOR["primaryKey"], VECTOR["secondaryKey"]
JSON = "application/json"


def box_body(trigger: str = "FILE.UPLOADED", **over) -> bytes:
    """A Box V2 body as the docs show it, with fields the hint must never carry."""
    kind = "folder" if str(trigger).startswith("FOLDER") else "file"
    document = {
        "type": "webhook_event",
        "id": "eb0c4e06-751f-442c-86f8-fd5bb404dbec",
        "created_at": "2016-07-11T10:10:32-07:00",
        "trigger": trigger,
        "webhook": {"id": "53", "type": "webhook"},
        "created_by": {"type": "user", "id": "226067247", "name": "A Person", "login": "a@b.c"},
        "source": {
            "id": "73835521473",
            "type": kind,
            "name": "secret-name.png",
            "sha1": "2c61623e86bee78e6ab444af456bccc7a1164095",
            "path_collection": {"entries": [{"name": "Private folder"}]},
        },
        "additional_info": [],
    }
    document.update(over)
    return json.dumps(document).encode()


# ------------------------------------------------------------------------- build_hint


@pytest.mark.parametrize("trigger", sorted(SUBSCRIBED_TRIGGERS))
def test_every_subscribed_trigger_is_accepted(trigger):
    body = box_body(trigger)
    if trigger in ("WEBHOOK.DELETED", "NO_ACTIVE_SESSION"):
        body = box_body(trigger, source={"id": "53", "type": "webhook"})
    hint = build_hint(body, JSON)
    assert hint.trigger == trigger


def test_the_allowed_triggers_are_exactly_the_agreed_set():
    assert {
        *(
            f"FILE.{a}"
            for a in ["UPLOADED", "COPIED", "MOVED", "RENAMED", "TRASHED", "DELETED", "RESTORED"]
        ),
        *(
            f"FOLDER.{a}"
            for a in ["CREATED", "RENAMED", "MOVED", "TRASHED", "DELETED", "RESTORED", "COPIED"]
        ),
        "WEBHOOK.DELETED",
        "NO_ACTIVE_SESSION",
    } == SUBSCRIBED_TRIGGERS


def test_the_hint_has_only_the_six_fields_and_none_of_the_rest():
    hint = build_hint(box_body(), JSON)
    assert hint.to_wire() == {
        "trigger": "FILE.UPLOADED",
        "eventId": "eb0c4e06-751f-442c-86f8-fd5bb404dbec",
        "createdAt": "2016-07-11T10:10:32-07:00",
        "sourceType": "file",
        "sourceId": "73835521473",
        "webhookId": "53",
    }


@pytest.mark.parametrize(
    ("body", "content_type", "code"),
    [
        (b"{", JSON, "body_not_json"),
        (b"[]", JSON, "body_not_json"),
        (box_body(), "text/plain", "body_not_json"),
        (box_body("FILE.PREVIEWED"), JSON, "trigger_not_subscribed"),
        (box_body("file.uploaded"), JSON, "trigger_not_subscribed"),
        (box_body(trigger=None), JSON, "trigger_not_subscribed"),
        (box_body(id="../x"), JSON, "id_invalid"),
        (box_body(id=7), JSON, "id_invalid"),
        (json.dumps({"trigger": "FILE.UPLOADED"}).encode(), JSON, "id_invalid"),
        (box_body(created_at="yesterday"), JSON, "timestamp_invalid"),
        (box_body(webhook={"id": "5x"}), JSON, "id_invalid"),
        (box_body(source={"id": "12a", "type": "file"}), JSON, "subject_invalid"),
        (box_body(source={"id": 12, "type": "file"}), JSON, "subject_invalid"),
        (box_body(source={"id": "12", "type": "folder"}), JSON, "subject_invalid"),
        (box_body(source=None), JSON, "subject_invalid"),
        (box_body("FOLDER.CREATED", source={"id": "9", "type": "file"}), JSON, "subject_invalid"),
    ],
)
def test_a_body_that_is_not_a_hint_is_refused_with_a_stable_code(body, content_type, code):
    with pytest.raises(NotificationInvalid) as exc:
        build_hint(body, content_type)
    assert exc.value.code == code


def test_the_root_folder_id_is_valid():
    hint = build_hint(box_body("FOLDER.CREATED", source={"id": "0", "type": "folder"}), JSON)
    assert hint.source_id == "0"


def test_a_webhook_trigger_never_fails_on_its_source():
    for source in (None, {"id": "not-digits", "type": "Weird Type"}, {"id": 5}):
        hint = build_hint(box_body("WEBHOOK.DELETED", source=source), JSON)
        assert (hint.source_type, hint.source_id) == (None, None)


def test_dedupe_is_the_event_id_and_survives_a_retry_with_other_bytes():
    hint = build_hint(box_body(), JSON)
    retry = build_hint(box_body(additional_info=["retry"]), JSON)
    now = datetime(2026, 1, 1, tzinfo=UTC)
    first = deduplication_id(endpoint_id="whk_a", hint=hint, body=b"1", received=now)
    assert first == deduplication_id(endpoint_id="whk_a", hint=retry, body=b"2", received=now)
    assert len(first) == 64
    assert first != deduplication_id(endpoint_id="whk_b", hint=hint, body=b"1", received=now)
    other = build_hint(box_body(id="another-event"), JSON)
    assert first != deduplication_id(endpoint_id="whk_a", hint=other, body=b"1", received=now)


# --------------------------------------------------------------- create (management)


class BoxWorld(ConnectorWorld):
    """A connector world whose endpoint secret is a Box Integration's secret."""

    def __init__(self) -> None:
        super().__init__()
        self.now[0] = VECTOR["timestampEpoch"] + 120
        self.tams_secret_arn = self.secret_arn
        self.secret_arn = self.integration_secret(TENANT, "int-box-1", PRIMARY, SECONDARY)

    def integration_secret(self, tenant: str, integration: str, primary: str, secondary: str):
        document = {
            "clientId": "id",
            "clientSecret": "client-secret-value",
            "webhookSigningKeyPrimary": primary,
            "webhookSigningKeySecondary": secondary,
        }
        name = f"ml2-dev/{tenant}/integration/{integration}"
        return self.sm.create_secret(Name=name, SecretString=json.dumps(document))["ARN"]

    def create_box(self, **overrides):
        return self.create(profile="box", **overrides)

    def post(self, endpoint_id, body=BODY, headers=None):
        base = {
            "Content-Type": "application/json",
            "BOX-DELIVERY-TIMESTAMP": VECTOR["timestamp"],
            "BOX-SIGNATURE-PRIMARY": VECTOR["primarySignature"],
            "BOX-SIGNATURE-SECONDARY": VECTOR["secondarySignature"],
        }
        base.update(headers or {})
        return self.connector_ingress().handle(
            endpoint_id=endpoint_id, headers=base, body=body, source_ip="198.51.100.1"
        )


@pytest.fixture
def bw(moto_env):
    return BoxWorld()


def test_create_box_endpoint_assigns_the_box_policy_and_field_refs(bw):
    endpoint = bw.create_box().endpoint
    assert endpoint.kind is EndpointKind.CONNECTOR
    assert endpoint.connector_profile == "box"
    assert endpoint.auth.mode.value == "any"
    assert [(v.type, v.config) for v in endpoint.auth.verifiers] == [
        ("box", {"secretRef": "box-signing-primary"}),
        ("box_secondary", {"secretRef": "box-signing-secondary"}),
    ]
    assert [(s.ref, s.field, s.secret_arn) for s in endpoint.secrets] == [
        ("box-signing-primary", "webhookSigningKeyPrimary", bw.secret_arn),
        ("box-signing-secondary", "webhookSigningKeySecondary", bw.secret_arn),
    ]
    assert not any(s.grace_in_secret for s in endpoint.secrets)
    stored = bw.endpoints.get_for_tenant(TENANT, endpoint.endpoint_id)
    assert stored.connector_profile == "box" and stored.secrets == endpoint.secrets
    # Only the ARN and field are stored, never a key value.
    assert PRIMARY not in json.dumps(stored.to_item())
    assert SECONDARY not in json.dumps(stored.to_item())


def test_the_profile_defaults_to_tams_and_unknown_is_refused(bw):
    assert (
        bw.service.create_connector_endpoint(
            TENANT, "connectors-service", bw.request(secretArn=bw.tams_secret_arn)
        ).endpoint.connector_profile
        == "tams"
    )
    with pytest.raises(ManagementError) as exc:
        bw.create(profile="nope")
    assert (exc.value.status, exc.value.code) == (422, "profile_unknown")


def test_box_secret_must_be_this_tenants_integration_secret(bw):
    for arn in (
        bw.integration_secret("tenant-b", "int-box-1", PRIMARY, SECONDARY),
        bw.tams_secret_arn,  # a connector's own key is not a Box secret
        bw.secret_arn.replace("integration", "integrations"),
    ):
        with pytest.raises(ManagementError) as exc:
            bw.create_box(secretArn=arn)
        assert (exc.value.status, exc.value.code) == (422, "secret_invalid")


def test_tams_secret_is_not_accepted_for_a_box_secret_name_and_vice_versa(bw):
    with pytest.raises(ManagementError) as exc:
        bw.create(secretArn=bw.secret_arn)  # tams profile, integration secret
    assert exc.value.code == "secret_invalid"


def test_box_has_no_ip_allowlist_and_a_repeat_with_another_profile_conflicts(bw):
    with pytest.raises(ManagementError) as exc:
        bw.create_box(ipAllowlist=["203.0.113.0/24"])
    assert (exc.value.status, exc.value.code) == (422, "ip_allowlist_unsupported")
    endpoint = bw.create_box().endpoint
    assert bw.create_box().existing
    with pytest.raises(ManagementError) as exc:
        bw.create(secretArn=bw.tams_secret_arn)
    assert (exc.value.status, exc.value.code) == (409, "profile_mismatch")
    with pytest.raises(ManagementError) as exc:
        bw.service.update_connector_endpoint(
            TENANT,
            "connectors-service",
            endpoint.endpoint_id,
            UpdateConnectorEndpoint(ipAllowlist=["203.0.113.0/24"]),
        )
    assert exc.value.code == "ip_allowlist_unsupported"


def test_the_create_request_defaults_to_the_tams_profile():
    parsed = CreateConnectorEndpoint.model_validate(
        {"connectorId": CONNECTOR, "queueUrl": QUEUE, "secretArn": "arn"}
    )
    assert parsed.profile == "tams"


# ------------------------------------------------------------------ ingress (moto)


def test_a_signed_delivery_is_enqueued_as_a_box_notification(bw):
    endpoint = bw.create_box().endpoint
    response = bw.post(endpoint.endpoint_id)
    assert response.status == 202, response.code
    (sent,) = bw.queue.sent
    assert sent["queue_url"] == QUEUE and sent["group_id"] == CONNECTOR
    assert len(sent["deduplication_id"]) == 64
    message = json.loads(sent["body"])
    assert message["kind"] == "box.notification"
    assert message["tenantId"] == TENANT and message["connectorId"] == CONNECTOR
    assert message["endpointId"] == endpoint.endpoint_id


def test_the_message_forwards_nothing_but_the_hint(bw):
    endpoint = bw.create_box().endpoint
    body = box_body()
    signed = _sign(body)
    assert bw.post(endpoint.endpoint_id, body, signed).status == 202
    text = bw.queue.sent[0]["body"]
    message = json.loads(text)
    assert message["hint"] == {
        "trigger": "FILE.UPLOADED",
        "eventId": "eb0c4e06-751f-442c-86f8-fd5bb404dbec",
        "createdAt": "2016-07-11T10:10:32-07:00",
        "sourceType": "file",
        "sourceId": "73835521473",
        "webhookId": "53",
    }
    for leaked in ("secret-name.png", "Private folder", "a@b.c", "2c61623e", PRIMARY, SECONDARY):
        assert leaked not in text


def _sign(body: bytes) -> dict[str, str]:
    """Signature headers for ``body`` under the vector's keys and timestamp (Python HMAC)."""
    import base64
    import hashlib
    import hmac

    message = body + VECTOR["timestamp"].encode()

    def digest(key: str) -> str:
        return base64.b64encode(hmac.new(key.encode(), message, hashlib.sha256).digest()).decode()

    return {
        "BOX-SIGNATURE-PRIMARY": digest(PRIMARY),
        "BOX-SIGNATURE-SECONDARY": digest(SECONDARY),
    }


@pytest.mark.parametrize(
    "headers",
    [
        {"BOX-SIGNATURE-PRIMARY": "AAAA", "BOX-SIGNATURE-SECONDARY": "AAAA"},
        {"BOX-SIGNATURE-PRIMARY": "", "BOX-SIGNATURE-SECONDARY": ""},
        {"BOX-DELIVERY-TIMESTAMP": "2026-01-15T10:00:01-07:00"},
        {"BOX-DELIVERY-TIMESTAMP": "yesterday"},
        {"BOX-SIGNATURE-PRIMARY": VECTOR["secondarySignature"], "BOX-SIGNATURE-SECONDARY": "A"},
    ],
)
def test_an_unsigned_or_wrongly_signed_delivery_is_refused_and_enqueues_nothing(bw, headers):
    endpoint = bw.create_box().endpoint
    assert bw.post(endpoint.endpoint_id, headers=headers).status == 401
    assert bw.queue.sent == []


def test_a_delivery_without_any_signature_header_is_refused(bw):
    endpoint = bw.create_box().endpoint
    response = bw.connector_ingress().handle(
        endpoint_id=endpoint.endpoint_id,
        headers={"Content-Type": "application/json"},
        body=BODY,
        source_ip="198.51.100.1",
    )
    assert response.status == 401 and bw.queue.sent == []


def test_a_tampered_body_is_refused(bw):
    endpoint = bw.create_box().endpoint
    assert bw.post(endpoint.endpoint_id, BODY + b" ").status == 401
    assert bw.queue.sent == []


def test_a_delivery_older_than_ten_minutes_is_refused(bw):
    endpoint = bw.create_box().endpoint
    bw.now[0] = VECTOR["timestampEpoch"] + 600
    assert bw.post(endpoint.endpoint_id).status == 202
    bw.now[0] = VECTOR["timestampEpoch"] + 601
    assert bw.post(endpoint.endpoint_id).status == 401
    assert len(bw.queue.sent) == 1


def test_either_key_alone_is_enough_and_a_rotated_key_still_works_through_the_other(bw):
    endpoint = bw.create_box().endpoint
    bw.sm.put_secret_value(
        SecretId=bw.secret_arn,
        SecretString=json.dumps(
            {"webhookSigningKeyPrimary": "rotated", "webhookSigningKeySecondary": SECONDARY}
        ),
    )
    assert bw.post(endpoint.endpoint_id).status == 202


def test_an_unset_key_fails_closed_for_its_verifier_only(bw):
    endpoint = bw.create_box().endpoint
    bw.sm.put_secret_value(
        SecretId=bw.secret_arn,
        SecretString=json.dumps(
            {"webhookSigningKeyPrimary": "", "webhookSigningKeySecondary": SECONDARY}
        ),
    )
    # The primary signature (valid under the old primary key) no longer verifies ...
    only_primary = {"BOX-SIGNATURE-SECONDARY": "AAAA"}
    assert bw.post(endpoint.endpoint_id, headers=only_primary).status == 401
    # ... and the secondary still does.
    assert bw.post(endpoint.endpoint_id).status == 202


def test_both_keys_unset_or_missing_refuses_every_delivery(bw):
    endpoint = bw.create_box().endpoint
    for document in ({"webhookSigningKeyPrimary": "", "webhookSigningKeySecondary": ""}, {}):
        bw.sm.put_secret_value(SecretId=bw.secret_arn, SecretString=json.dumps(document))
        assert bw.post(endpoint.endpoint_id).status == 401
    # A bare string secret has no field: nothing to verify against.
    bw.sm.put_secret_value(SecretId=bw.secret_arn, SecretString=PRIMARY)
    assert bw.post(endpoint.endpoint_id).status == 401
    assert bw.queue.sent == []


def test_the_integration_value_fields_are_never_used_as_a_signing_key(bw):
    # The secret also holds ``clientSecret``/``value``-like fields: only the named field counts.
    endpoint = bw.create_box().endpoint
    bw.sm.put_secret_value(
        SecretId=bw.secret_arn,
        SecretString=json.dumps({"value": PRIMARY, "apiKey": SECONDARY, "secret": PRIMARY}),
    )
    assert bw.post(endpoint.endpoint_id).status == 401


def test_a_body_over_the_connector_cap_is_refused(bw):
    endpoint = bw.create_box().endpoint
    big = b'{"pad":"' + b"x" * 70_000 + b'"}'
    assert bw.post(endpoint.endpoint_id, big).status == 413
    assert bw.queue.sent == []


def test_a_signed_body_that_is_not_a_hint_is_422_and_enqueues_nothing(bw):
    endpoint = bw.create_box().endpoint
    body = box_body("FILE.PREVIEWED")
    response = bw.post(endpoint.endpoint_id, body, _sign(body))
    assert (response.status, response.code) == (422, "trigger_not_subscribed")
    assert bw.queue.sent == []


def test_a_box_retry_with_a_new_delivery_id_dedupes_on_the_event_id(bw):
    endpoint = bw.create_box().endpoint
    first = bw.post(endpoint.endpoint_id)
    retry = bw.post(endpoint.endpoint_id, headers={"BOX-DELIVERY-ID": "another"})
    assert first.status == retry.status == 202
    ids = {s["deduplication_id"] for s in bw.queue.sent}
    assert len(ids) == 1


def test_the_tenant_comes_from_the_record_not_a_header_or_the_body(bw):
    endpoint = bw.create_box().endpoint
    body = box_body(tenantId="tenant-b", connectorId="other")
    assert bw.post(endpoint.endpoint_id, body, _sign(body)).status == 202
    message = json.loads(bw.queue.sent[0]["body"])
    assert (message["tenantId"], message["connectorId"]) == (TENANT, CONNECTOR)


# ----------------------------------------------------------------- secret field, records


def test_secret_value_reads_the_named_field_only():
    from webhooks.infra.aws_adapters import _secret_value

    document = json.dumps({"value": "v", "webhookSigningKeyPrimary": "p", "n": 5, "e": ""})
    assert _secret_value(document, "webhookSigningKeyPrimary") == "p"
    for field in ("missing", "n", "e"):  # absent, not a string, empty: no secret
        assert _secret_value(document, field) == ""
    assert _secret_value("plain-string", "webhookSigningKeyPrimary") == ""
    assert _secret_value('["p"]', "webhookSigningKeyPrimary") == ""
    # Unchanged without a field.
    assert _secret_value(document) == "v"
    assert _secret_value("plain-string") == "plain-string"


def test_a_record_written_before_profiles_is_tams():
    from tests.webhooks.test_connector_ingress import connector_endpoint
    from webhooks.domain.models import Endpoint

    item = connector_endpoint().to_item()
    del item["connector_profile"]
    assert Endpoint.from_item(item).connector_profile == "tams"


def test_the_box_workers_triggers_are_the_ones_this_profile_accepts():
    """The triggers the Box worker asks Box for (its ``TRIGGERS``) are every item trigger the
    profile accepts, so a webhook the worker creates is never refused at the endpoint."""
    import ast

    source = (
        Path(__file__).resolve().parents[3]
        / "extensions"
        / "connectors"
        / "box"
        / "2.0.0"
        / "src"
        / "box_webhooks.py"
    ).read_text()
    triggers = next(
        ast.literal_eval(node.value)
        for node in ast.parse(source).body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "TRIGGERS"
    )
    assert set(triggers) == {t for t in SUBSCRIBED_TRIGGERS if t.startswith(("FILE.", "FOLDER."))}
    assert len(triggers) == len(set(triggers))
