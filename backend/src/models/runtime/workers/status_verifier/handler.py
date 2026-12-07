"""``{prefix}-{env}-modelctl-status-verifier``: verify signed location status.

The ``modelctl-status`` bus's rule sends every status event here. The verifier refuses, with an
audit event and a ``StatusRefused{code}`` metric (alarmed), an event that ``check_event`` refuses:
an unknown location, an envelope that disagrees with the EventBridge event's own detail type,
account or region, or with the location's satellite, and an unpinned key. It then verifies the
ECDSA P-256 signature against the **pinned** public key, never the location's KMS key. A verified
envelope updates its ``STREAM#`` item only when its ``seq`` is newer; older and equal ones are
skipped and counted.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger

from ...state.entities import Location
from ...state.status_envelope import StatusRefusal, check_event

logger = Logger(service="modelctl-status-verifier")

__all__ = ["Verifier", "handler"]


class Verifier:
    def __init__(
        self,
        *,
        table: Any,
        satellites: Any,
        verify: Callable[..., bool],
        audit: Callable[[str, Mapping[str, Any]], None],
        metric: Callable[[str, Mapping[str, str] | None], None],
        clock: Callable[[], datetime],
    ) -> None:
        self.table, self.satellites, self.verify = table, satellites, verify
        self.audit, self.metric, self.clock = audit, metric, clock

    def _refuse(self, event: Mapping[str, Any], refusal: StatusRefusal, location_id: str) -> dict:
        self.metric("StatusRefused", {"code": refusal.code})
        # Undimensioned by code, for the alarm (an alarm cannot SEARCH across codes).
        self.metric("StatusRefusals", None)
        self.audit(
            "ModelStatusRefused",
            {
                "location_id": location_id,
                "code": refusal.code,
                "message": refusal.message,
                "event_account": str(event.get("account")),
                "event_region": str(event.get("region")),
                "detail_type": str(event.get("detail-type")),
                "actor": "system.status-verifier",
            },
        )
        logger.warning("status refused", extra={"code": refusal.code, "location": location_id})
        return {"verified": False, "code": refusal.code}

    def _location(self, location_id: str) -> tuple[Location, dict[str, bytes], dict] | None:
        location = self.table.get_location(location_id)
        if location is None or location.satellite_ref is None:
            return None
        satellite = self.satellites.get(location.satellite_ref.satellite_id)
        if satellite is None:
            return None
        return location, self.table.signing_pins(location_id), satellite

    def handle(self, event: Mapping[str, Any]) -> dict[str, Any]:
        detail = event.get("detail")
        envelope = detail.get("envelope") if isinstance(detail, Mapping) else None
        location_id = str(envelope.get("locationId", "")) if isinstance(envelope, Mapping) else ""
        found = self._location(location_id) if location_id else None
        locations = {}
        pins: dict[str, bytes] = {}
        if found is not None:
            _, pins, satellite = found
            locations[location_id] = {
                "account_id": satellite.get("account_id"),
                "region": satellite.get("region"),
                "fingerprints": list(pins),
            }
        checked = check_event(event, locations=locations)
        if isinstance(checked, StatusRefusal):
            return self._refuse(event, checked, location_id)
        env, digest, signature, key = checked
        if not self.verify(
            public_key_der=pins[key], expected_fingerprint=key, digest=digest, signature=signature
        ):
            return self._refuse(
                event, StatusRefusal("BAD_SIGNATURE", "the signature does not verify"), location_id
            )
        stored = self.table.apply_stream_snapshot(env, key_fingerprint=key, now=self.clock())
        self.metric("StatusVerified" if stored else "StatusSkipped", None)
        return {"verified": True, "stored": stored, "seq": env.seq}


@logger.inject_lambda_context
def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:  # noqa: ARG001
    from ...audit import EventBridgeAuditSink  # noqa: PLC0415
    from ...infra.runtime_table import RuntimeTable  # noqa: PLC0415
    from ...infra.satellite_directory import SatelliteDirectory  # noqa: PLC0415
    from ...infra.status_signature import verify_digest_signature  # noqa: PLC0415
    from ..deploy_model.ports import PowertoolsMetricsSink  # noqa: PLC0415

    metrics = PowertoolsMetricsSink()
    audit = EventBridgeAuditSink()
    verifier = Verifier(
        table=RuntimeTable(os.environ["MODELS_RUNTIME_TABLE_NAME"]),
        satellites=SatelliteDirectory(os.environ["CONFIG_TABLE_NAME"]),
        verify=verify_digest_signature,
        audit=audit.emit,
        metric=lambda name, dims: metrics.put(name, 1, dimensions=dims),
        clock=lambda: datetime.now(UTC),
    )
    try:
        return verifier.handle(event)
    finally:
        metrics.flush()
