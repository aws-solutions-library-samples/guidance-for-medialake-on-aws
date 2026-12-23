"""Health Transition Lambda — updates connector status from CloudWatch alarms.

Triggered by SNS from CloudWatch alarm state changes.
ALARM → connector status = error
OK → connector status = active

"""

import json
import os
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities.events import publish_detail

# Canonical connector key builders (single source of truth shared with the API
# repository via the domain-connectors layer). Dual-context import: bare `domain`
# at Lambda runtime (layer root), package path under tests (backend/src root).
try:  # pragma: no cover - runtime path
    from domain.keys import connector_pk, status_gsi2pk
except ImportError:  # pragma: no cover - test path
    from connectors.domain.keys import connector_pk, status_gsi2pk

logger = Logger()
tracer = Tracer()
metrics = Metrics()

CONNECTORS_TABLE = os.environ.get("CONNECTORS_TABLE", "")
EVENT_BUS_NAME = os.environ["EVENT_BUS_NAME"]

dynamodb = boto3.resource("dynamodb")


@tracer.capture_method
def _process_alarm(alarm_message: dict[str, Any]) -> dict[str, str]:
    """Process a single CloudWatch alarm state change."""
    alarm_name = alarm_message.get("AlarmName", "")
    new_state = alarm_message.get("NewStateValue", "")
    reason = alarm_message.get("NewStateReason", "")
    description = alarm_message.get("AlarmDescription", "")

    # Extract connectorId and tenantId from alarm description
    # Description format: "connector_id=<id>,tenant_id=<id>"
    connector_id = ""
    tenant_id = ""

    for part in description.split(","):
        part = part.strip()
        if part.startswith("connector_id="):
            connector_id = part.split("=", 1)[1]
        elif part.startswith("tenant_id="):
            tenant_id = part.split("=", 1)[1]

    if not connector_id:
        logger.warning(
            "Could not extract connectorId from alarm",
            extra={"alarm_name": alarm_name},
        )
        return {"status": "skipped", "reason": "no_connector_id"}

    if not CONNECTORS_TABLE:
        return {"status": "skipped", "reason": "no_table"}

    table = dynamodb.Table(CONNECTORS_TABLE)

    if new_state == "ALARM":
        new_status = "error"
        status_message = f"Health alarm: {reason}"
    elif new_state == "OK":
        new_status = "active"
        status_message = None
    else:
        logger.info(
            "Ignoring alarm state",
            extra={"state": new_state, "alarm": alarm_name},
        )
        return {"status": "skipped", "reason": f"state_{new_state}"}

    now = datetime.now(UTC).isoformat()

    # Conditional update: skip if connector is inactive (manual override) or still provisioning
    try:
        pk = connector_pk(tenant_id, connector_id)
        # Build SET assignments and REMOVE targets separately so the final
        # expression is always well-formed (all SET parts, then one REMOVE clause).
        set_parts = ["#s = :status", "updated_at = :now", "health_check.last_check = :now"]
        remove_parts: list[str] = []
        expr_values: dict[str, Any] = {
            ":status": new_status,
            ":now": now,
            ":inactive": "inactive",
            ":deleted": "deleted",
            ":provisioning": "provisioning",
            ":awaiting": "awaiting_setup",
        }
        expr_names = {"#s": "status"}

        if status_message:
            set_parts.append("status_message = :msg")
            expr_values[":msg"] = status_message
        else:
            remove_parts.append("status_message")

        # Keep the status index (GSI2) in lockstep with the status attribute.
        if tenant_id:
            set_parts.append("GSI2PK = :gsi2pk")
            expr_values[":gsi2pk"] = status_gsi2pk(tenant_id, new_status)

        update_expr = "SET " + ", ".join(set_parts)
        if remove_parts:
            update_expr += " REMOVE " + ", ".join(remove_parts)

        table.update_item(
            Key={"PK": pk, "SK": "INFO"},
            UpdateExpression=update_expr,
            ExpressionAttributeNames=expr_names,
            ExpressionAttributeValues=expr_values,
            # A connector still being built is not judged by an alarm: its own run
            # decides what status it leaves ``provisioning`` for.
            ConditionExpression=(
                "attribute_exists(PK) AND #s <> :inactive AND #s <> :deleted "
                "AND #s <> :provisioning AND #s <> :awaiting"
            ),
        )

        logger.info(
            "Connector health status updated",
            extra={
                "connector_id": connector_id,
                "new_status": new_status,
                "alarm": alarm_name,
            },
        )
        metrics.add_metric(name="HealthTransitions", unit=MetricUnit.Count, value=1)

    except Exception as e:
        error_code = getattr(e, "response", {}).get("Error", {}).get("Code", "")
        if error_code == "ConditionalCheckFailedException":
            logger.info(
                "Skipping health transition for inactive/deleted connector",
                extra={"connector_id": connector_id},
            )
            return {"status": "skipped", "reason": "inactive_or_deleted"}
        logger.error(
            "Failed to update connector health",
            extra={"connector_id": connector_id, "error": str(e)},
        )
        raise

    # Publish ConnectorHealthChanged through the shared publisher: envelope
    # (event_id/timestamp/tenant_id) plus the rejected-entry check.
    publish_detail(
        "media-lake.connectors",
        "ConnectorHealthChanged",
        {
            "connectorId": connector_id,
            "tenantId": tenant_id,
            "previousState": alarm_message.get("OldStateValue", ""),
            "newState": new_state,
            "newStatus": new_status,
            "alarmName": alarm_name,
            "reason": reason,
        },
        tenant_id=tenant_id,
        event_bus_name=EVENT_BUS_NAME,
    )

    return {"status": "updated", "newStatus": new_status}


# Event logging is opt-in (POWERTOOLS_LOGGER_LOG_EVENT), as for every worker.
@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Health Transition handler — processes SNS alarm notifications."""
    records = event.get("Records", [])
    results = []

    for record in records:
        sns_message = record.get("Sns", {}).get("Message", "{}")
        try:
            alarm_message = json.loads(sns_message)
            result = _process_alarm(alarm_message)
            results.append(result)
        except json.JSONDecodeError:
            logger.warning("Invalid SNS message JSON")
            results.append({"status": "error", "reason": "invalid_json"})
        except Exception:
            logger.exception("Failed to process alarm")
            results.append({"status": "error", "reason": "processing_failed"})

    logger.info(
        "Health transition complete",
        extra={"total": len(results)},
    )

    return {"processed": len(results), "results": results}
