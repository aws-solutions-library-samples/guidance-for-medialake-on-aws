"""Connector enable / disable routes.

POST /connectors/<connector_id>/enable  — resume ingest (ESM Enabled=True)
POST /connectors/<connector_id>/disable — pause  ingest (ESM Enabled=False)

Both routes are idempotent at the status-persistence layer: calling /enable
on an already-active connector still returns 200 with the current ESM state.
A 409 is returned when the ESM is mid-transition (PENDING), asking the caller
to retry.

A connector whose store webhook is committed has no ingestion ESM and, in webhook
mode, no running tick: what feeds it is the hooks queue. These routes then pause and
resume it the way ``PATCH /connectors/<id>`` with a ``status`` does (the endpoint
``paused``/``active``, the conditional record write, the worker's ``webhook_pause`` or
``webhook_resume``), so the operator's pause stops ingest instead of only recording it.
"""

from __future__ import annotations

from datetime import UTC, datetime

from aws_lambda_powertools.metrics import MetricUnit
from domain import lifecycle_events
from domain import webhook_lifecycle as hooks
from domain.declaration import uses_store_webhook
from domain.ingest_mode import webhook_state
from infra import connector_outbox
from infra.connector_event_source import (
    ConnectorToggleResult,
    ConnectorToggleStatus,
    set_connector_event_source_enabled,
)
from shared_utilities import error_response, get_current_context, json_response
from shared_utilities.exceptions import ConflictError, NotFoundError

import webhook_endpoints
from handler import (
    CONNECTOR_PRESERVE_KEYS,
    _to_detail,
    app,
    declaration_for,
    logger,
    metrics,
    provisioner,
    recording,
    repository,
    tracer,
)
from provisioning_guard import refuse_while_awaiting_setup, refuse_while_provisioning
from repository import ConnectorChanged

#: The status message a paused connector carries until it is resumed.
PAUSED_MESSAGE = "Connector paused by user"

# ---------------------------------------------------------------------------
# Shared helper
# ---------------------------------------------------------------------------


def _toggle_connector(connector_id: str, *, enabled: bool):
    """Shared logic for enable / disable.

    1. Fetch the connector; 404 if missing.
    2. Call set_connector_event_source_enabled; 409 if PENDING.
    3. Persist the status change (active / inactive) + status_message.
    4. Return 200 with connector detail + ESM toggle metadata.
    """
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    user_id = ctx.user_id

    connector_item = repository.get_connector(connector_id, tenant_id)
    if not connector_item:
        raise NotFoundError(f"Connector {connector_id} not found")
    if (blocked := refuse_while_provisioning(connector_item)) is not None:
        return blocked
    if (
        blocked := refuse_while_awaiting_setup(
            connector_item, command="resume" if enabled else "pause"
        )
    ) is not None:
        return blocked
    return toggle_record(connector_item, tenant_id=tenant_id, user_id=user_id, enabled=enabled)


