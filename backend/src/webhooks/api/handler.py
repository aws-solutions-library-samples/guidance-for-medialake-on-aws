"""Webhooks management API Lambda — ``/webhooks`` on the shared, authorized REST API.

Environment:
    WEBHOOKS_TABLE, WEBHOOKS_BODY_BUCKET, EVENT_BUS_NAME, WEBHOOKS_PLATFORM,
    WEBHOOKS_BASE_URL (public base of the hooks API, e.g. https://hooks.example.com),
    RESOURCE_PREFIX, ENVIRONMENT (secret naming),
    AWS_REGION, AWS_ACCOUNT_ID (what a connector endpoint's queue URL and key ARN must be)
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import api_middleware, publish_event, register_exception_handlers
from shared_utilities.health_route import dynamo_table_check, register_health_route

try:  # package import (tests) vs Lambda-flat (runtime)
    from webhooks.api.routes import register_routes
    from webhooks.domain.events import EVENT_SOURCE
    from webhooks.domain.management import ConnectorEndpointRules, ManagementService
    from webhooks.domain.models import PlatformWebhookLimits
    from webhooks.infra.aws_adapters import EventBridgePublisher, S3BodyStore, SecretsManagerReader
    from webhooks.infra.repositories import (
        DynamoDeliveryLedger,
        DynamoEndpointStore,
        DynamoSettingsStore,
        TtlCache,
    )
    from webhooks.infra.secret_store import SecretStore
except ImportError:  # pragma: no cover - Lambda runtime
    from domain.events import EVENT_SOURCE
    from domain.management import ConnectorEndpointRules, ManagementService
    from domain.models import PlatformWebhookLimits
    from infra.aws_adapters import EventBridgePublisher, S3BodyStore, SecretsManagerReader
    from infra.repositories import (
        DynamoDeliveryLedger,
        DynamoEndpointStore,
        DynamoSettingsStore,
        TtlCache,
    )
    from infra.secret_store import SecretStore
    from routes import register_routes

logger = Logger()
tracer = Tracer()
metrics = Metrics()

app = APIGatewayRestResolver(enable_validation=False)
register_exception_handlers(app)
register_health_route(
    app,
    domain="webhooks",
    checks=(dynamo_table_check("webhooks-table", table_env="WEBHOOKS_TABLE"),),
)


@dataclass
class WebhookChange:
    """Audit / domain event for endpoint and settings changes (never carries secrets)."""

    detail_type: str
    tenant_id: str = ""
    endpoint_id: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    source: str = EVENT_SOURCE


def _audit(detail_type: str, detail: dict[str, Any]) -> None:
    publish_event(
        WebhookChange(
            detail_type=detail_type,
            tenant_id=str(detail.get("tenant_id", "")),
            endpoint_id=str(detail.get("endpoint_id", "")),
            payload={k: v for k, v in detail.items() if k not in ("tenant_id", "endpoint_id")},
        )
    )


_service: ManagementService | None = None


def _connector_rules() -> ConnectorEndpointRules | None:
    """``None`` (connector endpoints refused) unless every naming input is configured."""
    values = {
        "resource_prefix": os.environ.get("RESOURCE_PREFIX", ""),
        "environment": os.environ.get("ENVIRONMENT", ""),
        "region": os.environ.get("AWS_REGION", ""),
        "account_id": os.environ.get("AWS_ACCOUNT_ID", ""),
    }
    return ConnectorEndpointRules(**values) if all(values.values()) else None


def _get_service() -> ManagementService:
    global _service
    if _service is None:
        table = os.environ["WEBHOOKS_TABLE"]
        bodies = S3BodyStore(os.environ["WEBHOOKS_BODY_BUCKET"])
        # No positive caching on the management side: reads must see their own writes.
        endpoints = DynamoEndpointStore(table, cache=TtlCache(0, 0))
        _service = ManagementService(
            endpoints=endpoints,
            settings=DynamoSettingsStore(table, cache=TtlCache(0, 0)),
            secret_writer=SecretStore(table_name=table),
            secret_reader=SecretsManagerReader(),
            deliveries=DynamoDeliveryLedger(table),
            bodies=bodies,
            publisher=EventBridgePublisher(os.environ["EVENT_BUS_NAME"]),
            platform=PlatformWebhookLimits.model_validate_json(
                os.environ.get("WEBHOOKS_PLATFORM") or "{}"
            ),
            audit=_audit,
            connector_rules=_connector_rules(),
        )
    return _service


def _base_url() -> str:
    return os.environ.get("WEBHOOKS_BASE_URL", "")


register_routes(app, _get_service, _base_url)


@api_middleware(logger, tracer, metrics, log_event=False)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """``log_event=False``: create/rotate bodies carry provided secret values."""
    return app.resolve(event, context)
