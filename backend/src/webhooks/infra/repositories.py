"""DynamoDB adapters for the webhooks table: endpoints, settings, deliveries, rate.

One table, keyed only through ``shared_utilities.tenant_keys``. Every key but the
routing record is tenant-partitioned. Reads on the ingress hot path are cached in
process memory with short TTLs: revocation, disablement and settings
changes take effect within ``ENDPOINT_CACHE_SECONDS``.
"""

from __future__ import annotations

import contextlib
import secrets
import time
from collections.abc import Callable
from dataclasses import asdict
from decimal import Decimal
from typing import Any

import boto3
from botocore.exceptions import ClientError

from shared_utilities.tenant_keys import (
    WEBHOOK_DELIVERY_PREFIX,
    WEBHOOK_ENDPOINT_PREFIX,
    WEBHOOK_REJECTION_PREFIX,
    webhook_connector_gsi1_keys,
    webhook_delivery_keys,
    webhook_endpoint_keys,
    webhook_execution_keys,
    webhook_log_gsi2_keys,
    webhook_pipeline_gsi1_keys,
    webhook_rejection_keys,
    webhook_route_keys,
    webhook_settings_keys,
)

try:  # package import (tests) vs Lambda-flat (domain layer at runtime)
    from webhooks.domain.ingress import LedgerEntry
    from webhooks.domain.models import Endpoint, TenantWebhookSettings
except ImportError:  # pragma: no cover - Lambda runtime
    from domain.ingress import LedgerEntry
    from domain.models import Endpoint, TenantWebhookSettings

__all__ = [
    "DynamoDeliveryLedger",
    "DynamoEndpointStore",
    "DynamoRateLimiter",
    "DynamoSettingsStore",
    "TtlCache",
]

ENDPOINT_CACHE_SECONDS = 60
NEGATIVE_CACHE_SECONDS = 30
SETTINGS_CACHE_SECONDS = 60
REJECTION_TTL_SECONDS = 3 * 86400

_MISSING = object()