def set_landing_intake(
    item: dict, *, tenant_id: str, enabled: bool
) -> tuple[ConnectorToggleResult | None, object | None]:
    """Turn a landing connector's three intake switches on or off together (design E12).

    The switches are the ingest trigger (the event source mapping of the ingest
    function), the tick schedule and the public endpoint. Pausing closes the outside
    first (endpoint), then the trigger, then the tick; resuming opens in the reverse
    order, so the endpoint only takes deliveries once the rest can use them. A failed
    step puts the earlier ones back and answers a 502 (a mapping in transition, 409), so
    the record's status never claims a state the switches are not in, and the same
    request can be sent again: every switch is idempotent.

    Returns ``(trigger result, None)`` or ``(None, response)``.
    """
    endpoint_id = str(item.get(hooks.ENDPOINT_ID_FIELD) or "")
    schedule = item.get("tick_schedule_name")
    connector_id = item["connector_id"]
    trigger_result: list[ConnectorToggleResult] = []

    def trigger(on: bool) -> None:
        result = set_connector_event_source_enabled(item, enabled=on)
        if result.status is ConnectorToggleStatus.PENDING:
            raise _TriggerPending
        trigger_result.append(result)

    def tick(on: bool) -> None:
        if schedule:
            provisioner.set_tick_schedule_enabled(schedule, enabled=on)

    def endpoint(on: bool) -> None:
        if endpoint_id:
            webhook_endpoints.set_endpoint_status(
                tenant_id, endpoint_id, "active" if on else "paused"
            )

    order = [trigger, tick, endpoint]
    if not enabled:
        order = [endpoint, trigger, tick]
    done: list = []
    for step in order:
        try:
            step(enabled)
        except Exception as exc:  # noqa: BLE001 — refused, so the status is not recorded
            for earlier in reversed(done):
                try:
                    earlier(not enabled)
                except Exception as undo_exc:  # noqa: BLE001 — logged; a retry converges
                    logger.error(
                        "Landing intake step not put back",
                        extra={
                            "connector_id": connector_id,
                            "step": earlier.__name__,
                            "error": str(undo_exc),
                        },
                    )
            if isinstance(exc, _TriggerPending):
                return None, error_response(
                    409,
                    "CONNECTOR_TRIGGER_PENDING",
                    "The connector's event source mapping is currently transitioning. "
                    "Please retry in a few seconds.",
                )
            logger.error(
                "Landing intake step failed; the status is not recorded",
                extra={"connector_id": connector_id, "step": step.__name__, "error": str(exc)},
            )
            return None, error_response(
                502,
                "CONNECTOR_TRIGGER_FAILED",
                "The connector's intake could not be changed; retry",
            )
        done.append(step)
    result = (
        trigger_result[0]
        if trigger_result
        else ConnectorToggleResult(ConnectorToggleStatus.NOT_FOUND)
    )
    return result, None


class _TriggerPending(Exception):
    """The ingest event source mapping is mid-transition: a retry later."""


def toggle_record(connector_item: dict, *, tenant_id: str, user_id: str, enabled: bool):
    """Pause or resume the connector ``connector_item``: its event source, tick or endpoint,
    the record's status and the lifecycle event.

    The one code path a resume takes. ``POST /connectors/{id}/setup/check`` calls it when a
    check passes on an ``awaiting_setup`` connector, so activation is exactly a resume.
    The caller has refused a connector that is provisioning.
    """
    connector_id = connector_item["connector_id"]
    landing = hooks.is_landing_connector(connector_item)
    # A landing type with a ``setup`` has its endpoint for good (made by the create run);
    # any other type with a ``webhook`` block is in the store-webhook lifecycle, landing
    # or not, and pauses and resumes its store webhook with it.
    if webhook_state(connector_item) is not None and uses_store_webhook(
        declaration_for(connector_item)
    ):
        now = datetime.now(UTC)
        if hooks.transition_in_progress(connector_item, now):
            from routes.manage_connectors import _transition_refused

            return _transition_refused()
        if webhook_state(connector_item) in hooks.EFFECTIVE_STATES and connector_item.get(
            hooks.ENDPOINT_ID_FIELD
        ):
            return _toggle_webhook_connector(
                connector_item, tenant_id=tenant_id, user_id=user_id, enabled=enabled, now=now
            )

    if landing:
        # The ingest trigger, the tick and the public endpoint move together; a failed
        # step puts the earlier ones back and nothing is recorded.
        result, refusal = set_landing_intake(connector_item, tenant_id=tenant_id, enabled=enabled)
        if refusal is not None:
            return refusal
    else:
        result = set_connector_event_source_enabled(connector_item, enabled=enabled)

    if result.status is ConnectorToggleStatus.PENDING:
        return error_response(
            409,
            "CONNECTOR_TRIGGER_PENDING",
            "The connector's event source mapping is currently transitioning. "
            "Please retry in a few seconds.",
        )

    # A poll connector has no event source: what pauses it is its tick schedule.
    tick_schedule = None if landing else connector_item.get("tick_schedule_name")
    if tick_schedule:
        try:
            provisioner.set_tick_schedule_enabled(tick_schedule, enabled=enabled)
        except Exception as exc:  # noqa: BLE001 — refused, so the status is not recorded
            logger.error(
                "Tick schedule not toggled",
                extra={"connector_id": connector_id, "error": str(exc)},
            )
            return error_response(
                502,
                "CONNECTOR_TRIGGER_FAILED",
                "The connector's schedule could not be changed; retry",
            )

    # Persist intent regardless of NO_OP / UPDATED / NOT_FOUND so the connector
    # status always matches the operator's intent.
    new_status = "active" if enabled else "inactive"
    status_message = None if enabled else PAUSED_MESSAGE

    event_type = lifecycle_events.ENABLED if enabled else lifecycle_events.DISABLED
    record_toggle, toggle_events = recording(event_type, user_id)
    try:
        updated = repository.apply_change(
            tenant_id,
            connector_id,
            {"status": new_status, "status_message": status_message or ""},
            user_id,
            current=connector_item,
            record_events=record_toggle,
        )
    except ConnectorChanged as exc:
        raise ConflictError(str(exc)) from exc
    connector_outbox.publish(toggle_events)

    logger.info(
        "Connector toggled",
        extra={
            "connector_id": connector_id,
            "enabled": enabled,
            "esm_status": result.status.value,
            "esm_uuid": result.uuid,
        },
    )

    detail = _to_detail(updated)
    detail["trigger"] = {
        "esmStatus": result.status.value,
        "esmUuid": result.uuid,
    }
    # ``config`` (and the declaration's schemas) are the user's data: served verbatim.
    return json_response(detail, preserve_keys=CONNECTOR_PRESERVE_KEYS)


