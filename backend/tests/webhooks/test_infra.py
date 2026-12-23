"""AWS adapters and the ingress Lambda, end to end against moto.

The end-to-end test routes the published event through a real (moto) EventBridge rule
built by the PIPELINES pattern builder, so the two domains' halves of the
``WebhookReceived`` contract are checked against each other.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from pipelines.domain.trigger_provisioner import build_webhook_trigger_pattern
from shared_utilities.tenant_keys import webhook_route_keys
from shared_utilities.webhooks.verifiers import AuthPolicy, VerifierSpec
from webhooks.domain.ids import new_endpoint_id
from webhooks.domain.ingress import LedgerEntry
from webhooks.domain.models import (
    Endpoint,
    EndpointKind,
    EndpointMapping,
    EndpointSecret,
    EndpointStatus,
    EndpointTarget,
    TenantWebhookSettings,
)
from webhooks.infra.aws_adapters import S3BodyStore, SecretsManagerReader
from webhooks.infra.repositories import (
    DynamoDeliveryLedger,
    DynamoEndpointStore,
    DynamoRateLimiter,
    DynamoSettingsStore,
    TtlCache,
)

TABLE = "ml2-dev-webhooks"
BUCKET = "ml2-dev-runtime-data"
BODY_KEY = "arn:aws:kms:us-east-1:111122223333:key/11111111-2222-3333-4444-555555555555"
BUS = "ml2-dev-bus"
TENANT = "tenant-a"
SECRET_VALUE = "jira-secret"


@pytest.fixture
def aws():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)
        sm = boto3.client("secretsmanager", region_name="us-east-1")
        arn = sm.create_secret(
            Name=f"ml2-dev/{TENANT}/integration/int-1",
            SecretString=json.dumps({"value": SECRET_VALUE}),
        )["ARN"]
        yield {"ddb": ddb, "secret_arn": arn, "sm": sm}


def _endpoint(secret_arn: str, **overrides) -> Endpoint:
    base = {
        "endpoint_id": new_endpoint_id(),
        "tenant_id": TENANT,
        "kind": EndpointKind.TRIGGER,
        "status": EndpointStatus.ACTIVE,
        "target": EndpointTarget(pipeline_id="pipe-abc", trigger_instance_id="n_hook"),
        "auth": AuthPolicy(verifiers=[VerifierSpec(type="jira", config={"secretRef": "int-1"})]),
        "secrets": [EndpointSecret(ref="int-1", secret_arn=secret_arn)],
        "mapping": EndpointMapping(params={"issueKey": "issue.key"}),
    }
    base.update(overrides)
    return Endpoint(**base)


class TestEndpointStore:
    def test_round_trip_through_route(self, aws):
        store = DynamoEndpointStore(TABLE)
        endpoint = _endpoint(aws["secret_arn"])
        store.put(endpoint)
        assert DynamoEndpointStore(TABLE).get(endpoint.endpoint_id) == endpoint

    def test_route_holds_only_the_tenant(self, aws):
        endpoint = _endpoint(aws["secret_arn"])
        DynamoEndpointStore(TABLE).put(endpoint)
        pk, sk = webhook_route_keys(endpoint.endpoint_id)
        route = aws["ddb"].Table(TABLE).get_item(Key={"PK": pk, "SK": sk})["Item"]
        assert set(route) == {"PK", "SK", "tenant_id"}

    def test_route_cannot_move_tenant(self, aws):
        store = DynamoEndpointStore(TABLE)
        endpoint = _endpoint(aws["secret_arn"])
        store.put(endpoint)
        with pytest.raises(ClientError):
            store.put(endpoint.model_copy(update={"tenant_id": "tenant-b"}))

    def test_record_tenant_must_match_route(self, aws):
        endpoint = _endpoint(aws["secret_arn"])
        DynamoEndpointStore(TABLE).put(endpoint)
        pk, sk = webhook_route_keys(endpoint.endpoint_id)
        aws["ddb"].Table(TABLE).put_item(Item={"PK": pk, "SK": sk, "tenant_id": "tenant-b"})
        assert DynamoEndpointStore(TABLE).get(endpoint.endpoint_id) is None

    def test_negative_cache(self, aws):
        clock = [0.0]
        store = DynamoEndpointStore(TABLE, cache=TtlCache(60, 30, clock=lambda: clock[0]))
        endpoint = _endpoint(aws["secret_arn"])
        assert store.get(endpoint.endpoint_id) is None
        DynamoEndpointStore(TABLE).put(endpoint)
        assert store.get(endpoint.endpoint_id) is None  # still negatively cached
        clock[0] = 31
        assert store.get(endpoint.endpoint_id) == endpoint


class TestLedger:
    def test_claim_once_then_existing(self, aws):
        ledger = DynamoDeliveryLedger(TABLE)
        entry = LedgerEntry(delivery_id="dlv_1", status="pending", claimed_at=100, execution_id="e")
        kw = {"tenant_id": TENANT, "endpoint_id": "whk_x", "key": "k", "ttl_at": 999}
        assert ledger.claim(entry=entry, **kw) is None
        again = ledger.claim(
            entry=LedgerEntry(delivery_id="dlv_2", status="pending", claimed_at=101), **kw
        )
        assert again == entry

    def test_take_over_is_exclusive_and_never_reopens_accepted(self, aws):
        ledger = DynamoDeliveryLedger(TABLE)
        kw = {"tenant_id": TENANT, "endpoint_id": "whk_x", "key": "k"}
        ledger.claim(
            entry=LedgerEntry(delivery_id="d", status="pending", claimed_at=100), ttl_at=999, **kw
        )
        assert ledger.take_over(expected_claimed_at=100, now=200, **kw)
        assert not ledger.take_over(expected_claimed_at=100, now=201, **kw)
        ledger.finish(status="accepted", detail={}, **kw)
        assert not ledger.take_over(expected_claimed_at=200, now=300, **kw)


class TestRateLimiter:
    def test_window(self, aws):
        limiter = DynamoRateLimiter(TABLE)
        assert [limiter.allow(key="E#a", limit_per_second=2, now=10) for _ in range(3)] == [
            True,
            True,
            False,
        ]
        assert limiter.allow(key="E#a", limit_per_second=2, now=11)


class TestSettings:
    def test_defaults_when_absent(self, aws):
        assert DynamoSettingsStore(TABLE).tenant(TENANT) == TenantWebhookSettings()


class TestSecretReader:
    def test_previous_only_inside_grace(self, aws):
        aws["sm"].put_secret_value(
            SecretId=aws["secret_arn"],
            SecretString=json.dumps({"value": "rotated"}),
            VersionStages=["AWSCURRENT"],
        )
        reader = SecretsManagerReader(boto3.client("secretsmanager", region_name="us-east-1"))
        inside = EndpointSecret(ref="int-1", secret_arn=aws["secret_arn"], previous_valid_until=500)
        material = reader.material(inside, now=100)
        assert material.current == "rotated"
        assert material.candidates(100) == ["rotated", SECRET_VALUE]
        assert material.candidates(600) == ["rotated"]


def _api_event(endpoint_id: str, body: bytes, headers: dict[str, str]) -> dict:
    return {
        "resource": "/hooks/{endpointId}",
        "path": f"/hooks/{endpoint_id}",
        "httpMethod": "POST",
        "headers": headers,
        "multiValueHeaders": {k: [v] for k, v in headers.items()},
        "pathParameters": {"endpointId": endpoint_id},
        "requestContext": {"identity": {"sourceIp": "198.51.100.1"}},
        "body": base64.b64encode(body).decode(),
        "isBase64Encoded": True,
    }


class TestIngressLambda:
    @pytest.fixture
    def wired(self, aws, monkeypatch):
        events = boto3.client("events", region_name="us-east-1")
        events.create_event_bus(Name=BUS)
        sqs = boto3.client("sqs", region_name="us-east-1")
        queue_url = sqs.create_queue(QueueName="pipe-abc-trigger")["QueueUrl"]
        queue_arn = sqs.get_queue_attributes(QueueUrl=queue_url, AttributeNames=["QueueArn"])[
            "Attributes"
        ]["QueueArn"]
        # The rule the deploy worker would create for this pipeline's webhook-trigger node.
        events.put_rule(
            Name="pipe-abc-webhook",
            EventBusName=BUS,
            EventPattern=json.dumps(
                build_webhook_trigger_pattern(TENANT, "pipe-abc", "n_hook", {})
            ),
        )
        events.put_targets(
            Rule="pipe-abc-webhook", EventBusName=BUS, Targets=[{"Id": "q", "Arn": queue_arn}]
        )
        monkeypatch.setenv("WEBHOOKS_TABLE", TABLE)
        monkeypatch.setenv("WEBHOOKS_BODY_BUCKET", BUCKET)
        monkeypatch.setenv("WEBHOOKS_BODY_KMS_KEY_ARN", BODY_KEY)
        monkeypatch.setenv("EVENT_BUS_NAME", BUS)
        from webhooks.ingress import handler as module

        monkeypatch.setattr(module, "_service", None)
        endpoint = _endpoint(aws["secret_arn"])
        DynamoEndpointStore(TABLE).put(endpoint)
        return module, endpoint, sqs, queue_url

    def test_expected_refusals_are_not_logged_as_errors(self, wired, monkeypatch):
        """A 503 for an endpoint that is not accepting yet is the sender being told
        to retry, not a fault of ours. Logging it at ERROR drowned real failures."""
        from webhooks.domain.ingress import IngressResponse

        module, _endpoint_, _sqs, _q = wired
        calls: list[str] = []
        monkeypatch.setattr(module.logger, "info", lambda *a, **k: calls.append("info"))
        monkeypatch.setattr(module.logger, "error", lambda *a, **k: calls.append("error"))
        module._observe(
            IngressResponse(status=503, body={"error": "unavailable"}, code="endpoint_inactive")
        )
        module._observe(
            IngressResponse(status=401, body={"error": "unauthorized"}, code="signature_missing")
        )
        module._observe(
            IngressResponse(status=500, body={"error": "internal_error"}, code="publish_failed")
        )
        assert calls == ["info", "info", "error"]

    def test_signed_request_reaches_the_pipelines_trigger_queue(self, wired):
        module, endpoint, sqs, queue_url = wired
        body = json.dumps({"issue": {"key": "MED-42"}}).encode()
        sig = "sha256=" + hmac.new(SECRET_VALUE.encode(), body, hashlib.sha256).hexdigest()
        response = module.handler(
            _api_event(
                endpoint.endpoint_id,
                body,
                {"Content-Type": "application/json", "X-Hub-Signature": sig},
            ),
            None,
        )
        assert response["statusCode"] == 202, response["body"]
        payload = json.loads(response["body"])
        assert "Access-Control-Allow-Origin" not in response["headers"]

        messages = sqs.receive_message(QueueUrl=queue_url, WaitTimeSeconds=1).get("Messages", [])
        assert len(messages) == 1
        event = json.loads(messages[0]["Body"])
        assert event["detail"]["execution_name"] == payload["executionId"]
        assert event["detail"]["envelope"]["params"] == {"issueKey": "MED-42"}

        stored = boto3.client("s3", region_name="us-east-1").get_object(
            Bucket=BUCKET, Key=event["detail"]["body"]["key"]
        )
        assert stored["Body"].read() == body

    def test_bad_signature_is_401_and_nothing_routed(self, wired):
        module, endpoint, sqs, queue_url = wired
        response = module.handler(
            _api_event(
                endpoint.endpoint_id,
                b"{}",
                {"Content-Type": "application/json", "X-Hub-Signature": "sha256=00"},
            ),
            None,
        )
        assert response["statusCode"] == 401
        assert json.loads(response["body"]) == {"error": "unauthorized"}
        assert sqs.receive_message(QueueUrl=queue_url).get("Messages") is None

    def test_unknown_endpoint_404(self, wired):
        module, *_ = wired
        response = module.handler(_api_event(new_endpoint_id(), b"{}", {}), None)
        assert response["statusCode"] == 404


class TestS3BodyStore:
    """Bodies sit under ``webhooks/`` in the shared bucket, encrypted with the body key.

    The bucket default is the platform key, which the ingress role cannot use, so the key
    has to be named on every put.
    """

    def _put(self, store):
        from datetime import UTC, datetime

        return store.put(
            tenant_id=TENANT,
            endpoint_id="ep-1",
            delivery_id="d-1",
            body=b"{}",
            content_type="application/json",
            received=datetime(2026, 1, 2, tzinfo=UTC),
        )

    def test_put_names_the_body_key_and_the_webhooks_prefix(self):
        from unittest.mock import MagicMock

        client = MagicMock()
        ref = self._put(S3BodyStore(BUCKET, client=client, kms_key_id=BODY_KEY))

        kwargs = client.put_object.call_args.kwargs
        assert kwargs["Bucket"] == BUCKET
        assert kwargs["Key"] == f"webhooks/{TENANT}/ep-1/2026/01/02/d-1"
        assert kwargs["ServerSideEncryption"] == "aws:kms"
        assert kwargs["SSEKMSKeyId"] == BODY_KEY
        assert ref.key == kwargs["Key"]

    def test_put_without_a_key_is_refused_and_writes_nothing(self):
        from unittest.mock import MagicMock

        client = MagicMock()
        with pytest.raises(RuntimeError, match="WEBHOOKS_BODY_KMS_KEY_ARN"):
            self._put(S3BodyStore(BUCKET, client=client))
        client.put_object.assert_not_called()

    def test_get_only_reads_under_webhooks(self):
        with pytest.raises(KeyError):
            S3BodyStore(BUCKET, client=object()).get("agent-runs/t/r/x.json")


def test_route_record_is_the_only_unpartitioned_key():
    """Guardrail: only the route key lacks the TENANT# prefix."""
    import shared_utilities.tenant_keys as keys

    builders = [
        keys.webhook_endpoint_keys("t", "e"),
        keys.webhook_settings_keys("t"),
        keys.webhook_delivery_keys("t", "e", "k"),
        keys.webhook_rejection_keys("t", "e", "s"),
    ]
    assert all(pk.startswith("TENANT#t") for pk, _ in builders)
    assert keys.webhook_route_keys("e")[0] == "WHROUTE#e"


