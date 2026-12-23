"""Connectors API Lambda handler.

Full CRUD + sync + version + DLQ management for connectors.

"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.exceptions import ClientError as BotoClientError
from domain import provisioning as run_state
from domain.declaration import ConnectorDeclaration, declaration_of
from domain.worker_settings import config_of
from infra import connector_outbox as _connector_outbox
from shared_utilities import (
    api_middleware,
    get_current_context,
    register_exception_handlers,
    to_camel_case_dict,
)
from shared_utilities.exceptions import ConflictError

from backlog import buffered_event_count
from events import EventPublisher, EventSources
from models import ConnectorDetail, ConnectorSummary
from provisioner import ConnectorProvisioner
from repository import ConnectorRepository

logger = Logger()
tracer = Tracer()
metrics = Metrics()
app = APIGatewayRestResolver(enable_validation=True)
register_exception_handlers(app)

from shared_utilities.health_route import (  # noqa: E402
    dynamo_table_check,
    register_health_route,
)

# Deep dependency self-test. Registered before the route modules so the
# static health path is declared ahead of any dynamic sibling route.
register_health_route(
    app,
    domain="connectors",
    checks=(dynamo_table_check("connectors-table", table_env="CONNECTORS_TABLE"),),
)


# Environment variables
CONNECTORS_TABLE = os.environ.get("CONNECTORS_TABLE", "")
VERSION_TABLE = os.environ.get("VERSION_TABLE", "")
HUMAN_REVIEW_TABLE = os.environ.get("HUMAN_REVIEW_TABLE", "")
ARTIFACT_BUCKET = os.environ.get("ARTIFACT_BUCKET", "")

repository = ConnectorRepository(
    connectors_table_name=CONNECTORS_TABLE,
    version_table_name=VERSION_TABLE,
    human_review_table_name=HUMAN_REVIEW_TABLE or None,
)
lambda_client = boto3.client("lambda")
event_publisher = EventPublisher(event_bus_name=os.environ.get("EVENT_BUS_NAME", ""))
provisioner = ConnectorProvisioner(region=os.environ.get("AWS_REGION", "us-east-1"))

# Lazy SQS client — initialised once on first use
_sqs_client: Any = None


def _get_sqs_client() -> Any:
    """Return a module-level SQS client, creating it on first call."""
    global _sqs_client
    if _sqs_client is None:
        _sqs_client = boto3.client("sqs")
    return _sqs_client


# =============================================================================
# Helpers (exported for route files)
# =============================================================================


def _parse_lambda_layers() -> list[str]:
    """Build the full list of Lambda layers for per-connector Lambdas."""

    def _is_valid_arn(arn: str) -> bool:
        return (
            bool(arn)
            and "PLACEHOLDER" not in arn
            and "000000000000" not in arn
            and arn.startswith("arn:aws:lambda:")
        )

    layers: list[str] = []
    powertools_arn = os.environ.get("POWERTOOLS_LAYER_ARN", "")
    if _is_valid_arn(powertools_arn):
        layers.append(powertools_arn)
    shared_utils_arn = os.environ.get("SHARED_UTILITIES_LAYER_ARN", "")
    if _is_valid_arn(shared_utils_arn):
        layers.append(shared_utils_arn)
    raw = os.environ.get("CONNECTOR_LAMBDA_LAYERS", "[]")
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            layers.extend(arn for arn in parsed if _is_valid_arn(arn))
    except (json.JSONDecodeError, TypeError) as e:
        logger.warning(
            "Failed to parse CONNECTOR_LAMBDA_LAYERS",
            extra={"raw_value": raw, "error": str(e)},
        )
    return layers


def _publish_event(event_type: str, tenant_id: str, user_id: str, detail: dict) -> None:
    """Publish a connector event to EventBridge (fire-and-forget)."""
    try:
        ctx = get_current_context()
        event_publisher.publish(
            source=EventSources.CONNECTORS,
            detail_type=event_type,
            tenant_id=tenant_id,
            correlation_id=ctx.request_id or "",
            performed_by=user_id,
            detail=detail,
        )
    except Exception as e:
        logger.warning("Failed to publish event", extra={"error": str(e), "event_type": event_type})


def recording(detail_type: str, performed_by: str, *, extra: dict | None = None):
    """``(record_events, entries)`` for one lifecycle event of a repository write.

    The repository calls ``record_events`` with the record after the change; the
    entries it built are what the caller publishes once the write committed.
    """
    entries: list = []
    try:
        correlation_id = get_current_context().request_id or ""
    except Exception:  # noqa: BLE001 - a worker (async provisioning) has no request
        correlation_id = ""

    def record_events(after: dict) -> list:
        entries[:] = [
            _connector_outbox.record(
                detail_type,
                after,
                performed_by=performed_by,
                correlation_id=correlation_id,
                extra=extra,
            )
        ]
        return list(entries)

    return record_events, entries


def extract_version_info(version_string: str) -> tuple[str, str, int]:
    """Extract connector type, version, and major from version string."""
    match = re.match(r"^([a-z0-9-]+)#((\d+)\.\d+\.\d+)$", version_string)
    if not match:
        raise ValueError(f"Invalid version string: {version_string}")
    return match.group(1), match.group(2), int(match.group(3))


def _camelize(value: dict | None) -> dict | None:
    """camelCase a stored (snake_case) nested platform dict (``queue_stats``) for its model."""
    return to_camel_case_dict(value) if isinstance(value, dict) else None


def _normalize_sentinel(value: str | None) -> str | None:
    """Map the ``"NONE"`` sync-lock sentinel to a real null for the wire."""
    return None if value in (None, "NONE") else value


# =============================================================================
# Declarations
# =============================================================================

#: Values a connector response carries verbatim: the settings themselves and, in the
#: detail's declaration, the generated schemas and declared defaults. Everything else
#: is camelCased by ``json_response``, so a declaration's parameters reach the client
#: in the same shape the catalog and the node API serve.
CONNECTOR_PRESERVE_KEYS = frozenset(
    {
        "config",
        "configSchema",
        "sourceConfigSchema",
        "valueSchema",
        "default",
        "defaults",
        "sourceDefaults",
    }
)

#: Catalog versions are immutable, so a version's declaration is read once per
#: container. Only versions found are kept: a miss is read again next time, because the
#: version may be published while this container is warm.
_DECLARATIONS: dict[tuple[str, str], ConnectorDeclaration] = {}


def bare_version(deployed: str | None) -> str:
    """``s3#1.0.0`` or ``1.0.0`` → ``1.0.0`` (the catalog key's version half)."""
    return str(deployed or "").split("#", 1)[-1].strip()


