"""Key rotation on a connector endpoint with ingress caches out of step.

Two ingress instances share one secret but refresh their caches at different moments.
The worker's first step writes the new key and the old key's grace in ONE ``PutSecretValue``;
the second step (at least 90 s later) switches the store to the new key. Neither instance may
refuse the old key before ``previousValidUntil`` nor the new key after the second step.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

from botocore.exceptions import ClientError

from tests.webhooks import connector_fixtures as fx
from tests.webhooks.fakes import (
    FakeBodies,
    FakeEndpoints,
    FakeLedger,
    FakePublisher,
    FakeQueue,
    FakeRateLimiter,
    FakeSettings,
)
from tests.webhooks.test_connector_ingress import ARN, connector_endpoint
from webhooks.domain.ingress import IngressService
from webhooks.domain.models import EndpointSecret, PlatformWebhookLimits
from webhooks.infra.aws_adapters import SECRET_CACHE_SECONDS, SecretsManagerReader

OLD, NEW = "o" * 64, "n" * 64
T0 = 1_800_000_000
#: G at the default 5-minute reconcile interval: 90 + 2 × 300 + 1800.
GRACE = 2_490


class FakeSecretsManager:
    """AWSCURRENT / AWSPREVIOUS stages of one secret, as PutSecretValue moves them."""

    def __init__(self, document: dict) -> None:
        self.stages: dict[str, str] = {"AWSCURRENT": json.dumps(document)}
        self.reads: list[str] = []

    def put_secret_value(self, document: dict) -> None:
        self.stages["AWSPREVIOUS"] = self.stages["AWSCURRENT"]
        self.stages["AWSCURRENT"] = json.dumps(document)

    def get_secret_value(self, *, SecretId: str, VersionStage: str) -> dict:  # noqa: N803
        self.reads.append(VersionStage)
        if VersionStage not in self.stages:
            raise ClientError(
                {"Error": {"Code": "ResourceNotFoundException", "Message": "no stage"}},
                "GetSecretValue",
            )
        return {"SecretString": self.stages[VersionStage]}


class Instance:
    """One ingress execution environment with its own secret cache and clock offset."""

    def __init__(self, sm: FakeSecretsManager, clock: list[int]) -> None:
        self.endpoint = connector_endpoint()
        self.queue = FakeQueue()
        self.clock = clock
        self.service = IngressService(
            endpoints=FakeEndpoints({self.endpoint.endpoint_id: self.endpoint}),
            settings=FakeSettings(),
            secrets=SecretsManagerReader(sm, clock=lambda: float(self.clock[0])),
            ledger=FakeLedger(),
            bodies=FakeBodies(),
            publisher=FakePublisher(),
            rate_limiter=FakeRateLimiter(),
            platform=PlatformWebhookLimits(),
            clock=lambda: datetime.fromtimestamp(self.clock[0], UTC),
            queue_sender=self.queue,
        )

    def deliver(self, key: str) -> int:
        return self.service.handle(
            endpoint_id=self.endpoint.endpoint_id,
            headers={"Content-Type": "application/json", "x-api-key": key},
            body=fx.delivery("flows/segments_added"),
            source_ip="198.51.100.1",
        ).status


def test_rotation_never_refuses_the_key_the_store_is_sending():
    sm = FakeSecretsManager({"value": OLD})
    clock = [T0]
    first, second = Instance(sm, clock), Instance(sm, clock)

    # Both warm: instance 1 at T0, instance 2 37 s later, so their entries expire apart.
    assert first.deliver(OLD) == 202
    clock[0] = T0 + 37
    assert second.deliver(OLD) == 202

    write_at = T0 + 50
    switch_at = write_at + 90
    grace_end = write_at + GRACE
    rotated = False
    for t in range(T0 + 38, grace_end + 200):
        clock[0] = t
        if t == write_at:
            sm.put_secret_value({"value": NEW, "previousValidUntil": grace_end})
            rotated = True
        store_key = NEW if t >= switch_at else OLD
        for instance in (first, second):
            status = instance.deliver(store_key)
            assert status == 202, (t, store_key == NEW, instance is first)
        if rotated and t < grace_end and t >= switch_at:
            # The old key is still good everywhere until the grace ends.
            assert first.deliver(OLD) == 202 and second.deliver(OLD) == 202, t
    # After the grace the old key is refused, with nothing having had to run.
    clock[0] = grace_end + SECRET_CACHE_SECONDS + 1
    assert first.deliver(OLD) == 401
    assert second.deliver(OLD) == 401
    assert first.deliver(NEW) == 202


def test_both_stages_are_read_in_one_refresh_and_only_while_the_grace_runs():
    sm = FakeSecretsManager({"value": NEW, "previousValidUntil": T0 + 100})
    sm.stages["AWSPREVIOUS"] = json.dumps({"value": OLD})
    clock = [T0]
    reader = SecretsManagerReader(sm, clock=lambda: float(clock[0]))
    secret = EndpointSecret(ref="tams-key", secret_arn=ARN, grace_in_secret=True)

    material = reader.material(secret, T0)
    assert sm.reads == ["AWSCURRENT", "AWSPREVIOUS"]
    assert (material.current, material.previous, material.previous_valid_until) == (
        NEW,
        OLD,
        T0 + 100,
    )
    assert material.candidates(T0 + 99) == [NEW, OLD]
    assert material.candidates(T0 + 100) == [NEW]

    # Cached as one entry: no stage is read again until it expires.
    reader.material(secret, T0 + 10)
    assert len(sm.reads) == 2

    # A refresh after the grace reads AWSCURRENT only.
    clock[0] = T0 + SECRET_CACHE_SECONDS + 1
    sm.stages["AWSCURRENT"] = json.dumps({"value": NEW, "previousValidUntil": T0 + 50})
    assert reader.material(secret, T0 + 200).previous is None
    assert sm.reads[2:] == ["AWSCURRENT"]


def test_the_record_grace_is_never_used_for_a_grace_in_secret_secret():
    sm = FakeSecretsManager({"value": NEW})
    sm.stages["AWSPREVIOUS"] = json.dumps({"value": OLD})
    reader = SecretsManagerReader(sm, clock=lambda: 0.0)
    secret = EndpointSecret(
        ref="tams-key", secret_arn=ARN, grace_in_secret=True, previous_valid_until=T0 + 999
    )
    assert reader.material(secret, T0).candidates(T0) == [NEW]
