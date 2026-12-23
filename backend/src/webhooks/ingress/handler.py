"""Webhooks ingress Lambda — ``POST /hooks/{endpointId}`` on the dedicated hooks API.

There is no authorizer in front of this function: authentication is the endpoint's own
auth policy, evaluated in :class:`IngressService`. Nothing here trusts a header for
tenancy; the tenant comes from the endpoint record.

Environment:
    WEBHOOKS_TABLE             endpoints, settings, deliveries, rate counters
    WEBHOOKS_BODY_BUCKET       claim-check bucket (runtime-data, webhooks/ prefix)
    WEBHOOKS_BODY_KMS_KEY_ARN  the body key, passed on every put
    EVENT_BUS_NAME             central bus WebhookReceived is published to
    WEBHOOKS_PLATFORM          JSON of PlatformWebhookLimits (from deploy config)

Connector endpoints (webhook-triggered ingest on a connector's source) send their hint to
the connector's own FIFO queue, named in the endpoint record, instead of publishing; their
``WebhookDeliveries`` and ``WebhookVerifyFailures`` are reported in the connectors'
namespace with the ``ConnectorId`` from the record. Nothing here logs a header, the body
or a key: the log line carries the status, a stable code and ids only.
"""

from __future__ import annotations

import base64
import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities.live_sources.metrics import DEFAULT_NAMESPACE, LiveSourceMetrics

try:  # package import (tests) vs Lambda-flat (domain layer at runtime)
    from webhooks.domain.ingress import IngressResponse, IngressService
    from webhooks.domain.models import PlatformWebhookLimits
    from webhooks.infra.aws_adapters import (
        EventBridgePublisher,
        S3BodyStore,
        SecretsManagerReader,
        SqsQueueSender,
    )
    from webhooks.infra.repositories import (
        DynamoDeliveryLedger,
        DynamoEndpointStore,
        DynamoRateLimiter,
        DynamoSettingsStore,
    )
except ImportError:  # pragma: no cover - Lambda runtime
    from domain.ingress import IngressResponse, IngressService
    from domain.models import PlatformWebhookLimits
    from infra.aws_adapters import (
        EventBridgePublisher,
        S3BodyStore,
        SecretsManagerReader,
        SqsQueueSender,
    )
    from infra.repositories import (
        DynamoDeliveryLedger,
        DynamoEndpointStore,
        DynamoRateLimiter,
        DynamoSettingsStore,
    )

logger = Logger(service="webhooks-ingress")
metrics = Metrics(namespace=os.environ.get("POWERTOOLS_METRICS_NAMESPACE", "MediaLake/Webhooks"))

_service: IngressService | None = None


def _get_service() -> IngressService:
    """Built once per execution environment so caches survive across invocations."""
    global _service
    if _service is None:
        table = os.environ["WEBHOOKS_TABLE"]
        _service = IngressService(
            endpoints=DynamoEndpointStore(table),
            settings=DynamoSettingsStore(table),
            secrets=SecretsManagerReader(),
            ledger=DynamoDeliveryLedger(table),
            bodies=S3BodyStore(
                os.environ["WEBHOOKS_BODY_BUCKET"],
                kms_key_id=os.environ.get("WEBHOOKS_BODY_KMS_KEY_ARN", ""),
            ),
            publisher=EventBridgePublisher(os.environ["EVENT_BUS_NAME"]),
            rate_limiter=DynamoRateLimiter(table),
            platform=PlatformWebhookLimits.model_validate_json(
                os.environ.get("WEBHOOKS_PLATFORM") or "{}"
            ),
            queue_sender=SqsQueueSender(),
        )
    return _service


def _headers(event: dict[str, Any]) -> dict[str, str]:
    """Single-value view of the request headers; repeated headers are comma-joined."""
    merged: dict[str, str] = {}
    for name, values in (event.get("multiValueHeaders") or {}).items():
        if values:
            merged[name] = ",".join(str(v) for v in values)
    for name, value in (event.get("headers") or {}).items():
        if name not in merged and value is not None:
            merged[name] = str(value)
    return merged


def _body(event: dict[str, Any]) -> bytes:
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        return base64.b64decode(raw)
    return raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)


def parse_event(event: dict[str, Any]) -> dict[str, Any]:
    """API Gateway REST proxy event → ``IngressService.handle`` keyword arguments."""
    return {
        "endpoint_id": str((event.get("pathParameters") or {}).get("endpointId") or ""),
        "headers": _headers(event),
        "body": _body(event),
        "source_ip": str(
            ((event.get("requestContext") or {}).get("identity") or {}).get("sourceIp") or ""
        ),
    }


def _observe(response: IngressResponse) -> None:
    metrics.add_dimension(name="Outcome", value=str(response.status))
    metrics.add_metric(name="WebhookRequests", unit=MetricUnit.Count, value=1)
    # 503 is a normal operational state for an endpoint that is not accepting yet
    # (inactive, paused, disabled): the sender is told to retry. Only a failure of
    # OURS — publish failed, unhandled error — is an error.
    ours = response.status >= 500 and response.status != 503
    log = logger.error if ours else logger.info
    log(
        "webhook request",
        extra={
            "http_status": response.status,
            "code": response.code,
            "tenant_id": response.tenant_id,
            "endpoint_id": response.endpoint_id,
            "delivery_id": response.body.get("deliveryId"),
            "execution_id": response.body.get("executionId"),
            "connector_id": response.connector_id,
            "error_detail": response.error_detail,
        },
    )
    if response.connector_id:
        _connector_metrics(response)


def delivery_outcome(status: int) -> str:
    """``WebhookDeliveries{Outcome}`` for a connector endpoint's answer."""
    if status == 202:
        return "accepted"
    if status >= 500 and status != 503:
        return "failed"
    return "rejected"


def _connector_metrics(response: IngressResponse) -> None:
    if response.code == "handshake":
        return  # the sender's subscription check: not a delivery
    connector = LiveSourceMetrics(str(response.connector_id), namespace=DEFAULT_NAMESPACE)
    connector.webhook_delivery(delivery_outcome(response.status))
    if response.status == 401:
        connector.webhook_verify_failure()


@metrics.log_metrics
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    try:
        response = _get_service().handle(**parse_event(event))
    except Exception:
        logger.exception("webhook ingress failed")
        return {
            "statusCode": 500,
            "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
            "body": json.dumps({"error": "internal_error"}),
        }
    _observe(response)
    return response.to_api_gateway()