def declaration_for_version(connector_type: str, version: str) -> ConnectorDeclaration | None:
    """The declaration of one catalog version, or None when the catalog has no such version."""
    key = (connector_type, version)
    cached = _DECLARATIONS.get(key)
    if cached is not None:
        return cached
    entry = repository.get_version_from_catalog(connector_type, version)
    if entry is None:
        return None
    declaration = declaration_of(entry.template)
    _DECLARATIONS[key] = declaration
    return declaration


def declaration_for(item: dict) -> ConnectorDeclaration:
    """The declaration of the version a connector runs — its type's newest until it runs one."""
    connector_type = str(item.get("connector_type") or "")
    version = bare_version(item.get("deployed_version"))
    if connector_type and version:
        found = declaration_for_version(connector_type, version)
        if found is not None:
            return found
    newest = repository.get_latest_version(connector_type) if connector_type else None
    return declaration_of(newest.template) if newest is not None else ConnectorDeclaration()


def _landing_bucket_view(item: dict) -> dict[str, str] | None:
    """``{name, region?}`` of the connector's landing bucket once it exists, else ``None``."""
    name = item.get("landing_bucket_name")
    if not isinstance(name, str) or not name:
        return None
    region = item.get("landing_bucket_region")
    return {"name": name, **({"region": region} if isinstance(region, str) and region else {})}


def _source_storage_view(item: dict) -> dict[str, str] | None:
    """The record's resolved ``source_storage`` (``{provider, bucket?, account?}``)."""
    stored = item.get("source_storage")
    if not isinstance(stored, dict) or not stored.get("provider"):
        return None
    return {k: v for k, v in stored.items() if isinstance(v, str) and v}


