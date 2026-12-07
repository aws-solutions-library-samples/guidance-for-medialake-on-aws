"""``{prefix}-{env}-modelctl-locations``: the home location worker's Lambda entry point.

Events: ``{"action": "tick"}`` (the two-minute schedule) advances every satellite location;
``{"action": "advance", "locationId": ...}`` advances one;
``{"action": "driver", "locationId": ..., "request": ...}`` runs one driver method in the
location's agent for the deploy worker. The logic is ``flow.Worker``; its AWS
ports are ``infra/location_ports.py``.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger

from ...audit import EventBridgeAuditSink
from ...errors import StateError
from ...infra.location_ports import AwsPorts
from ...infra.runtime_table import RuntimeTable
from ...infra.satellite_directory import SatelliteDirectory
from .flow import Config, Worker

logger = Logger(service="modelctl-locations")


def _worker(env: dict[str, str]) -> Worker:
    audit = EventBridgeAuditSink()
    return Worker(
        table=RuntimeTable(env["MODELS_RUNTIME_TABLE_NAME"]),
        satellites=SatelliteDirectory(env["CONFIG_TABLE_NAME"]),
        ports=AwsPorts(env),
        config=Config(
            prefix=env["RESOURCE_PREFIX"],
            environment=env["ENVIRONMENT"],
            home_account=env["HOME_ACCOUNT_ID"],
            home_region=env["HOME_REGION"],
            status_bus_arn=env["STATUS_BUS_ARN"],
            artifacts_bucket=env.get("ARTIFACTS_BUCKET", ""),
            audit=lambda t, d: audit.emit(t, {**d, "actor": "system.locations"}),
        ),
        clock=lambda: datetime.now(UTC),
    )


@logger.inject_lambda_context
def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:  # noqa: ARG001
    worker = _worker(dict(os.environ))
    if event.get("action") == "replicate" and event.get("locationId"):
        location = worker.table.get_location(str(event["locationId"]))
        if location is None:
            return {"error": {"code": "NOT_FOUND", "message": str(event["locationId"])}}
        try:
            replica = worker.replicate(
                location,
                str(event["installationId"]),
                str(event["version"]),
                str(event.get("profile") or "package"),
            )
        except StateError as exc:
            return {"error": {"code": exc.code.value, "message": exc.message}}
        return replica.model_dump(mode="json", exclude_none=True)
    if event.get("action") == "delete-replica" and event.get("locationId"):
        location = worker.table.get_location(str(event["locationId"]))
        if location is None:
            return {"error": {"code": "NOT_FOUND", "message": str(event["locationId"])}}
        return worker.delete_replica(
            location,
            str(event.get("bundlePrefix") or ""),
            [str(d) for d in event.get("imageDigests") or []],
        )
    if event.get("action") == "quota-check" and event.get("locationId"):
        location = worker.table.get_location(str(event["locationId"]))
        if location is None or location.satellite_ref is None:
            return {"error": {"code": "NOT_FOUND", "message": str(event["locationId"])}}
        return worker.quota_check(location, [str(t) for t in event.get("instanceTypes") or []])
    if event.get("action") == "describe-location" and event.get("locationId"):
        location = worker.table.get_location(str(event["locationId"]))
        if location is None or location.satellite_ref is None:
            return {"error": {"code": "NOT_FOUND", "message": str(event["locationId"])}}
        return worker.describe(location)
    if event.get("action") == "driver" and event.get("locationId"):
        location = worker.table.get_location(str(event["locationId"]))
        if location is None:
            return {"error": {"code": "NOT_FOUND", "message": str(event["locationId"])}}
        return worker.run_driver(location, dict(event.get("request") or {}))
    if event.get("action") == "trust-selftest" and event.get("locationId"):
        location = worker.table.get_location(str(event["locationId"]))
        if location is None:
            return {"status": "not-found"}
        return worker.trust_selftest(location)
    if event.get("action") == "probe" and event.get("locationId"):
        location = worker.table.get_location(str(event["locationId"]))
        if location is None:
            return {"status": "not-found"}
        return {event["locationId"]: worker.probe_now(location).status.value}
    if event.get("action") == "advance" and event.get("locationId"):
        location = worker.table.get_location(str(event["locationId"]))
        if location is None:
            return {"status": "not-found"}
        return {event["locationId"]: worker.advance(location).status.value}
    return worker.tick()