class TtlCache:
    """A tiny per-process cache with separate positive and negative TTLs."""

    def __init__(
        self, ttl: float, negative_ttl: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._ttl = ttl
        self._negative_ttl = negative_ttl
        self._clock = clock
        self._items: dict[str, tuple[float, Any]] = {}

    def get(self, key: str) -> Any:
        hit = self._items.get(key)
        if hit is None or hit[0] < self._clock():
            return _MISSING
        return hit[1]

    def put(self, key: str, value: Any) -> None:
        ttl = self._ttl if value is not None else self._negative_ttl
        self._items[key] = (self._clock() + ttl, value)
        if len(self._items) > 10_000:  # bound memory on a long-lived container
            self._items.clear()


def _plain(value: Any) -> Any:
    """DynamoDB Decimals back to int/float for pydantic."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


class _Table:
    def __init__(self, table_name: str, resource: Any | None = None) -> None:
        self._name = table_name
        self._resource = resource
        self._table = None

    @property
    def table(self) -> Any:
        if self._table is None:
            resource = self._resource or boto3.resource("dynamodb")
            self._table = resource.Table(self._name)
        return self._table


class DynamoEndpointStore(_Table):
    def __init__(self, table_name: str, resource: Any | None = None, cache: TtlCache | None = None):
        super().__init__(table_name, resource)
        self._cache = cache or TtlCache(ENDPOINT_CACHE_SECONDS, NEGATIVE_CACHE_SECONDS)

    def get(self, endpoint_id: str) -> Endpoint | None:
        cached = self._cache.get(endpoint_id)
        if cached is not _MISSING:
            return cached
        pk, sk = webhook_route_keys(endpoint_id)
        route = self.table.get_item(Key={"PK": pk, "SK": sk}).get("Item")
        endpoint = None
        if route and route.get("tenant_id"):
            pk, sk = webhook_endpoint_keys(route["tenant_id"], endpoint_id)
            item = self.table.get_item(Key={"PK": pk, "SK": sk}, ConsistentRead=False).get("Item")
            if item:
                record = _plain(item.get("record") or {})
                # The record's own tenant must agree with the route — a mismatch is a
                # corrupted or forged route and is treated as unknown.
                if record.get("tenant_id") == route["tenant_id"]:
                    endpoint = Endpoint.from_item(record)
        self._cache.put(endpoint_id, endpoint)
        return endpoint

    def get_for_tenant(self, tenant_id: str, endpoint_id: str) -> Endpoint | None:
        """Tenant-scoped read for the management API. Uncached and consistent."""
        pk, sk = webhook_endpoint_keys(tenant_id, endpoint_id)
        item = self.table.get_item(Key={"PK": pk, "SK": sk}, ConsistentRead=True).get("Item")
        if not item:
            return None
        record = _plain(item.get("record") or {})
        return Endpoint.from_item(record) if record.get("tenant_id") == tenant_id else None

    def list_for_tenant(
        self, tenant_id: str, *, kind: str | None, limit: int, cursor: str | None
    ) -> tuple[list[Endpoint], str | None]:
        pk, _ = webhook_endpoint_keys(tenant_id, "x")
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :sk)",
            "ExpressionAttributeValues": {":pk": pk, ":sk": WEBHOOK_ENDPOINT_PREFIX},
            "Limit": max(1, min(limit, 100)),
        }
        if kind:
            kwargs["FilterExpression"] = "kind = :kind"
            kwargs["ExpressionAttributeValues"][":kind"] = kind
        if cursor:
            kwargs["ExclusiveStartKey"] = {"PK": pk, "SK": f"{WEBHOOK_ENDPOINT_PREFIX}{cursor}"}
        response = self.table.query(**kwargs)
        items = [Endpoint.from_item(_plain(i["record"])) for i in response.get("Items", [])]
        last = response.get("LastEvaluatedKey")
        next_cursor = last["SK"].removeprefix(WEBHOOK_ENDPOINT_PREFIX) if last else None
        return items, next_cursor

    def by_pipeline(self, tenant_id: str, pipeline_id: str) -> list[Endpoint]:
        gsi_pk, _ = webhook_pipeline_gsi1_keys(tenant_id, pipeline_id, "x")
        items: list[Endpoint] = []
        kwargs: dict[str, Any] = {
            "IndexName": "GSI1",
            "KeyConditionExpression": "GSI1PK = :pk",
            "ExpressionAttributeValues": {":pk": gsi_pk},
        }
        while True:
            response = self.table.query(**kwargs)
            for item in response.get("Items", []):
                record = _plain(item.get("record") or {})
                if record.get("tenant_id") == tenant_id:
                    items.append(Endpoint.from_item(record))
            last = response.get("LastEvaluatedKey")
            if not last:
                return items
            kwargs["ExclusiveStartKey"] = last

    def by_connector(self, tenant_id: str, connector_id: str) -> list[Endpoint]:
        """Every endpoint (revoked ones included) of one connector, paged to the end."""
        gsi_pk, _ = webhook_connector_gsi1_keys(tenant_id, connector_id, "x")
        items: list[Endpoint] = []
        kwargs: dict[str, Any] = {
            "IndexName": "GSI1",
            "KeyConditionExpression": "GSI1PK = :pk",
            "ExpressionAttributeValues": {":pk": gsi_pk},
        }
        while True:
            response = self.table.query(**kwargs)
            for item in response.get("Items", []):
                record = _plain(item.get("record") or {})
                if (
                    record.get("tenant_id") == tenant_id
                    and (record.get("target") or {}).get("connector_id") == connector_id
                ):
                    items.append(Endpoint.from_item(record))
            last = response.get("LastEvaluatedKey")
            if not last:
                return items
            kwargs["ExclusiveStartKey"] = last

    def count_for_tenant(self, tenant_id: str) -> int:
        """Non-revoked endpoints that count toward the tenant's ``max_endpoints``.

        Connector endpoints are platform plumbing and neither consume nor are blocked by
        the tenant's quota.
        """
        pk, _ = webhook_endpoint_keys(tenant_id, "x")
        total = 0
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :sk)",
            "FilterExpression": "#s <> :revoked AND #k <> :connector",
            "ExpressionAttributeNames": {"#s": "status", "#k": "kind"},
            "ExpressionAttributeValues": {
                ":pk": pk,
                ":sk": WEBHOOK_ENDPOINT_PREFIX,
                ":revoked": "revoked",
                ":connector": "connector",
            },
            "Select": "COUNT",
        }
        while True:
            response = self.table.query(**kwargs)
            total += int(response.get("Count", 0))
            last = response.get("LastEvaluatedKey")
            if not last:
                return total
            kwargs["ExclusiveStartKey"] = last

    def put(self, endpoint: Endpoint) -> None:
        """Write the route and the record. The route, once written, never changes tenant."""
        route_pk, route_sk = webhook_route_keys(endpoint.endpoint_id)
        pk, sk = webhook_endpoint_keys(endpoint.tenant_id, endpoint.endpoint_id)
        record_item: dict[str, Any] = {
            "PK": pk,
            "SK": sk,
            "tenant_id": endpoint.tenant_id,
            "kind": endpoint.kind.value,
            "status": endpoint.status.value,
            "record": endpoint.to_item(),
        }
        if endpoint.target.pipeline_id:
            gsi_pk, gsi_sk = webhook_pipeline_gsi1_keys(
                endpoint.tenant_id, endpoint.target.pipeline_id, endpoint.endpoint_id
            )
            record_item["GSI1PK"] = gsi_pk
            record_item["GSI1SK"] = gsi_sk
        elif endpoint.kind.value == "connector" and endpoint.target.connector_id:
            gsi_pk, gsi_sk = webhook_connector_gsi1_keys(
                endpoint.tenant_id, endpoint.target.connector_id, endpoint.endpoint_id
            )
            record_item["GSI1PK"] = gsi_pk
            record_item["GSI1SK"] = gsi_sk
        client = self.table.meta.client
        client.transact_write_items(
            TransactItems=[
                {
                    "Put": {
                        "TableName": self._name,
                        "Item": {"PK": route_pk, "SK": route_sk, "tenant_id": endpoint.tenant_id},
                        "ConditionExpression": "attribute_not_exists(PK) OR tenant_id = :t",
                        "ExpressionAttributeValues": {":t": endpoint.tenant_id},
                    }
                },
                {"Put": {"TableName": self._name, "Item": record_item}},
            ]
        )
        self._cache.put(endpoint.endpoint_id, endpoint)


class DynamoSettingsStore(_Table):
    def __init__(self, table_name: str, resource: Any | None = None, cache: TtlCache | None = None):
        super().__init__(table_name, resource)
        self._cache = cache or TtlCache(SETTINGS_CACHE_SECONDS, SETTINGS_CACHE_SECONDS)

    def tenant(self, tenant_id: str) -> TenantWebhookSettings:
        cached = self._cache.get(tenant_id)
        if cached is not _MISSING and cached is not None:
            return cached
        pk, sk = webhook_settings_keys(tenant_id)
        item = self.table.get_item(Key={"PK": pk, "SK": sk}).get("Item")
        settings = TenantWebhookSettings.model_validate(_plain((item or {}).get("settings") or {}))
        self._cache.put(tenant_id, settings)
        return settings

    def put(self, tenant_id: str, settings: TenantWebhookSettings) -> None:
        pk, sk = webhook_settings_keys(tenant_id)
        self.table.put_item(
            Item={
                "PK": pk,
                "SK": sk,
                "tenant_id": tenant_id,
                "settings": settings.model_dump(mode="json"),
            }
        )
        self._cache.put(tenant_id, settings)


class DynamoDeliveryLedger(_Table):
    def __init__(self, table_name: str, resource: Any | None = None) -> None:
        super().__init__(table_name, resource)

    def claim(
        self, *, tenant_id: str, endpoint_id: str, key: str, entry: LedgerEntry, ttl_at: int
    ) -> LedgerEntry | None:
        pk, sk = webhook_delivery_keys(tenant_id, endpoint_id, key)
        gsi_pk, gsi_sk = webhook_log_gsi2_keys(tenant_id, endpoint_id, entry.claimed_at, sk)
        item = {
            "PK": pk,
            "SK": sk,
            "GSI2PK": gsi_pk,
            "GSI2SK": gsi_sk,
            "tenant_id": tenant_id,
            "ttl": ttl_at,
            **asdict(entry),
        }
        item = {k: v for k, v in item.items() if v is not None}
        try:
            self.table.put_item(Item=item, ConditionExpression="attribute_not_exists(PK)")
            return None
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
        existing = self.table.get_item(Key={"PK": pk, "SK": sk}, ConsistentRead=True).get("Item")
        if not existing:  # expired between the two calls; claim again
            return self.claim(
                tenant_id=tenant_id, endpoint_id=endpoint_id, key=key, entry=entry, ttl_at=ttl_at
            )
        return LedgerEntry(
            delivery_id=existing["delivery_id"],
            status=existing["status"],
            claimed_at=int(existing["claimed_at"]),
            execution_id=existing.get("execution_id"),
        )

    def take_over(
        self, *, tenant_id: str, endpoint_id: str, key: str, expected_claimed_at: int, now: int
    ) -> bool:
        pk, sk = webhook_delivery_keys(tenant_id, endpoint_id, key)
        try:
            self.table.update_item(
                Key={"PK": pk, "SK": sk},
                UpdateExpression="SET #s = :pending, claimed_at = :now",
                ConditionExpression="claimed_at = :expected AND #s <> :accepted",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":pending": "pending",
                    ":now": now,
                    ":expected": expected_claimed_at,
                    ":accepted": "accepted",
                },
            )
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def finish(
        self, *, tenant_id: str, endpoint_id: str, key: str, status: str, detail: dict[str, Any]
    ) -> None:
        pk, sk = webhook_delivery_keys(tenant_id, endpoint_id, key)
        clean = {k: v for k, v in detail.items() if v is not None}
        self.table.update_item(
            Key={"PK": pk, "SK": sk},
            UpdateExpression="SET #s = :s, outcome = :d, finished_at = :t",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":s": status, ":d": clean, ":t": int(time.time())},
        )
        execution_id = clean.get("execution_id")
        if status == "accepted" and execution_id:
            # Lets the run's later fate (ExecutionStarted / TriggerRejected) find this
            # delivery. Best-effort: the delivery is accepted either way.
            xpk, xsk = webhook_execution_keys(tenant_id, str(execution_id))
            with contextlib.suppress(ClientError):
                self.table.put_item(
                    Item={
                        "PK": xpk,
                        "SK": xsk,
                        "tenant_id": tenant_id,
                        "endpoint_id": endpoint_id,
                        "delivery_pk": pk,
                        "delivery_sk": sk,
                        "ttl": int(time.time()) + 90 * 86400,
                    }
                )

    def record_replay(
        self,
        *,
        tenant_id: str,
        endpoint_id: str,
        delivery_id: str,
        execution_id: str | None,
        replay_of: str,
        body: Any,
        now: int,
        ttl_at: int,
    ) -> None:
        """A replay is its own accepted delivery, keyed so it can never collide with
        a sender's dedupe key (the ``replay:`` prefix is not a hash)."""
        key = f"replay:{delivery_id}"
        entry = LedgerEntry(
            delivery_id=delivery_id, status="pending", claimed_at=now, execution_id=execution_id
        )
        if self.claim(
            tenant_id=tenant_id, endpoint_id=endpoint_id, key=key, entry=entry, ttl_at=ttl_at
        ):
            return  # same replay id written twice; nothing to add
        self.finish(
            tenant_id=tenant_id,
            endpoint_id=endpoint_id,
            key=key,
            status="accepted",
            detail={
                "execution_id": execution_id,
                "body_key": getattr(body, "key", None),
                "body_bucket": getattr(body, "bucket", None),
                "body_sha256": getattr(body, "sha256", None),
                "replay_of": replay_of,
            },
        )

    def mark_run(self, *, tenant_id: str, execution_id: str, run_status: str, reason: str) -> bool:
        """Record what happened to the run a delivery asked for. False if unknown."""
        xpk, xsk = webhook_execution_keys(tenant_id, execution_id)
        pointer = self.table.get_item(Key={"PK": xpk, "SK": xsk}).get("Item")
        if not pointer or pointer.get("tenant_id") != tenant_id:
            return False
        try:
            self.table.update_item(
                Key={"PK": pointer["delivery_pk"], "SK": pointer["delivery_sk"]},
                UpdateExpression="SET run_status = :s, run_reason = :r",
                # Never downgrade a started run to rejected on an out-of-order event.
                ConditionExpression="attribute_not_exists(run_status) OR run_status <> :started",
                ExpressionAttributeValues={":s": run_status, ":r": reason, ":started": "started"},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
        return True

    def record_rejection(
        self, *, tenant_id: str, endpoint_id: str, code: str, status: int, now: int
    ) -> None:
        """Best-effort: a logging failure must never change the response."""
        pk, sk = webhook_rejection_keys(tenant_id, endpoint_id, f"{now}#{secrets.token_hex(4)}")
        gsi_pk, gsi_sk = webhook_log_gsi2_keys(tenant_id, endpoint_id, now, sk)
        with contextlib.suppress(ClientError):
            self.table.put_item(
                Item={
                    "PK": pk,
                    "SK": sk,
                    "GSI2PK": gsi_pk,
                    "GSI2SK": gsi_sk,
                    "tenant_id": tenant_id,
                    "code": code,
                    "http_status": status,
                    "at": now,
                    "ttl": now + REJECTION_TTL_SECONDS,
                }
            )

    def list(
        self, tenant_id: str, endpoint_id: str, *, limit: int, cursor: str | None
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Newest first: deliveries and refusals of one endpoint."""
        gsi_pk, _ = webhook_log_gsi2_keys(tenant_id, endpoint_id, 0, "")
        kwargs: dict[str, Any] = {
            "IndexName": "GSI2",
            "KeyConditionExpression": "GSI2PK = :pk",
            "ExpressionAttributeValues": {":pk": gsi_pk},
            "ScanIndexForward": False,
            "Limit": max(1, min(limit, 100)),
        }
        if cursor:
            start = _decode_cursor(cursor)
            # A cursor from another endpoint (or tenant) names a different partition.
            # DynamoDB refuses it with a ValidationException, which surfaced as a 500;
            # refuse it here instead, as the client error it is.
            if start.get("GSI2PK") != gsi_pk:
                raise ValueError("invalid cursor")
            kwargs["ExclusiveStartKey"] = start
        response = self.table.query(**kwargs)
        items = [
            _log_view(_plain(i))
            for i in response.get("Items", [])
            if i.get("tenant_id") == tenant_id
        ]
        last = response.get("LastEvaluatedKey")
        return items, _encode_cursor(last) if last else None

    def find(self, tenant_id: str, endpoint_id: str, delivery_id: str) -> dict[str, Any] | None:
        pk, _ = webhook_delivery_keys(tenant_id, endpoint_id, "x")
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :sk)",
            "FilterExpression": "delivery_id = :d",
            "ExpressionAttributeValues": {
                ":pk": pk,
                ":sk": WEBHOOK_DELIVERY_PREFIX,
                ":d": delivery_id,
            },
        }
        while True:
            response = self.table.query(**kwargs)
            for item in response.get("Items", []):
                if item.get("tenant_id") == tenant_id:
                    return _log_view(_plain(item))
            last = response.get("LastEvaluatedKey")
            if not last:
                return None
            kwargs["ExclusiveStartKey"] = last


def _encode_cursor(key: dict[str, Any]) -> str:
    import base64  # noqa: PLC0415
    import json  # noqa: PLC0415

    return base64.urlsafe_b64encode(json.dumps(key, default=str).encode()).decode()


def _decode_cursor(cursor: str) -> dict[str, Any]:
    import base64  # noqa: PLC0415
    import json  # noqa: PLC0415

    try:
        key = json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except ValueError as exc:
        raise ValueError("invalid cursor") from exc
    if not isinstance(key, dict) or set(key) - {"PK", "SK", "GSI2PK", "GSI2SK"}:
        raise ValueError("invalid cursor")
    return key


def _log_view(item: dict[str, Any]) -> dict[str, Any]:
    """API shape of a ledger item. Never includes the body itself."""
    if str(item.get("SK", "")).startswith(WEBHOOK_REJECTION_PREFIX):
        return {
            "type": "rejection",
            "at": item.get("at"),
            "httpStatus": item.get("http_status"),
            "code": item.get("code"),
        }
    outcome = item.get("outcome") or {}
    return {
        "type": "delivery",
        "deliveryId": item.get("delivery_id"),
        "status": item.get("status"),
        "at": item.get("claimed_at"),
        "finishedAt": item.get("finished_at"),
        "executionId": item.get("execution_id"),
        "runStatus": item.get("run_status"),
        "runReason": item.get("run_reason"),
        "code": outcome.get("code"),
        "verifiers": outcome.get("verifiers"),
        "senderDeliveryId": outcome.get("sender_delivery_id"),
        "bodyKey": outcome.get("body_key"),
        "bodyBucket": outcome.get("body_bucket"),
        "bodySha256": outcome.get("body_sha256"),
        "replayOf": outcome.get("replay_of"),
    }


class DynamoRateLimiter(_Table):
    """Fixed one-second windows, one counter item per key per second.

    Fails OPEN on a DynamoDB error: the API stage throttle and WAF rate rule still bound
    traffic, and refusing every webhook because the counter table hiccupped would turn
    a metering problem into an outage for every sender.
    """

    def allow(self, *, key: str, limit_per_second: int, now: int) -> bool:
        try:
            response = self.table.update_item(
                Key={"PK": f"WHRATE#{key}", "SK": str(now)},
                UpdateExpression="ADD hits :one SET #ttl = if_not_exists(#ttl, :ttl)",
                ExpressionAttributeNames={"#ttl": "ttl"},
                ExpressionAttributeValues={":one": 1, ":ttl": now + 120},
                ReturnValues="UPDATED_NEW",
            )
        except ClientError:
            return True
        return int(response["Attributes"]["hits"]) <= limit_per_second