def _summary_fields(item: dict, declaration: ConnectorDeclaration) -> dict[str, Any]:
    return {
        "connectorId": item["connector_id"],
        "name": item["name"],
        "connectorType": item.get("connector_type", ""),
        "status": item.get("status", "active"),
        "statusMessage": item.get("status_message"),
        "config": config_of(item),
        "capabilities": list(declaration.capabilities),
        "ownership": item.get("ownership") or "customer",
        "connectorRoleArn": item.get("connector_role_arn"),
        "objectCount": item.get("object_count", 0),
        "totalSize": item.get("total_size", 0),
        "deployedVersion": item.get("deployed_version"),
        "activeSyncJobId": _normalize_sentinel(item.get("active_sync_job_id")),
        "createdAt": item.get("created_at", ""),
        "updatedAt": item.get("updated_at"),
        "deploymentRegion": item.get("deployment_region"),
        "deploymentAccountId": item.get("deployment_account_id"),
        "satelliteId": item.get("satellite_id"),
        "satelliteMode": item.get("satellite_mode", False),
        "queueStats": _camelize(item.get("queue_stats")),
        "hasQueue": bool(item.get("sqs_queue_url")),
        "authorization": _camelize(item.get("authorization")),
        "provisioning": run_state.wire(item),
        "landingBucket": _landing_bucket_view(item),
        "sourceStorage": _source_storage_view(item),
        "firstCopyStartedAt": item.get("first_copy_started_at"),
    }


def _to_summary(item: dict) -> dict:
    """Convert a DynamoDB item to the connector summary wire shape.

    Serve with ``preserve_keys=CONNECTOR_PRESERVE_KEYS``: ``config`` is the user's data.
    """
    return ConnectorSummary(**_summary_fields(item, declaration_for(item))).model_dump(
        mode="json", exclude_none=True
    )


def _webhook_detail(item: dict) -> dict | None:
    """The store webhook's state for the read: the record's ``webhook``
    block, and the worker's ``WEBHOOK#`` row once the subscription is committed."""
    from domain import webhook_lifecycle  # noqa: PLC0415

    block = webhook_lifecycle.webhook_block(item)
    if not block.get("state"):
        return None
    row = None
    if block.get("state") in webhook_lifecycle.EFFECTIVE_STATES:
        try:
            row = repository.get_webhook_row(item.get("tenant_id", ""), item["connector_id"])
        except Exception as exc:  # noqa: BLE001 — the record's own state is still shown
            logger.warning(
                "Webhook row unreadable; the record's state is shown",
                extra={"connector_id": item.get("connector_id"), "error": str(exc)},
            )
    return webhook_lifecycle.read_block(item, row, datetime.now(UTC))


def _tiering_view(item: dict) -> dict:
    """The connector's storage-tiering settings with the platform defaults filled in,
    and whether the opt-in is available here."""
    from domain.tiering import availability, tiering_settings  # noqa: PLC0415

    settings = tiering_settings(item)
    available, reason = availability(item)
    return {
        "enabled": settings.enabled,
        "classes": dict(settings.classes),
        "available": available,
        "unavailableReason": reason,
    }


def _to_detail(item: dict) -> dict:
    """Convert a DynamoDB item to the connector detail wire shape.

    Serve with ``preserve_keys=CONNECTOR_PRESERVE_KEYS``.
    """
    # Best-effort: fetch ingestion backlog count when the queue URL is available.
    queue_url: str | None = item.get("sqs_queue_url")
    backlog: int | None = None
    if queue_url:
        try:
            backlog = buffered_event_count(_get_sqs_client(), queue_url)
        except Exception:  # noqa: BLE001
            backlog = None

    declaration = declaration_for(item)
    return ConnectorDetail(
        **_summary_fields(item, declaration),
        webhook=_webhook_detail(item),
        description=item.get("description"),
        configRev=int(item.get("config_rev") or 0),
        # Platform-owned version policy beside the declared settings (stored snake_case).
        versionRetention=_camelize(item.get("version_retention")),
        effectiveVersionRetention=_camelize(item.get("effective_version_retention")),
        importHistory=bool(item.get("import_history", False)),
        versionDeployedAt=item.get("version_deployed_at"),
        healthCheck=item.get("health_check"),
        createdBy=item.get("created_by", ""),
        declaration=declaration.as_wire(),
        tiering=_tiering_view(item),
        bufferedEventCount=backlog,
        hasBreaker=repository.get_breaker_state(item.get("tenant_id", ""), item["connector_id"])
        is not None,
    ).model_dump(mode="json", exclude_none=True)


# =============================================================================
# Rate Limiting Middleware
# =============================================================================


class RateLimitHeaders:
    """Rate limit constants for X-RateLimit-* response headers."""

    READ_LIMIT = 100
    WRITE_LIMIT = 20


# =============================================================================
# Idempotency Middleware
# =============================================================================


