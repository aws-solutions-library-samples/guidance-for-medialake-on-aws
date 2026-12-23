"""Ingress — turn one inbound HTTP request into at most one ``WebhookReceived``.

Pure orchestration over ports; the Lambda handler wires AWS adapters in. The order of
checks is deliberate:

1. endpoint id shape, then lookup        → 404 unknown / revoked / expired
2. platform + tenant enabled, status     → 503 (Retry-After when paused or inactive; a
                                           paused connector endpoint still answers its
                                           sender's verified subscription check)
3. body size                             → 413
4. rate limits                           → 429 (before any secret is read)
5. policy permitted, then verified       → 401
6. mapping                               → 422
7. dedupe claim                          → 202 with the ORIGINAL ids on a repeat
8. claim-check body, publish             → 500 on publish failure (sender retries)
9. 202 {deliveryId, executionId?}

The tenant is taken from the endpoint record and nothing else.

A ``connector`` endpoint (webhook-triggered ingest on a connector's source) branches after
step 5 (the design notes): its tenant
settings are not read (``enabled``, ``rate_per_*`` and the policy limits apply to
user-configured endpoints, not to platform plumbing), its rate buckets are its own
(``E#{endpoint}`` and ``TC#{tenant}``, never ``T#{tenant}``), its body cap is the record's,
and once the sender's key or signature is verified it sends one hint to the connector's
FIFO queue named in the record — no ledger claim, no S3 copy, no ``PutEvents`` — and
answers ``202`` only after ``SendMessage`` succeeded. Nothing is enqueued without a
verified key. What "verified" and "a hint" mean is the record's connector profile
(``connector_profiles``): the ingress holds no sender-specific rule.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from shared_utilities.webhooks.verifiers import (
    InboundRequest,
    SecretMaterial,
    evaluate_policy,
)

from . import ids
from .connector_notification import NotificationInvalid
from .connector_profiles import ConnectorProfile, profile_for
from .events import build_webhook_received
from .mapping import MappingError, apply_mapping
from .models import (
    BodyRef,
    Endpoint,
    EndpointKind,
    EndpointSecret,
    EndpointStatus,
    PlatformWebhookLimits,
    TenantWebhookSettings,
)
from .policy_rules import PolicyNotPermitted, check_policy_permitted

__all__ = [
    "BodyStore",
    "DeliveryLedger",
    "EndpointStore",
    "IngressResponse",
    "IngressService",
    "LedgerEntry",
    "Publisher",
    "QueueSender",
    "RateLimiter",
    "SecretReader",
    "SettingsStore",
]

#: A claim older than this with no outcome is treated as abandoned (the Lambda that
#: took it died between claim and publish) and the next attempt takes it over.
CLAIM_TAKEOVER_SECONDS = 30
RETRY_AFTER_SECONDS = 60


# ---------------------------------------------------------------------------
# Ports
# ---------------------------------------------------------------------------


class EndpointStore(Protocol):
    def get(self, endpoint_id: str) -> Endpoint | None: ...


class SettingsStore(Protocol):
    def tenant(self, tenant_id: str) -> TenantWebhookSettings: ...


class SecretReader(Protocol):
    def material(self, secret: EndpointSecret, now: int) -> SecretMaterial: ...


@dataclass
class LedgerEntry:
    delivery_id: str
    status: str  # pending | accepted | failed
    claimed_at: int
    execution_id: str | None = None


class DeliveryLedger(Protocol):
    def claim(
        self, *, tenant_id: str, endpoint_id: str, key: str, entry: LedgerEntry, ttl_at: int
    ) -> LedgerEntry | None:
        """Conditionally create ``entry``. Return ``None`` if created, else the existing one."""

    def take_over(
        self, *, tenant_id: str, endpoint_id: str, key: str, expected_claimed_at: int, now: int
    ) -> bool:
        """Re-claim an abandoned/failed entry. ``False`` if someone else took it first."""

    def finish(
        self, *, tenant_id: str, endpoint_id: str, key: str, status: str, detail: dict[str, Any]
    ) -> None: ...

    def record_rejection(
        self, *, tenant_id: str, endpoint_id: str, code: str, status: int, now: int
    ) -> None: ...


class BodyStore(Protocol):
    def put(
        self,
        *,
        tenant_id: str,
        endpoint_id: str,
        delivery_id: str,
        body: bytes,
        content_type: str,
        received: datetime,
    ) -> BodyRef: ...


class Publisher(Protocol):
    def publish(self, detail: dict[str, Any]) -> None: ...


class RateLimiter(Protocol):
    def allow(self, *, key: str, limit_per_second: int, now: int) -> bool: ...


class QueueSender(Protocol):
    def send(
        self, *, queue_url: str, body: str, group_id: str, deduplication_id: str, tenant_id: str
    ) -> None:
        """``SendMessage`` to a FIFO queue, stamped with the tenant. Raises on any failure."""


# ---------------------------------------------------------------------------
# Response
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class IngressResponse:
    status: int
    body: dict[str, Any]
    headers: dict[str, str] = field(default_factory=dict)
    #: Stable reason for logs/metrics; never more detailed than the body's ``error``.
    code: str = "ok"
    tenant_id: str | None = None
    endpoint_id: str | None = None
    #: Connector endpoints: the connector from the record (metrics dimension).
    connector_id: str | None = None
    #: Our own failure's class (an AWS error code), for the log line only.
    error_detail: str | None = None

    def to_api_gateway(self) -> dict[str, Any]:
        return {
            "statusCode": self.status,
            "headers": {
                "Content-Type": "application/json",
                "Cache-Control": "no-store",
                **self.headers,
            },
            "body": json.dumps(self.body),
        }


def _error(
    status: int, code: str, *, headers: dict[str, str] | None = None, **ctx
) -> IngressResponse:
    # The body names the class of failure only. 404 and every refusal before
    # verification say nothing that distinguishes one endpoint from another.
    public = {
        404: "not_found",
        401: "unauthorized",
        413: "payload_too_large",
        429: "rate_limited",
        503: "unavailable",
        422: "unprocessable",
        500: "internal_error",
    }[status]
    return IngressResponse(
        status=status, body={"error": public}, headers=headers or {}, code=code, **ctx
    )


def _aws_error_class(exc: Exception) -> str:
    """``Type`` or ``Type:Code`` for the log line; never the error's message text."""
    detail = type(exc).__name__
    code = getattr(exc, "code", None)
    if code is None:
        code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code")
    return f"{detail}:{code}" if code else detail


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class IngressService:
    def __init__(
        self,
        *,
        endpoints: EndpointStore,
        settings: SettingsStore,
        secrets: SecretReader,
        ledger: DeliveryLedger,
        bodies: BodyStore,
        publisher: Publisher,
        rate_limiter: RateLimiter,
        platform: PlatformWebhookLimits,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        verify: Callable[..., Any] = evaluate_policy,
        queue_sender: QueueSender | None = None,
    ) -> None:
        self._endpoints = endpoints
        self._settings = settings
        self._secrets = secrets
        self._ledger = ledger
        self._bodies = bodies
        self._publisher = publisher
        self._rate = rate_limiter
        self._platform = platform
        self._clock = clock
        self._verify = verify
        self._queue = queue_sender

    def handle(
        self,
        *,
        endpoint_id: str,
        headers: dict[str, str],
        body: bytes,
        source_ip: str,
    ) -> IngressResponse:
        received = self._clock()
        now = int(received.timestamp())

        if not ids.is_endpoint_id(endpoint_id):
            return _error(404, "endpoint_id_malformed")
        endpoint = self._endpoints.get(endpoint_id)
        if endpoint is None or endpoint.status is EndpointStatus.REVOKED:
            return _error(404, "endpoint_unknown")
        if endpoint.expires_at is not None and endpoint.expires_at <= now:
            return _error(404, "endpoint_expired")
        connector = endpoint.kind is EndpointKind.CONNECTOR
        ctx: dict[str, Any] = {"tenant_id": endpoint.tenant_id, "endpoint_id": endpoint.endpoint_id}
        if connector:
            ctx["connector_id"] = endpoint.target.connector_id

        # A connector endpoint is platform plumbing the tenant administrator never
        # configures: the tenant's ``enabled`` switch, rate overrides and policy limits
        # are not read for it, so turning webhooks off for unrelated
        # reasons cannot start a store-side error/repair loop.
        tenant = None if connector else self._settings.tenant(endpoint.tenant_id)
        if not self._platform.enabled or (tenant is not None and not tenant.enabled):
            return _error(503, "webhooks_disabled", **ctx)
        if endpoint.status in (EndpointStatus.INACTIVE, EndpointStatus.PAUSED):
            if connector:
                # A connector that waits for its setup has a paused endpoint, and the
                # sender's subscription check arrives while the customer deploys their
                # side: unanswered, that deployment fails and the setup can never pass.
                # A verified check is answered; nothing else is, and nothing is queued.
                answer = self._paused_handshake(endpoint, headers, body, source_ip, now, ctx)
                if answer is not None:
                    return answer
            return _error(
                503,
                f"endpoint_{endpoint.status.value}",
                headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
                **ctx,
            )
        if endpoint.status is EndpointStatus.DISABLED:
            return _error(503, "endpoint_disabled", **ctx)

        # Before parsing the body or reading any secret.
        if len(body) > self._body_cap(endpoint):
            return self._reject(413, "body_too_large", endpoint, now)

        if tenant is None:
            buckets = self._connector_buckets(endpoint)
        else:
            buckets = (
                (
                    f"T#{endpoint.tenant_id}",
                    tenant.rate_per_tenant_rps or self._platform.default_rate_per_tenant_rps,
                ),
                (
                    f"E#{endpoint.endpoint_id}",
                    endpoint.rate_per_second
                    or tenant.rate_per_endpoint_rps
                    or self._platform.default_rate_per_endpoint_rps,
                ),
            )
        for key, limit in buckets:
            if not self._rate.allow(key=key, limit_per_second=limit, now=now):
                return _error(429, "rate_limited", headers={"Retry-After": "1"}, **ctx)

        # --- authenticate -----------------------------------------------------------
        # A callback's and a connector's policy is system-assigned (the single-use URL,
        # or the store's header key), so the tenant's limits on user-chosen policies do
        # not apply.
        if tenant is not None and endpoint.kind is not EndpointKind.CALLBACK:
            try:
                check_policy_permitted(endpoint.auth, self._platform, tenant)
            except PolicyNotPermitted as exc:
                return self._reject(401, exc.code, endpoint, now)

        request = InboundRequest(
            headers=headers, body=body, source_ip=source_ip, now=now, endpoint_id=endpoint_id
        )

        secret_errors: list[Exception] = []

        def resolve(ref: str) -> SecretMaterial:
            secret = endpoint.secret(ref)
            if secret is None:
                raise KeyError(ref)
            try:
                return self._secrets.material(secret, now)
            except KeyError:
                raise
            except Exception as exc:
                secret_errors.append(exc)
                raise

        if connector:
            profile = profile_for(endpoint.connector_profile)
            if profile is not None and not _context_complete(profile, endpoint):
                # The policy was built from values the record does not have: no delivery
                # can be proved, so none is looked at.
                return self._reject(401, "profile_context_missing", endpoint, now)

        verdict = self._verify(endpoint.auth, request, resolve)
        if connector and secret_errors:
            # ``evaluate_policy`` turns any verifier exception into a 401. For a
            # connector the store marks its webhook ``error`` at once on a 401 but
            # retries a 500, so a secret that could not be READ (AccessDenied, a
            # throttle) is our failure: answer 500 and enqueue nothing. It is
            # returned rather than raised so the handler still logs it and emits
            # ``WebhookDeliveries{Outcome=failed}`` for the connector (a secret
            # policy that denies the ingress role is detected that way).
            return _error(
                500,
                "secret_unreadable",
                error_detail=_aws_error_class(secret_errors[0]),
                **ctx,
            )
        if not verdict.ok:
            return self._reject(401, verdict.code, endpoint, now)
        if connector:
            return self._connector(endpoint, request, verdict, received, now, ctx)
        assert tenant is not None

        # --- map ----------------------------------------------------------------------
        content_type = request.header("content-type") or "application/octet-stream"
        try:
            mapped = apply_mapping(endpoint.mapping, body, content_type)
        except MappingError as exc:
            return self._reject(422, exc.code, endpoint, now)

        # --- dedupe -------------------------------------------------------------------
        body_sha256 = hashlib.sha256(body).hexdigest()
        # A single-use endpoint has exactly one delivery: every request collides on one
        # key, so a retry gets the original answer and a second, different request is a
        # duplicate rather than a second completion.
        key = (
            ids.SINGLE_USE_DEDUPE_KEY
            if endpoint.single_use
            else ids.dedupe_key(
                idempotency_key=(request.header("idempotency-key") or "").strip() or None,
                sender_delivery_id=verdict.delivery_id,
                body_sha256=body_sha256,
            )
        )
        execution_name = (
            ids.execution_name(endpoint.target.pipeline_id, endpoint.endpoint_id, key)
            if endpoint.kind is EndpointKind.TRIGGER and endpoint.target.pipeline_id
            else None
        )
        entry = LedgerEntry(
            delivery_id=ids.new_delivery_id(),
            status="pending",
            claimed_at=now,
            execution_id=execution_name,
        )
        retention = tenant.delivery_retention_days or self._platform.delivery_retention_days
        existing = self._ledger.claim(
            tenant_id=endpoint.tenant_id,
            endpoint_id=endpoint.endpoint_id,
            key=key,
            entry=entry,
            ttl_at=now + retention * 86400,
        )
        if existing is not None:
            in_flight = existing.status == "pending" and (
                now - existing.claimed_at < CLAIM_TAKEOVER_SECONDS
            )
            if existing.status == "accepted" or in_flight:
                return self._accepted(existing, ctx, code="duplicate")
            # Abandoned or previously failed: retry under the ORIGINAL ids, so the
            # caller and any started run agree on one delivery.
            if not self._ledger.take_over(
                tenant_id=endpoint.tenant_id,
                endpoint_id=endpoint.endpoint_id,
                key=key,
                expected_claimed_at=existing.claimed_at,
                now=now,
            ):
                return self._accepted(existing, ctx, code="duplicate")
            entry = LedgerEntry(
                delivery_id=existing.delivery_id,
                status="pending",
                claimed_at=now,
                execution_id=existing.execution_id,
            )

        # --- claim-check + publish ------------------------------------------------------
        try:
            body_ref = self._bodies.put(
                tenant_id=endpoint.tenant_id,
                endpoint_id=endpoint.endpoint_id,
                delivery_id=entry.delivery_id,
                body=body,
                content_type=content_type,
                received=received,
            )
            detail = build_webhook_received(
                endpoint=endpoint,
                delivery_id=entry.delivery_id,
                received_at=received.isoformat(),
                mapped=mapped,
                body=body_ref,
                sender_delivery_id=verdict.delivery_id,
                sender_principal=verdict.principal,
                execution_name=entry.execution_id,
            )
            self._publisher.publish(detail)
        except Exception:
            self._ledger.finish(
                tenant_id=endpoint.tenant_id,
                endpoint_id=endpoint.endpoint_id,
                key=key,
                status="failed",
                detail={"code": "publish_failed"},
            )
            return _error(500, "publish_failed", **ctx)

        self._ledger.finish(
            tenant_id=endpoint.tenant_id,
            endpoint_id=endpoint.endpoint_id,
            key=key,
            status="accepted",
            detail={
                "execution_id": entry.execution_id,
                "body_key": body_ref.key,
                "body_bucket": body_ref.bucket,
                "body_sha256": body_ref.sha256,
                "verifiers": [r.verifier for r in verdict.results],
                "sender_delivery_id": verdict.delivery_id,
            },
        )
        return self._accepted(entry, ctx)

    # -----------------------------------------------------------------------------------

    def _body_cap(self, endpoint: Endpoint) -> int:
        default = (
            self._platform.connector_max_body_bytes
            if endpoint.kind is EndpointKind.CONNECTOR
            else self._platform.max_body_bytes
        )
        return min(endpoint.max_body_bytes or default, self._platform.max_body_bytes)

    def _connector_buckets(self, endpoint: Endpoint) -> tuple[tuple[str, int], ...]:
        """A connector endpoint's rate buckets: its tenant's connector bucket and its own."""
        return (
            (f"TC#{endpoint.tenant_id}", self._platform.connector_rate_per_tenant_rps),
            (
                f"E#{endpoint.endpoint_id}",
                endpoint.rate_per_second or self._platform.connector_rate_per_endpoint_rps,
            ),
        )

    def _paused_handshake(
        self,
        endpoint: Endpoint,
        headers: dict[str, str],
        body: bytes,
        source_ip: str,
        now: int,
        ctx: dict[str, Any],
    ) -> IngressResponse | None:
        """A paused connector endpoint's answer to its sender's subscription check.

        ``None`` for anything else, and the caller answers 503 as for every request to a
        paused endpoint. The same gates as a live delivery run first, in the same order:
        the body cap, the rate buckets, the policy and the profile's own proof. A refusal
        here is never recorded on the endpoint and never answered with its own status, so
        a paused endpoint tells a caller without the key nothing it did not tell before.
        """
        profile = profile_for(endpoint.connector_profile)
        if profile is None or profile.handshake is None:
            return None
        if len(body) > self._body_cap(endpoint):
            return None
        if not _context_complete(profile, endpoint):
            return None
        if any(endpoint.secret(secret.ref) is None for secret in profile.secrets):
            return None
        for key, limit in self._connector_buckets(endpoint):
            if not self._rate.allow(key=key, limit_per_second=limit, now=now):
                return None
        request = InboundRequest(
            headers=headers,
            body=body,
            source_ip=source_ip,
            now=now,
            endpoint_id=endpoint.endpoint_id,
        )

        def resolve(ref: str) -> SecretMaterial:
            secret = endpoint.secret(ref)
            if secret is None:
                raise KeyError(ref)
            return self._secrets.material(secret, now)

        verdict = self._verify(endpoint.auth, request, resolve)
        results = getattr(verdict, "results", ()) or ()
        if not verdict.ok or not any(
            r.ok and r.verifier == profile.proof_verifier for r in results
        ):
            return None
        try:
            answer = profile.handshake(request)
        except NotificationInvalid:
            return None
        if answer is None:
            return None
        status, answer_body = answer
        return IngressResponse(status=status, body=answer_body, code="handshake", **ctx)

    def _connector(
        self,
        endpoint: Endpoint,
        request: InboundRequest,
        verdict: Any,
        received: datetime,
        now: int,
        ctx: dict[str, Any],
    ) -> IngressResponse:
        """A verified delivery on a connector endpoint → one hint on its FIFO queue."""
        profile = profile_for(endpoint.connector_profile)
        if profile is None:
            return _error(500, "connector_profile_invalid", **ctx)
        # Fail closed twice over: the policy passed, AND the profile's own proof (the
        # sender's key or signature, as the profile names it) itself was verified. A record whose policy
        # no longer carries it, or whose secrets lost a ref the profile reads (it never
        # should: only the connectors service writes one), enqueues nothing.
        results = getattr(verdict, "results", ()) or ()
        if not any(r.ok and r.verifier == profile.proof_verifier for r in results):
            return self._reject(401, "key_not_verified", endpoint, now)
        if any(endpoint.secret(secret.ref) is None for secret in profile.secrets):
            return self._reject(401, "key_not_verified", endpoint, now)
        if not _context_complete(profile, endpoint):
            return self._reject(401, "profile_context_missing", endpoint, now)

        content_type = request.header("content-type") or ""
        if profile.handshake is not None:
            # Only here: the policy and the profile's proof have passed, so a wrong key
            # gets 401 even for a validation event. Nothing is queued for a handshake.
            try:
                answer = profile.handshake(request)
            except NotificationInvalid as exc:
                return self._reject(422, exc.code, endpoint, now)
            if answer is not None:
                status, answer_body = answer
                return IngressResponse(status=status, body=answer_body, code="handshake", **ctx)
        try:
            hint = profile.build_hint(request.body, content_type)
        except NotificationInvalid as exc:
            return self._reject(422, exc.code, endpoint, now)

        # Routing comes only from the trusted record: the queue URL and the message
        # group. A record whose queue is not this connector's hooks queue is refused.
        target = endpoint.target
        if not (target.connector_id and target.queue_url and self._queue is not None) or (
            not _is_hooks_queue_of(target.queue_url, target.connector_id)
        ):
            return _error(500, "connector_target_invalid", **ctx)

        delivery_id = ids.new_delivery_id()
        message = profile.build_message(
            endpoint=endpoint, delivery_id=delivery_id, received=received, hint=hint
        )
        # One group per connector; a profile may spread one connector over a few groups
        # (``{connectorId}:{key}``) when only the order per object matters.
        group_id = (
            target.connector_id
            if profile.group_key is None
            else f"{target.connector_id}:{profile.group_key(hint)}"
        )
        try:
            self._queue.send(
                queue_url=target.queue_url,
                body=json.dumps(message, separators=(",", ":")),
                group_id=group_id,
                tenant_id=endpoint.tenant_id,
                deduplication_id=profile.deduplication_id(
                    endpoint_id=endpoint.endpoint_id,
                    hint=hint,
                    body=request.body,
                    received=received,
                ),
            )
        except Exception as exc:
            # Logged by type and AWS error code only (never the queue's answer text).
            return _error(500, "enqueue_failed", error_detail=_aws_error_class(exc), **ctx)
        return IngressResponse(
            status=202,
            body={"deliveryId": delivery_id, "status": "accepted"},
            code="ok",
            **ctx,
        )

    def _reject(self, status: int, code: str, endpoint: Endpoint, now: int) -> IngressResponse:
        self._ledger.record_rejection(
            tenant_id=endpoint.tenant_id,
            endpoint_id=endpoint.endpoint_id,
            code=code,
            status=status,
            now=now,
        )
        connector_id = (
            endpoint.target.connector_id if endpoint.kind is EndpointKind.CONNECTOR else None
        )
        return _error(
            status,
            code,
            tenant_id=endpoint.tenant_id,
            endpoint_id=endpoint.endpoint_id,
            connector_id=connector_id,
        )

    @staticmethod
    def _accepted(entry: LedgerEntry, ctx: dict[str, Any], code: str = "ok") -> IngressResponse:
        body: dict[str, Any] = {"deliveryId": entry.delivery_id, "status": "accepted"}
        if entry.execution_id:
            body["executionId"] = entry.execution_id
        return IngressResponse(status=202, body=body, code=code, **ctx)


def _context_complete(profile: ConnectorProfile, endpoint: Endpoint) -> bool:
    """Every context field the profile's policy is built from is set on the record."""
    present = endpoint.profile_context.present()
    return all(name in present for name in profile.context_fields)


def _is_hooks_queue_of(queue_url: str, connector_id: str) -> bool:
    """``…/{prefix}-{env}-connector-{short}-hooks.fifo`` for this connector.

    The create route validated the full URL against the deployment's prefix, account
    and region; this re-check keeps a record that names another connector's queue from
    routing anywhere (the IAM glob cannot tell one connector's queue from another's).
    """
    if not queue_url.startswith("https://sqs."):
        return False
    name = queue_url.rsplit("/", 1)[-1]
    return name.endswith(f"-connector-{connector_id[:8]}-hooks.fifo")
