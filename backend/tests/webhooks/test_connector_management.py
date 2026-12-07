"""Connector endpoints in management: service-only create/update/delete, generic refusals.

Real DynamoDB / Secrets Manager adapters (moto). Design.
"""

from __future__ import annotations

import boto3
import pytest

from shared_utilities.webhooks.verifiers import AuthPolicy, VerifierSpec
from tests.webhooks import connector_fixtures as fx
from tests.webhooks.fakes import FakeQueue
from tests.webhooks.test_management import TENANT, World, _trigger_request
from webhooks.domain.ingress import IngressService
from webhooks.domain.management import (
    ConnectorEndpointRules,
    CreateConnectorEndpoint,
    CreateEndpoint,
    ManagementError,
    SecretSpec,
    UpdateConnectorEndpoint,
    UpdateEndpoint,
)
from webhooks.domain.models import (
    EndpointKind,
    EndpointStatus,
    EndpointTarget,
    TenantWebhookSettings,
)
from webhooks.infra.aws_adapters import SecretsManagerReader
from webhooks.infra.repositories import DynamoEndpointStore, DynamoRateLimiter, TtlCache

from .conftest import TABLE

CONNECTOR = "c0ffee12-3456-4789-abcd-ef0123456789"
RULES = ConnectorEndpointRules(
    resource_prefix="ml2", environment="dev", region="us-east-1", account_id="123456789012"
)
QUEUE = RULES.queue_url(CONNECTOR)
KEY = "k" * 64


class ConnectorWorld(World):
    def __init__(self) -> None:
        super().__init__()
        self.service._connector_rules = RULES
        self.sm = boto3.client("secretsmanager", region_name="us-east-1")
        self.secret_arn = self.key_secret(TENANT, CONNECTOR)
        self.queue = FakeQueue()

    def key_secret(self, tenant: str, connector: str) -> str:
        name = f"ml2-dev/{tenant}/connector/{connector}/webhook-key"
        return self.sm.create_secret(Name=name, SecretString='{"value": "' + KEY + '"}')["ARN"]

    def request(self, **overrides) -> CreateConnectorEndpoint:
        values = {"connectorId": CONNECTOR, "queueUrl": QUEUE, "secretArn": self.secret_arn}
        values.update(overrides)
        return CreateConnectorEndpoint.model_validate(values)

    def create(self, **overrides):
        return self.service.create_connector_endpoint(
            TENANT, "connectors-service", self.request(**overrides)
        )

    def connector_ingress(self) -> IngressService:
        from datetime import UTC, datetime

        return IngressService(
            endpoints=DynamoEndpointStore(TABLE, cache=TtlCache(0, 0)),
            settings=self.settings,
            secrets=SecretsManagerReader(self.sm),
            ledger=self.ledger,
            bodies=self.bodies,
            publisher=self.published,
            rate_limiter=DynamoRateLimiter(TABLE),
            platform=self.platform,
            clock=lambda: datetime.fromtimestamp(self.now[0], UTC),
            queue_sender=self.queue,
        )

    def deliver(self, endpoint_id: str, key: str = KEY):
        return self.connector_ingress().handle(
            endpoint_id=endpoint_id,
            headers={"Content-Type": "application/json", "x-api-key": key},
            body=fx.delivery("flows/segments_added"),
            source_ip="198.51.100.1",
        )


@pytest.fixture
def cw(moto_env):
    return ConnectorWorld()


# ------------------------------------------------------------------------------ create


