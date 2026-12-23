"""In-memory adapters for the webhooks ingress ports."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from shared_utilities.webhooks.verifiers import SecretMaterial
from webhooks.domain.ingress import LedgerEntry
from webhooks.domain.models import BodyRef, Endpoint, EndpointSecret, TenantWebhookSettings


@dataclass
class FakeEndpoints:
    items: dict[str, Endpoint] = field(default_factory=dict)

    def get(self, endpoint_id: str) -> Endpoint | None:
        return self.items.get(endpoint_id)


@dataclass
class FakeSettings:
    by_tenant: dict[str, TenantWebhookSettings] = field(default_factory=dict)

    def tenant(self, tenant_id: str) -> TenantWebhookSettings:
        return self.by_tenant.get(tenant_id, TenantWebhookSettings())


@dataclass
class FakeSecrets:
    values: dict[str, SecretMaterial] = field(default_factory=dict)
    reads: list[str] = field(default_factory=list)

    def material(self, secret: EndpointSecret, now: int) -> SecretMaterial:
        self.reads.append(secret.secret_arn)
        return self.values[secret.secret_arn]


@dataclass
class FakeLedger:
    entries: dict[tuple[str, str, str], LedgerEntry] = field(default_factory=dict)
    finished: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    rejections: list[tuple[str, int]] = field(default_factory=list)

    def claim(self, *, tenant_id, endpoint_id, key, entry, ttl_at):
        k = (tenant_id, endpoint_id, key)
        if k in self.entries:
            return self.entries[k]
        self.entries[k] = entry
        return None

    def take_over(self, *, tenant_id, endpoint_id, key, expected_claimed_at, now):
        k = (tenant_id, endpoint_id, key)
        current = self.entries.get(k)
        if current is None or current.claimed_at != expected_claimed_at:
            return False
        self.entries[k] = replace(current, status="pending", claimed_at=now)
        return True

    def finish(self, *, tenant_id, endpoint_id, key, status, detail):
        k = (tenant_id, endpoint_id, key)
        self.entries[k] = replace(self.entries[k], status=status)
        self.finished.append((status, detail))

    def record_rejection(self, *, tenant_id, endpoint_id, code, status, now):
        self.rejections.append((code, status))


@dataclass
class FakeBodies:
    puts: list[dict[str, Any]] = field(default_factory=list)

    def put(self, *, tenant_id, endpoint_id, delivery_id, body, content_type, received: datetime):
        key = f"webhooks/{tenant_id}/{endpoint_id}/{delivery_id}"
        self.puts.append({"key": key, "body": body})
        return BodyRef(
            bucket="hooks-bucket", key=key, content_type=content_type, size=len(body), sha256="x"
        )


@dataclass
class FakePublisher:
    published: list[dict[str, Any]] = field(default_factory=list)
    fail: bool = False

    def publish(self, detail: dict[str, Any]) -> None:
        if self.fail:
            raise RuntimeError("PutEvents failed")
        self.published.append(detail)


@dataclass
class FakeRateLimiter:
    limit_hits: dict[str, int] = field(default_factory=dict)
    deny: set[str] = field(default_factory=set)
    #: key → the limit it was last checked against.
    limits: dict[str, int] = field(default_factory=dict)

    def allow(self, *, key: str, limit_per_second: int, now: int) -> bool:
        self.limit_hits[key] = self.limit_hits.get(key, 0) + 1
        self.limits[key] = limit_per_second
        return not any(key.startswith(prefix) for prefix in self.deny)


@dataclass
class FakeQueue:
    """The connector hooks-queue sender. ``fail`` raises like a refused SendMessage."""

    sent: list[dict[str, Any]] = field(default_factory=list)
    fail: Exception | None = None

    def send(
        self, *, queue_url: str, body: str, group_id: str, deduplication_id: str, tenant_id: str
    ) -> None:
        if self.fail is not None:
            raise self.fail
        self.sent.append(
            {
                "queue_url": queue_url,
                "body": body,
                "group_id": group_id,
                "deduplication_id": deduplication_id,
                "tenant_id": tenant_id,
            }
        )