@pytest.fixture(autouse=True)
def _region(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.delenv("AWS_PROFILE", raising=False)


class TestEventBridgePublisher:
    """``WebhookReceived`` publishing, classic and EventsV2."""

    _ARN = (
        "arn:aws:events:us-east-1:123456789012:event-busv2/ml2-dev-events/abcdefghijklmnopqrstuvwxy"
    )
    _DETAIL = {"tenant_id": "t-1", "endpoint_id": "whk_a", "delivery_id": "dlv_1"}

    def test_the_queue_sender_stamps_the_tenant_and_keeps_the_fifo_ids(self):
        from unittest.mock import MagicMock

        from webhooks.infra.aws_adapters import SqsQueueSender

        client = MagicMock()
        SqsQueueSender(client=client).send(
            queue_url="https://sqs/q.fifo",
            body='{"k": 1}',
            group_id="conn-1",
            deduplication_id="dedupe-1",
            tenant_id="t-1",
        )
        kwargs = client.send_message.call_args.kwargs
        assert kwargs["MessageBody"] == '{"k": 1}'
        assert kwargs["MessageGroupId"] == "conn-1"
        assert kwargs["MessageDeduplicationId"] == "dedupe-1"
        assert kwargs["MessageAttributes"]["tenant_id"]["StringValue"] == "t-1"

    def test_classic_without_an_arn(self, monkeypatch):
        from unittest.mock import MagicMock

        from webhooks.infra.aws_adapters import EventBridgePublisher

        monkeypatch.delenv("EVENT_BUS_ARN", raising=False)
        classic = MagicMock()
        classic.put_events.return_value = {"FailedEntryCount": 0, "Entries": [{}]}
        EventBridgePublisher("ml2-dev-events", client=classic).publish(dict(self._DETAIL))
        assert classic.put_events.call_args.kwargs["Entries"][0]["EventBusName"] == "ml2-dev-events"

    def test_v2_groups_by_endpoint_and_dedupes_on_delivery(self, monkeypatch):
        from unittest.mock import MagicMock

        from webhooks.infra.aws_adapters import EventBridgePublisher

        monkeypatch.setenv("EVENT_BUS_ARN", self._ARN)
        v2 = MagicMock()
        v2.put_events.return_value = {"Entries": [{"SuccessCode": "DEDUPLICATED"}]}
        publisher = EventBridgePublisher("ml2-dev-events", v2_client=v2)
        publisher.publish(dict(self._DETAIL))  # DEDUPLICATED is a success: no raise
        kwargs = v2.put_events.call_args.kwargs
        assert kwargs["EventBusArn"] == self._ARN
        meta = kwargs["Entries"][0]["SystemMetadata"]
        assert meta["EventGroupId"] == "t-1:endpoint:whk_a"
        again = MagicMock()
        again.put_events.return_value = {"Entries": [{}]}
        EventBridgePublisher("b", v2_client=again).publish(dict(self._DETAIL))
        assert again.put_events.call_args.kwargs["Entries"][0]["SystemMetadata"] == meta

    def test_v2_rejection_raises(self, monkeypatch):
        from unittest.mock import MagicMock

        from webhooks.infra.aws_adapters import EventBridgePublisher, PublishError

        monkeypatch.setenv("EVENT_BUS_ARN", self._ARN)
        v2 = MagicMock()
        v2.put_events.return_value = {"Entries": [{"ErrorCode": "AccessDenied"}]}
        with pytest.raises(PublishError, match="AccessDenied"):
            EventBridgePublisher("b", v2_client=v2).publish(dict(self._DETAIL))