def test_create_assigns_the_system_policy_and_limits(cw):
    created = cw.create()
    endpoint = created.endpoint
    assert not created.existing and not created.revealed
    assert endpoint.kind is EndpointKind.CONNECTOR
    assert endpoint.status is EndpointStatus.ACTIVE
    assert endpoint.target == EndpointTarget(connector_id=CONNECTOR, queue_url=QUEUE)
    (spec,) = endpoint.auth.verifiers
    assert (spec.type, spec.config) == (
        "bearer",
        {"secretRef": "tams-key", "header": "x-api-key", "scheme": ""},
    )
    (secret,) = endpoint.secrets
    assert secret.grace_in_secret and secret.secret_arn == cw.secret_arn
    assert (endpoint.rate_per_second, endpoint.max_body_bytes) == (200, 65_536)
    assert cw.audit[-1][0] == "WebhookEndpointCreated"


def test_create_is_idempotent_per_connector(cw):
    first = cw.create().endpoint
    again = cw.create()
    assert again.existing and again.endpoint.endpoint_id == first.endpoint_id
    cw.service.delete_connector_endpoint(TENANT, "connectors-service", first.endpoint_id)
    assert cw.create().endpoint.endpoint_id != first.endpoint_id


def test_create_validates_the_queue_url(cw):
    for queue in (
        QUEUE.replace("c0ffee12", "deadbeef"),
        QUEUE.replace("123456789012", "999999999999"),
        QUEUE.replace("ml2-dev", "ml2-prod"),
        QUEUE.replace("-hooks.fifo", ".fifo"),
    ):
        with pytest.raises(ManagementError) as exc:
            cw.create(queueUrl=queue)
        assert (exc.value.status, exc.value.code) == (422, "target_invalid")


def test_create_refuses_another_tenants_or_connectors_secret(cw):
    for arn in (
        cw.key_secret("tenant-b", CONNECTOR),
        cw.key_secret(TENANT, "deadbeef-3456-4789-abcd-ef0123456789"),
        cw.secret_arn.replace("webhook-key", "webhook-keyx"),
    ):
        with pytest.raises(ManagementError) as exc:
            cw.create(secretArn=arn)
        assert (exc.value.status, exc.value.code) == (422, "secret_invalid")


def test_create_without_rules_is_unavailable(cw):
    cw.service._connector_rules = None
    with pytest.raises(ManagementError) as exc:
        cw.create()
    assert exc.value.status == 503


def test_a_tenant_at_max_endpoints_still_gets_a_connector_endpoint(cw):
    cw.settings.put(TENANT, TenantWebhookSettings(max_endpoints=1))
    cw.service.create(TENANT, "u-1", _trigger_request())
    cw.create()
    assert cw.endpoints.count_for_tenant(TENANT) == 1
    with pytest.raises(ManagementError) as exc:
        cw.service.create(TENANT, "u-1", _trigger_request(instance="n_other"))
    assert exc.value.code == "endpoint_limit"


def test_the_tenants_default_ip_allowlist_reaches_no_connector_policy(cw):
    cw.service.put_settings(
        TENANT, "admin", TenantWebhookSettings(default_ip_allowlist=["203.0.113.0/24"])
    )
    endpoint = cw.create().endpoint
    assert [v.type for v in endpoint.auth.verifiers] == ["bearer"]
    stored = cw.endpoints.get_for_tenant(TENANT, endpoint.endpoint_id)
    assert all(v.type != "ip_allowlist" for v in stored.auth.verifiers)


def test_an_explicit_ip_allowlist_adds_the_verifier(cw):
    endpoint = cw.create(ipAllowlist=["203.0.113.0/24"]).endpoint
    assert [v.type for v in endpoint.auth.verifiers] == ["bearer", "ip_allowlist"]
    with pytest.raises(ManagementError) as exc:
        cw.service.update_connector_endpoint(
            TENANT,
            "connectors-service",
            endpoint.endpoint_id,
            UpdateConnectorEndpoint(ipAllowlist=["not-a-cidr"]),
        )
    assert exc.value.code == "cidr_invalid"
    cleared = cw.service.update_connector_endpoint(
        TENANT, "connectors-service", endpoint.endpoint_id, UpdateConnectorEndpoint(ipAllowlist=[])
    ).endpoint
    assert [v.type for v in cleared.auth.verifiers] == ["bearer"]


