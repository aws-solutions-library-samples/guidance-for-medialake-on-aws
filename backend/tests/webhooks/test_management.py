"""ManagementService over the real DynamoDB / Secrets Manager / S3 adapters (moto)."""

from __future__ import annotations

import hashlib
import hmac
import json

import boto3
import pytest

from shared_utilities.webhooks.verifiers import AuthPolicy, VerifierSpec
from webhooks.domain.ingress import IngressService
from webhooks.domain.management import (
    CreateEndpoint,
    ManagementError,
    ManagementService,
    SecretSpec,
    UpdateEndpoint,
)
from webhooks.domain.models import (
    EndpointKind,
    EndpointMapping,
    EndpointStatus,
    EndpointTarget,
    PlatformWebhookLimits,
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
from webhooks.infra.secret_store import SecretStore
from webhooks.workers.events.handler import WEBHOOK_TRIGGER_SOURCE, handle_event

from .conftest import BODY_KEY, BUCKET, TABLE

TENANT = "tenant-a"
OTHER = "tenant-b"


class Published(list):
    def publish(self, detail):
        self.append(detail)


class World:
    def __init__(self, platform: PlatformWebhookLimits | None = None):
        self.now = [1_800_000_000]
        self.platform = platform or PlatformWebhookLimits()
        self.endpoints = DynamoEndpointStore(TABLE, cache=TtlCache(0, 0))
        self.settings = DynamoSettingsStore(TABLE, cache=TtlCache(0, 0))
        self.ledger = DynamoDeliveryLedger(TABLE)
        self.secrets = SecretsManagerReader(boto3.client("secretsmanager", region_name="us-east-1"))
        self.bodies = S3BodyStore(BUCKET, kms_key_id=BODY_KEY)
        self.published = Published()
        self.audit: list[tuple[str, dict]] = []
        self.service = ManagementService(
            endpoints=self.endpoints,
            settings=self.settings,
            secret_writer=SecretStore(table_name=TABLE),
            secret_reader=self.secrets,
            deliveries=self.ledger,
            bodies=self.bodies,
            publisher=self.published,
            platform=self.platform,
            audit=lambda t, d: self.audit.append((t, d)),
            clock=lambda: self.now[0],
        )

    def ingress(self) -> IngressService:
        from datetime import UTC, datetime

        return IngressService(
            endpoints=DynamoEndpointStore(TABLE, cache=TtlCache(0, 0)),
            settings=self.settings,
            secrets=SecretsManagerReader(boto3.client("secretsmanager", region_name="us-east-1")),
            ledger=self.ledger,
            bodies=self.bodies,
            publisher=self.published,
            rate_limiter=DynamoRateLimiter(TABLE),
            platform=self.platform,
            clock=lambda: datetime.fromtimestamp(self.now[0], UTC),
        )


def _trigger_request(instance="n_hook", pipeline="pipe-abc") -> CreateEndpoint:
    return CreateEndpoint(
        kind=EndpointKind.TRIGGER,
        target=EndpointTarget(pipeline_id=pipeline, trigger_instance_id=instance),
        auth=AuthPolicy(verifiers=[VerifierSpec(type="github", config={"secretRef": "signing"})]),
        secrets=[SecretSpec(ref="signing", generate="hmac")],
        mapping=EndpointMapping(params={"ref": "ref"}),
    )


def _signed(secret: str, body: bytes) -> dict[str, str]:
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return {"Content-Type": "application/json", "X-Hub-Signature-256": sig}


@pytest.fixture
def world(moto_env):
    return World()


class TestCreate:
    def test_create_generates_secret_once_and_starts_inactive(self, world, moto_env):
        created = world.service.create(TENANT, "u-1", _trigger_request())
        assert created.endpoint.status is EndpointStatus.INACTIVE
        value = created.revealed["signing"]
        assert len(value) >= 40
        stored = world.endpoints.get_for_tenant(TENANT, created.endpoint.endpoint_id)
        assert stored.secrets[0].secret_arn.startswith("arn:aws:secretsmanager:")
        # The value lives in Secrets Manager only — never in the table or the audit event.
        assert value not in json.dumps(moto_env.Table(TABLE).scan()["Items"], default=str)
        assert value not in json.dumps(world.audit, default=str)
        assert world.audit[0][0] == "WebhookEndpointCreated"

    def test_secret_is_registered_for_teardown(self, world, moto_env):
        created = world.service.create(TENANT, "u-1", _trigger_request())
        items = moto_env.Table(TABLE).scan()["Items"]
        registered = [i for i in items if i.get("resource_type") == "secret"]
        assert registered and created.endpoint.endpoint_id in registered[0]["physical_id"]

    def test_create_is_idempotent_per_trigger_node(self, world):
        first = world.service.create(TENANT, "u-1", _trigger_request())
        again = world.service.create(TENANT, "u-1", _trigger_request())
        assert again.existing
        assert again.endpoint.endpoint_id == first.endpoint.endpoint_id
        assert again.revealed == {}

    def test_trigger_needs_target(self, world):
        request = _trigger_request()
        request = request.model_copy(update={"target": EndpointTarget(pipeline_id="p")})
        with pytest.raises(ManagementError) as exc:
            world.service.create(TENANT, "u-1", request)
        assert exc.value.code == "target_invalid"

    def test_limit(self, world):
        world.settings.put(TENANT, TenantWebhookSettings(max_endpoints=1))
        world.service.create(TENANT, "u-1", _trigger_request("a"))
        with pytest.raises(ManagementError) as exc:
            world.service.create(TENANT, "u-1", _trigger_request("b"))
        assert exc.value.status == 409


class TestIsolation:
    def test_other_tenant_cannot_read_update_or_revoke(self, world):
        created = world.service.create(TENANT, "u-1", _trigger_request())
        endpoint_id = created.endpoint.endpoint_id
        for call in (
            lambda: world.service.get(OTHER, endpoint_id),
            lambda: world.service.update(OTHER, "x", endpoint_id, UpdateEndpoint(description="x")),
            lambda: world.service.revoke(OTHER, "x", endpoint_id),
        ):
            with pytest.raises(ManagementError) as exc:
                call()
            assert exc.value.status == 404
        assert world.service.list(OTHER)[0] == []


class TestLifecycleAndIngress:
    def test_deploy_activates_then_signed_request_is_accepted(self, world):
        created = world.service.create(TENANT, "u-1", _trigger_request())
        endpoint_id = created.endpoint.endpoint_id
        secret = created.revealed["signing"]
        body = b'{"ref":"main"}'

        assert (
            world.ingress()
            .handle(
                endpoint_id=endpoint_id,
                headers=_signed(secret, body),
                body=body,
                source_ip="1.2.3.4",
            )
            .status
            == 503
        )  # inactive until deployed

        event = {
            "detail-type": "PipelineDeployed",
            "detail": {
                "tenant_id": TENANT,
                "pipeline_id": "pipe-abc",
                "webhook_trigger_instance_ids": ["n_hook"],
                "active": True,
            },
        }
        assert handle_event(event, world.service, world.ledger) == "deployed:1"
        response = world.ingress().handle(
            endpoint_id=endpoint_id, headers=_signed(secret, body), body=body, source_ip="1.2.3.4"
        )
        assert response.status == 202, response.code
        execution_id = response.body["executionId"]

        # The run's fate flows back onto the delivery.
        started = {
            "detail-type": "ExecutionStarted",
            "detail": {
                "tenant_id": TENANT,
                "execution_id": execution_id,
                "trigger_source": WEBHOOK_TRIGGER_SOURCE,
            },
        }
        assert handle_event(started, world.service, world.ledger) == "run:started"
        items, _ = world.service.deliveries(TENANT, endpoint_id, limit=10, cursor=None)
        delivery = next(i for i in items if i["type"] == "delivery")
        assert delivery["runStatus"] == "started"
        assert delivery["executionId"] == execution_id

        # A late TriggerRejected cannot downgrade a started run.
        rejected = {
            "detail-type": "TriggerRejected",
            "detail": {
                "tenant_id": TENANT,
                "execution_name": execution_id,
                "reason": "hop_limit_exceeded",
                "trigger_source": WEBHOOK_TRIGGER_SOURCE,
            },
        }
        handle_event(rejected, world.service, world.ledger)
        items, _ = world.service.deliveries(TENANT, endpoint_id, limit=10, cursor=None)
        assert next(i for i in items if i["type"] == "delivery")["runStatus"] == "started"

    def test_toggle_pauses_and_resumes(self, world):
        created = world.service.create(TENANT, "u-1", _trigger_request())
        world.service.on_pipeline_deployed(TENANT, "pipe-abc", ["n_hook"], active=True)
        world.service.on_pipeline_toggled(TENANT, "pipe-abc", active=False)
        assert world.service.get(TENANT, created.endpoint.endpoint_id).status is (
            EndpointStatus.PAUSED
        )
        world.service.on_pipeline_toggled(TENANT, "pipe-abc", active=True)
        assert world.service.get(TENANT, created.endpoint.endpoint_id).status is (
            EndpointStatus.ACTIVE
        )

    def test_redeploy_without_the_node_deactivates(self, world):
        created = world.service.create(TENANT, "u-1", _trigger_request())
        world.service.on_pipeline_deployed(TENANT, "pipe-abc", ["n_hook"], active=True)
        world.service.on_pipeline_deployed(TENANT, "pipe-abc", [], active=True)
        assert world.service.get(TENANT, created.endpoint.endpoint_id).status is (
            EndpointStatus.INACTIVE
        )

    def test_user_disable_survives_deploys(self, world):
        created = world.service.create(TENANT, "u-1", _trigger_request())
        endpoint_id = created.endpoint.endpoint_id
        world.service.update(TENANT, "u-1", endpoint_id, UpdateEndpoint(status="disabled"))
        world.service.on_pipeline_deployed(TENANT, "pipe-abc", ["n_hook"], active=True)
        assert world.service.get(TENANT, endpoint_id).status is EndpointStatus.DISABLED

    def test_pipeline_delete_revokes_and_deletes_secrets(self, world):
        created = world.service.create(TENANT, "u-1", _trigger_request())
        arn = created.endpoint.secrets[0].secret_arn
        handle_event(
            {
                "detail-type": "PipelineDeleted",
                "detail": {"tenant_id": TENANT, "pipeline_id": "pipe-abc"},
            },
            world.service,
            world.ledger,
        )
        with pytest.raises(ManagementError):
            world.service.get(TENANT, created.endpoint.endpoint_id)
        sm = boto3.client("secretsmanager", region_name="us-east-1")
        with pytest.raises(sm.exceptions.ResourceNotFoundException):
            sm.get_secret_value(SecretId=arn)


class TestRotate:
    def test_old_secret_valid_inside_grace_only(self, world):
        created = world.service.create(TENANT, "u-1", _trigger_request())
        endpoint_id = created.endpoint.endpoint_id
        world.service.on_pipeline_deployed(TENANT, "pipe-abc", ["n_hook"], active=True)
        old = created.revealed["signing"]
        rotated = world.service.rotate(TENANT, "u-1", endpoint_id, ref="signing", grace_seconds=600)
        new = rotated.revealed["signing"]
        assert new != old

        def call(secret, body):
            return (
                world.ingress()
                .handle(
                    endpoint_id=endpoint_id,
                    headers=_signed(secret, body),
                    body=body,
                    source_ip="1.1.1.1",
                )
                .status
            )

        assert call(new, b'{"ref":"1"}') == 202
        assert call(old, b'{"ref":"2"}') == 202
        world.now[0] += 601
        assert call(old, b'{"ref":"3"}') == 401

    def test_grace_bounds(self, world):
        created = world.service.create(TENANT, "u-1", _trigger_request())
        with pytest.raises(ManagementError):
            world.service.rotate(
                TENANT, "u-1", created.endpoint.endpoint_id, ref="signing", grace_seconds=10
            )


class TestTestConsoleAndReplay:
    def test_console_reports_verifiers_and_mapping_without_publishing(self, world):
        created = world.service.create(TENANT, "u-1", _trigger_request())
        body = b'{"ref":"dev"}'
        result = world.service.test(
            TENANT,
            created.endpoint.endpoint_id,
            headers=_signed(created.revealed["signing"], body),
            body=body,
            source_ip="1.1.1.1",
        )
        assert result["auth"]["ok"]
        assert result["mapping"]["fields"] == {"ref": "dev"}
        assert result["mapping"]["envelope"]["origin"]["kind"] == "webhook"
        assert world.published == []

    def test_replay_republishes_with_new_ids(self, world):
        created = world.service.create(TENANT, "u-1", _trigger_request())
        endpoint_id = created.endpoint.endpoint_id
        world.service.on_pipeline_deployed(TENANT, "pipe-abc", ["n_hook"], active=True)
        body = b'{"ref":"r"}'
        first = world.ingress().handle(
            endpoint_id=endpoint_id,
            headers=_signed(created.revealed["signing"], body),
            body=body,
            source_ip="1.1.1.1",
        )
        replay = world.service.replay(TENANT, "u-1", endpoint_id, first.body["deliveryId"])
        assert replay["deliveryId"] != first.body["deliveryId"]
        assert replay["executionId"] != first.body["executionId"]
        assert world.published[-1]["replay_of"] == first.body["deliveryId"]
        assert world.published[-1]["fields"] == {"ref": "r"}
        # The replay is a delivery of its own in the log, pointing back at the original.
        items, _ = world.service.deliveries(TENANT, endpoint_id, limit=10, cursor=None)
        logged = {i["deliveryId"]: i for i in items if i["type"] == "delivery"}
        assert logged[replay["deliveryId"]]["replayOf"] == first.body["deliveryId"]
        assert logged[replay["deliveryId"]]["executionId"] == replay["executionId"]
        assert logged[replay["deliveryId"]]["status"] == "accepted"
        # ...and its run's fate can be recorded like any other.
        assert world.ledger.mark_run(
            tenant_id=TENANT, execution_id=replay["executionId"], run_status="started", reason=""
        )


class TestSettings:
    def test_tenant_cannot_exceed_platform(self, world):
        with pytest.raises(ManagementError):
            world.service.put_settings(
                TENANT, "u", TenantWebhookSettings(allow_url_secret_auth=True)
            )
        with pytest.raises(ManagementError):
            world.service.put_settings(
                TENANT, "u", TenantWebhookSettings(allowed_verifiers=frozenset({"made-up"}))
            )
        with pytest.raises(ManagementError):
            world.service.put_settings(
                TENANT, "u", TenantWebhookSettings(default_ip_allowlist=["not-a-cidr"])
            )
        saved = world.service.put_settings(
            TENANT, "u", TenantWebhookSettings(require_signature=True)
        )
        assert world.service.get_settings(TENANT) == saved


class TestTwelveLabsProviderEndpoint:
    """A TwelveLabs account webhook end to end: provided secret, TL-Signature, dedupe."""

    SECRET = "tl-dashboard-secret-0123456789"

    def _sign(self, body: bytes, ts: int) -> dict[str, str]:
        sig = hmac.new(self.SECRET.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
        return {"Content-Type": "application/json", "TL-Signature": f"t={ts},v1={sig}"}

    def test_notification_is_correlated_and_retries_dedupe(self, world):
        created = world.service.create(
            TENANT,
            "u-1",
            CreateEndpoint(
                kind=EndpointKind.PROVIDER,
                target=EndpointTarget(integration_id="int-tl"),
                auth=AuthPolicy(
                    verifiers=[VerifierSpec(type="twelvelabs", config={"secretRef": "signing"})]
                ),
                secrets=[SecretSpec(ref="signing", value=self.SECRET)],
                mapping=EndpointMapping(params={"job_id": "data.custom_id", "event_type": "type"}),
            ),
        )
        assert created.endpoint.status is EndpointStatus.ACTIVE  # providers need no deploy
        assert created.revealed == {}  # a provided secret is never echoed back
        body = json.dumps(
            {
                "id": "whe_7b86d081884c4d659a2feaa0c55ad013",
                "type": "analyze.task.ready",
                "data": {"id": "64f8", "custom_id": "job-123", "status": "ready"},
            }
        ).encode()
        endpoint_id = created.endpoint.endpoint_id

        first = world.ingress().handle(
            endpoint_id=endpoint_id,
            headers=self._sign(body, world.now[0]),
            body=body,
            source_ip="1.1.1.1",
        )
        assert first.status == 202, first.code
        detail = world.published[-1]
        assert detail["kind"] == "provider"
        assert detail["integration_id"] == "int-tl"
        assert detail["fields"] == {"job_id": "job-123", "event_type": "analyze.task.ready"}
        assert detail["sender_delivery_id"] == "whe_7b86d081884c4d659a2feaa0c55ad013"
        assert "envelope" not in detail

        # TwelveLabs re-signs each retry with a new timestamp; the body id dedupes it.
        world.now[0] += 2
        retry = world.ingress().handle(
            endpoint_id=endpoint_id,
            headers=self._sign(body, world.now[0]),
            body=body,
            source_ip="1.1.1.1",
        )
        assert retry.status == 202 and retry.code == "duplicate"
        assert retry.body["deliveryId"] == first.body["deliveryId"]
        assert len(world.published) == 1


class TestCallbackEndpoints:
    def _callback(self, world, **kw):
        from webhooks.domain.management import CreateCallback

        return world.service.create_callback(
            TENANT,
            "svc:pipeline-node",
            CreateCallback(
                event_source="media-lake.nodes",
                job_id="exec-1-step",
                expires_in_seconds=kw.pop("ttl", 600),
                **kw,
            ),
        )

    def test_single_use_url_resumes_once_and_retries_get_the_same_answer(self, world):
        created = self._callback(world)
        endpoint = created.endpoint
        assert endpoint.kind is EndpointKind.CALLBACK and endpoint.single_use
        body = b'{"status":"completed","output":{"answer":42}}'
        headers = {"Content-Type": "application/json"}

        first = world.ingress().handle(
            endpoint_id=endpoint.endpoint_id, headers=headers, body=body, source_ip="1.1.1.1"
        )
        # The tenant's URL-only setting is off, yet the callback is accepted: its
        # policy is system-assigned and the single-use id is the capability.
        assert first.status == 202, first.code
        detail = world.published[-1]
        assert detail["kind"] == "callback"
        assert (detail["event_source"], detail["job_id"]) == ("media-lake.nodes", "exec-1-step")
        assert detail["fields"] == {"status": "completed", "output": {"answer": 42}}

        retry = world.ingress().handle(
            endpoint_id=endpoint.endpoint_id, headers=headers, body=body, source_ip="1.1.1.1"
        )
        different = world.ingress().handle(
            endpoint_id=endpoint.endpoint_id,
            headers=headers,
            body=b'{"status":"failed"}',
            source_ip="1.1.1.1",
        )
        assert retry.body == first.body and different.body == first.body
        assert len(world.published) == 1

    def test_expires_with_the_job(self, world):
        endpoint = self._callback(world, ttl=60).endpoint
        world.now[0] += 61
        response = world.ingress().handle(
            endpoint_id=endpoint.endpoint_id,
            headers={"Content-Type": "application/json"},
            body=b"{}",
            source_ip="1.1.1.1",
        )
        assert response.status == 404 and response.code == "endpoint_expired"
        # The view says so too, so a UI never shows an expired endpoint as accepting.
        from webhooks.domain.management import endpoint_view

        assert endpoint_view(endpoint, "https://h", now=world.now[0])["expired"] is True
        assert endpoint_view(endpoint, "https://h", now=world.now[0] - 120)["expired"] is False

    def test_signed_callback_requires_the_signature(self, world):
        from shared_utilities.webhooks import sign_standard_webhook

        created = self._callback(world, signed=True)
        secret = created.revealed["signing"]
        endpoint_id = created.endpoint.endpoint_id
        body = b'{"status":"completed"}'
        unsigned = world.ingress().handle(
            endpoint_id=endpoint_id,
            headers={"Content-Type": "application/json"},
            body=body,
            source_ip="1.1.1.1",
        )
        assert unsigned.status == 401
        signed = world.ingress().handle(
            endpoint_id=endpoint_id,
            headers={
                "Content-Type": "application/json",
                "webhook-id": "msg_1",
                "webhook-timestamp": str(world.now[0]),
                "webhook-signature": sign_standard_webhook(secret, "msg_1", world.now[0], body),
            },
            body=body,
            source_ip="1.1.1.1",
        )
        assert signed.status == 202, signed.code

    def test_fal_verified_callback_for_a_models_job(self, world):
        from webhooks.domain.management import CreateCallback

        created = world.service.create_callback(
            TENANT,
            "svc:models-api",
            CreateCallback.model_validate(
                {
                    "eventSource": "media-lake.models",
                    "jobId": "job-1",
                    "expiresInSeconds": 3600,
                    "providerVerifier": "fal",
                    "expectedUserId": "fal-user-1",
                }
            ),
        )
        endpoint = created.endpoint
        assert created.revealed == {}
        assert [(v.type, dict(v.config)) for v in endpoint.auth.verifiers] == [
            ("fal", {"expectedUserId": "fal-user-1"})
        ]
        # Without fal's signature headers the URL alone is not enough.
        unsigned = world.ingress().handle(
            endpoint_id=endpoint.endpoint_id,
            headers={"Content-Type": "application/json"},
            body=b'{"status":"OK"}',
            source_ip="1.1.1.1",
        )
        assert unsigned.status == 401
        assert world.published == []

    def test_signed_and_provider_verifier_are_exclusive(self, world):
        from pydantic import ValidationError

        from webhooks.domain.management import CreateCallback

        with pytest.raises(ValidationError):
            CreateCallback(
                event_source="media-lake.models",
                job_id="j",
                expires_in_seconds=60,
                signed=True,
                provider_verifier="fal",
            )

    def test_audioshake_callback_is_url_only_and_reads_only_the_task_id(self, world):
        from webhooks.domain.management import CreateCallback

        created = world.service.create_callback(
            TENANT,
            "svc:models-api",
            CreateCallback.model_validate(
                {
                    "eventSource": "media-lake.models",
                    "jobId": "job-1",
                    "expiresInSeconds": 3600,
                    "provider": "audioshake",
                }
            ),
        )
        endpoint = created.endpoint
        # AudioShake signs nothing: the unguessable single-use id is the capability.
        assert [v.type for v in endpoint.auth.verifiers] == ["url_secret"]
        assert created.revealed == {}
        assert endpoint.mapping.params == {"request_id": "id"}

        # The full Task object, POSTed when its first target finishes.
        link = "https://cdn.audioshake.ai/t/vocals.wav?X-Amz-Signature=bearer"
        task = {
            "id": "task-123",
            "createdAt": "2026-10-14T00:00:00Z",
            "completedAt": None,
            "targets": [
                {
                    "id": "tgt-1",
                    "model": "vocals",
                    "status": "completed",
                    "output": [{"name": "vocals", "format": "wav", "link": link}],
                },
                {"id": "tgt-2", "model": "drums", "status": "processing", "output": []},
            ],
        }
        headers = {"Content-Type": "application/json"}
        first = world.ingress().handle(
            endpoint_id=endpoint.endpoint_id,
            headers=headers,
            body=json.dumps(task).encode(),
            source_ip="1.1.1.1",
        )
        assert first.status == 202, first.code
        detail = world.published[-1]
        assert (detail["event_source"], detail["job_id"]) == ("media-lake.models", "job-1")
        # The task id is the request id the wake worker compares; the output links,
        # bearer credentials to tenant media, never ride the event.
        assert detail["fields"] == {"request_id": "task-123"}
        assert "cdn.audioshake.ai" not in json.dumps(detail)
        assert "sender_delivery_id" not in detail

        # AudioShake delivers again when the next target finishes: the original answer,
        # and nothing published — the worker's own poll collects that target.
        task["targets"][1]["status"] = "completed"
        second = world.ingress().handle(
            endpoint_id=endpoint.endpoint_id,
            headers=headers,
            body=json.dumps(task).encode(),
            source_ip="1.1.1.1",
        )
        assert second.status == 202 and second.code == "duplicate"
        assert second.body == first.body
        assert len(world.published) == 1

    @pytest.mark.parametrize("scheme", [{"signed": True}, {"provider_verifier": "fal"}])
    def test_audioshake_callback_takes_no_signature_scheme(self, world, scheme):
        # Either scheme would refuse every delivery: AudioShake's webhooks are unsigned.
        from pydantic import ValidationError

        from webhooks.domain.management import CreateCallback

        with pytest.raises(ValidationError):
            CreateCallback(
                event_source="media-lake.models",
                job_id="j",
                expires_in_seconds=60,
                provider="audioshake",
                **scheme,
            )

    def test_other_callbacks_keep_the_fal_and_higgsfield_fields(self, world):
        endpoint = self._callback(world).endpoint
        assert endpoint.mapping.params == {
            "status": "status",
            "output": "output",
            "error": "error",
            "request_id": "request_id",
        }

    def test_only_custom_node_completions(self, world):
        from webhooks.domain.management import CreateCallback

        with pytest.raises(ManagementError) as exc:
            world.service.create_callback(
                TENANT,
                "svc",
                CreateCallback(event_source="aws.mediaconvert", job_id="j", expires_in_seconds=60),
            )
        assert exc.value.code == "event_source_not_allowed"