class IdempotencyMiddleware:
    """Simple idempotency check using DynamoDB conditional writes.

    Checks the ``Idempotency-Key`` (or ``X-Idempotency-Key``) header on mutating requests.
    Stores results for 24h to prevent duplicate processing.
    """

    TTL_SECONDS = 86400  # 24 hours

    def __init__(self, table_name: str) -> None:
        self._table_name = table_name
        self._table = None

    @property
    def table(self) -> Any:
        if self._table is None:
            dynamodb = boto3.resource("dynamodb")
            self._table = dynamodb.Table(self._table_name)
        return self._table

    def get_idempotency_key(self) -> str | None:
        """Extract the idempotency key, namespaced by the caller's tenant.

        The stored PK is ``IDEMPOTENCY#{tenant}#{clientKey}``. Namespacing by
        tenant prevents one tenant from replaying another tenant's key and
        reading back its cached response (the client-chosen key alone is not a
        tenant boundary).
        """
        headers = app.current_event.headers or {}
        raw = (
            headers.get("idempotency-key")
            or headers.get("Idempotency-Key")
            or headers.get("x-idempotency-key")
            or headers.get("X-Idempotency-Key")
        )
        if not raw:
            return None
        from shared_utilities import get_current_context

        tenant_id = get_current_context().tenant_id or "unknown"
        return f"{tenant_id}#{raw}"

    def check_and_store(self, key: str, response_data: dict | None) -> dict | None:
        """Check idempotency key. Returns None if new, cached dict if duplicate."""
        ttl = int(time.time()) + self.TTL_SECONDS
        try:
            self.table.put_item(
                Item={
                    "PK": f"IDEMPOTENCY#{key}",
                    "SK": "RESULT",
                    "response": json.dumps(response_data) if response_data else "",
                    "ttl": ttl,
                    "created_at": datetime.now(UTC).isoformat(),
                    "status": "COMPLETED" if response_data else "IN_PROGRESS",
                },
                ConditionExpression="attribute_not_exists(PK)",
            )
            return None
        except BotoClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                try:
                    result = self.table.get_item(
                        Key={"PK": f"IDEMPOTENCY#{key}", "SK": "RESULT"},
                        ConsistentRead=True,
                    )
                    item = result.get("Item", {})
                    cached = item.get("response")
                    if cached and item.get("status") == "COMPLETED":
                        return json.loads(cached)
                    if item.get("status") == "IN_PROGRESS":
                        raise ConflictError(
                            "A request with this idempotency key is still in progress"
                        )
                    raise ConflictError("The idempotency key is already reserved")
                except ConflictError:
                    raise
                except Exception as read_error:
                    logger.error(
                        "Failed to read an existing idempotency reservation",
                        extra={"error": str(read_error)},
                    )
                    raise
            raise

    def store_response(self, key: str, response_data: dict) -> None:
        """Store the actual response for a previously reserved idempotency key."""
        try:
            self.table.update_item(
                Key={"PK": f"IDEMPOTENCY#{key}", "SK": "RESULT"},
                UpdateExpression="SET #r = :resp, #s = :status",
                ExpressionAttributeNames={"#r": "response", "#s": "status"},
                ExpressionAttributeValues={
                    ":resp": json.dumps(response_data),
                    ":status": "COMPLETED",
                },
            )
        except Exception as e:
            logger.warning("Failed to store idempotency response", extra={"error": str(e)})


# Initialize idempotency middleware (uses connectors table for storage)
idempotency = IdempotencyMiddleware(CONNECTORS_TABLE) if CONNECTORS_TABLE else None


# =============================================================================
# Import route files to register routes with the app
# =============================================================================
from routes import (  # noqa: E402, F401
    debug_console,
    manage_catalog,
    manage_connectors,
    manage_explorer,
    manage_health,
    manage_metrics,
    manage_setup,
    manage_sources,
    manage_stats,
    manage_sync,
    manage_toggle,
    manage_versions,
    manage_webhook,
    manage_worker_retry,
    restore_object,
    storage_roots,
    tier_object,
)

# =============================================================================
# Lambda Handler
# =============================================================================


@api_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    """Main Lambda handler for Connectors API."""
    result = app.resolve(event, context)

    # Add rate limit headers to all responses
    method = event.get("httpMethod", "GET")
    is_write = method in ("POST", "PATCH", "PUT", "DELETE")
    limit = RateLimitHeaders.WRITE_LIMIT if is_write else RateLimitHeaders.READ_LIMIT
    if isinstance(result, dict) and "headers" in result:
        result["headers"]["X-RateLimit-Limit"] = str(limit)
        result["headers"]["X-RateLimit-Window"] = "1s"
    elif isinstance(result, dict):
        result["headers"] = {"X-RateLimit-Limit": str(limit), "X-RateLimit-Window": "1s"}

    return result