# -------------------------------------------------------------- end to end over moto


def test_a_created_endpoint_accepts_the_key_and_pauses_and_revokes(cw):
    endpoint = cw.create().endpoint
    assert cw.deliver(endpoint.endpoint_id).status == 202
    assert cw.deliver(endpoint.endpoint_id, key="x" * 64).status == 401
    (sent,) = cw.queue.sent
    assert sent["queue_url"] == QUEUE and sent["group_id"] == CONNECTOR

    cw.service.update_connector_endpoint(
        TENANT, "connectors-service", endpoint.endpoint_id, UpdateConnectorEndpoint(status="paused")
    )
    assert cw.deliver(endpoint.endpoint_id).status == 503

    cw.service.delete_connector_endpoint(TENANT, "connectors-service", endpoint.endpoint_id)
    assert cw.deliver(endpoint.endpoint_id).status == 404
    # The key secret is the connector's resource: revoking the endpoint leaves it.
    assert cw.sm.describe_secret(SecretId=cw.secret_arn).get("DeletedDate") is None


def test_the_connector_routes_do_not_touch_other_kinds(cw):
    trigger = cw.service.create(TENANT, "u-1", _trigger_request()).endpoint
    for call in (
        lambda: cw.service.update_connector_endpoint(
            TENANT, "s", trigger.endpoint_id, UpdateConnectorEndpoint(status="paused")
        ),
        lambda: cw.service.delete_connector_endpoint(TENANT, "s", trigger.endpoint_id),
    ):
        with pytest.raises(ManagementError) as exc:
            call()
        assert exc.value.status == 404


# --------------------------------------------------------------- generic refusals


@pytest.mark.parametrize("kind", [EndpointKind.CONNECTOR, EndpointKind.CALLBACK])
def test_the_generic_create_refuses_reserved_kinds(cw, kind):
    with pytest.raises(ManagementError) as exc:
        cw.service.create(
            TENANT,
            "u-1",
            CreateEndpoint(
                kind=kind,
                target=EndpointTarget(connector_id=CONNECTOR, event_source="x", job_id="j"),
                auth=AuthPolicy(verifiers=[VerifierSpec(type="bearer", config={"secretRef": "k"})]),
                secrets=[SecretSpec(ref="k", generate="bearer")],
            ),
        )
    assert (exc.value.status, exc.value.code) == (422, "kind_reserved")


def test_the_generic_create_refuses_a_queue_url(cw):
    request = _trigger_request()
    request = request.model_copy(
        update={"target": request.target.model_copy(update={"queue_url": QUEUE})}
    )
    with pytest.raises(ManagementError) as exc:
        cw.service.create(TENANT, "u-1", request)
    assert (exc.value.status, exc.value.code) == (422, "target_invalid")


def test_the_generic_routes_refuse_a_connector_endpoint(cw):
    endpoint_id = cw.create().endpoint.endpoint_id
    calls = [
        lambda: cw.service.update(TENANT, "u-1", endpoint_id, UpdateEndpoint(status="disabled")),
        lambda: cw.service.rotate(TENANT, "u-1", endpoint_id, ref="tams-key", grace_seconds=600),
        lambda: cw.service.revoke(TENANT, "u-1", endpoint_id),
        lambda: cw.service.test(
            TENANT, endpoint_id, headers={}, body=b"{}", source_ip="198.51.100.1"
        ),
    ]
    for call in calls:
        with pytest.raises(ManagementError) as exc:
            call()
        assert (exc.value.status, exc.value.code) == (409, "endpoint_managed_by_connector")
    # Still readable and listed, so an administrator can see it exists.
    assert cw.service.get(TENANT, endpoint_id).kind is EndpointKind.CONNECTOR
    items, _ = cw.service.list(TENANT)
    assert endpoint_id in {e.endpoint_id for e in items}