def _toggle_webhook_connector(
    connector_item: dict, *, tenant_id: str, user_id: str, enabled: bool, now: datetime
):
    """Pause or resume a connector whose store webhook is committed.

    The same sequence as ``PATCH /connectors/<id>`` with a ``status`` (tick, endpoint,
    conditional record write, worker dispatch, each undone when a later one fails),
    then the lifecycle event in one more write, as that route records it. Without it
    the record read ``inactive`` while the hooks queue kept feeding the worker.
    """
    # Imported here: the PATCH route owns the sequence and its undo rules.
    from routes.manage_connectors import _pause_or_resume_webhook

    connector_id = connector_item["connector_id"]
    updates = {
        "status": "active" if enabled else "inactive",
        "status_message": "" if enabled else PAUSED_MESSAGE,
    }
    written, refusal = _pause_or_resume_webhook(
        tenant_id=tenant_id, user_id=user_id, current=connector_item, updates=updates, now=now
    )
    if refusal is not None:
        return refusal
    event_type = lifecycle_events.ENABLED if enabled else lifecycle_events.DISABLED
    record_toggle, toggle_events = recording(event_type, user_id)
    try:
        updated = (
            repository.update_connector(
                tenant_id,
                connector_id,
                {},
                user_id,
                record_events=record_toggle,
                current=written,
            )
            or written
        )
    except ConnectorChanged as exc:
        raise ConflictError(str(exc)) from exc
    connector_outbox.publish(toggle_events)
    logger.info(
        "Connector toggled",
        extra={"connector_id": connector_id, "enabled": enabled, "webhook": True},
    )
    detail = _to_detail(updated)
    detail["trigger"] = {
        "esmStatus": ConnectorToggleStatus.NOT_FOUND.value,
        "esmUuid": None,
        "webhook": "active" if enabled else "paused",
    }
    return json_response(detail, preserve_keys=CONNECTOR_PRESERVE_KEYS)


# ---------------------------------------------------------------------------
# Route handlers
# ---------------------------------------------------------------------------


@app.post("/connectors/<connector_id>/enable")
@tracer.capture_method
def enable_connector(connector_id: str):
    """Resume a connector's ingest stream (ESM Enabled=True)."""
    metrics.add_metric(name="EnableConnector", unit=MetricUnit.Count, value=1)
    return _toggle_connector(connector_id, enabled=True)


@app.post("/connectors/<connector_id>/disable")
@tracer.capture_method
def disable_connector(connector_id: str):
    """Pause a connector's ingest stream (ESM Enabled=False)."""
    metrics.add_metric(name="DisableConnector", unit=MetricUnit.Count, value=1)
    return _toggle_connector(connector_id, enabled=False)
