"""A webhook-mode connector's store webhook: retry its activation, rotate its key.

Two routes: the effective-mode retry and key rotation. Both are ``connectors:update`` and both refuse while the store
webhook is being set up or turned off (``409 WEBHOOK_TRANSITION_IN_PROGRESS``).
"""

from __future__ import annotations

import uuid

from aws_lambda_powertools.metrics import MetricUnit
from domain import webhook_lifecycle as hooks
from domain.declaration import WEBHOOK_CHECK_PURPOSES, uses_store_webhook
from domain.ingest_mode import WEBHOOK, ingest_mode, webhook_state
from infra.worker_dispatch import WorkerCallFailed, invoke_worker
from shared_utilities import error_response, get_current_context, json_response
from shared_utilities.exceptions import NotFoundError

import webhook_flow
from handler import (
    CONNECTOR_PRESERVE_KEYS,
    _to_detail,
    app,
    config_of,
    declaration_for,
    logger,
    metrics,
    repository,
    tracer,
)
from provisioning_guard import refuse_while_provisioning
from repository import WebhookTransitionRefused
from routes.manage_connectors import (
    _failed_integration_check,
    _transition_refused,
    _webhooks_unavailable,
)


@app.post("/connectors/<connector_id>/webhook/activate")
@tracer.capture_method
def activate_webhook(connector_id: str):
    """Request the activation again (request steps 1-5) after it failed or timed out.

    Runs the ``webhook`` integration check, then the same conditional ``activating``
    write and asynchronous dispatch as a switch to webhook mode, and answers ``202``
    with the connector (``webhook.state`` ``activating``). Nothing retries activation
    automatically, so a broken store never loops through create and rollback.
    """
    ctx = get_current_context()
    metrics.add_metric(name="ActivateConnectorWebhook", unit=MetricUnit.Count, value=1)
    item = repository.get_connector(connector_id, ctx.tenant_id)
    if not item or item.get("status") == "deleted":
        raise NotFoundError(f"Connector {connector_id} not found")
    if (blocked := refuse_while_provisioning(item)) is not None:
        return blocked
    declaration = declaration_for(item)
    config = config_of(item)
    if not (uses_store_webhook(declaration) and ingest_mode(config) == WEBHOOK):
        return error_response(
            409,
            "INGEST_MODE_NOT_WEBHOOK",
            "The connector is not set to webhook mode",
            field="ingestMode",
        )
    now = webhook_flow.now_utc()
    if hooks.transition_in_progress(item, now):
        return _transition_refused()
    if not hooks.can_activate(item, now):
        return error_response(
            409, "WEBHOOK_ALREADY_ACTIVE", "The connector's store webhook is already set up"
        )
    refused = _failed_integration_check(
        ctx.tenant_id, declaration, None, config, purposes=set(WEBHOOK_CHECK_PURPOSES)
    )
    if refused is not None:
        return refused
    if not webhook_flow.hooks_available():
        return _webhooks_unavailable()
    try:
        written = webhook_flow.request_activation(item, user_id=ctx.user_id, now=now)
    except WebhookTransitionRefused:
        return _transition_refused()
    if not written:
        raise NotFoundError(f"Connector {connector_id} not found")
    logger.info("Webhook activation requested", extra={"connector_id": connector_id})
    return json_response(
        _to_detail(written), status_code=202, preserve_keys=CONNECTOR_PRESERVE_KEYS
    )


@app.post("/connectors/<connector_id>/webhook/rotate")
@tracer.capture_method
def rotate_webhook_key(connector_id: str):
    """Rotate the store webhook's key now (F4: also every 30 days, on its own).

    Invokes the worker's ``webhook_rotate`` asynchronously, which only enqueues a
    ``rotate`` message on the hooks queue, so the rotation runs serialised with every
    other change to the store webhook. The connectors API never writes the key. A type whose
    signing keys are kept on its integration (Box) has no key of its own to rotate: ``409
    WEBHOOK_KEY_ON_INTEGRATION``, and the keys are rotated on the integration. A type with a
    ``setup`` block (Google Cloud Storage, Azure Blob Storage) has none either: ``409
    WEBHOOK_KEY_IN_SETUP``. Its sender is proven by a signed token, or its key is made anew
    with ``POST /connectors/{id}/setup/secret``.
    """
    ctx = get_current_context()
    metrics.add_metric(name="RotateConnectorWebhookKey", unit=MetricUnit.Count, value=1)
    item = repository.get_connector(connector_id, ctx.tenant_id)
    if not item or item.get("status") == "deleted":
        raise NotFoundError(f"Connector {connector_id} not found")
    if (blocked := refuse_while_provisioning(item)) is not None:
        return blocked
    declaration = declaration_for(item)
    declared = declaration.webhook
    if declared is not None and declared.keys_on_integration:
        return error_response(
            409,
            hooks.WEBHOOK_KEY_ON_INTEGRATION,
            "This connector's webhook is signed with keys kept on its integration; "
            "rotate them there",
        )
    if declaration.setup is not None:
        # Its worker answers no ``webhook_rotate``: the sender is proven by a signed token,
        # or the key is the setup's own (``POST /connectors/{id}/setup/secret``).
        return error_response(
            409,
            hooks.WEBHOOK_KEY_IN_SETUP,
            "This connector has no webhook key to rotate here; a key it uses is made on "
            "its setup panel",
        )
    now = webhook_flow.now_utc()
    if hooks.transition_in_progress(item, now):
        return _transition_refused()
    if webhook_state(item) not in hooks.EFFECTIVE_STATES:
        return error_response(
            409, hooks.WEBHOOK_NOT_ACTIVE, "The connector has no working store webhook to rotate"
        )
    request_id = (
        getattr(getattr(app.current_event, "request_context", None), "request_id", None)
        or uuid.uuid4().hex
    )
    try:
        invoke_worker(item, "webhook_rotate", {"requestId": request_id}, asynchronous=True)
    except WorkerCallFailed as exc:
        return error_response(exc.status, exc.code, exc.message)
    logger.info("Webhook key rotation requested", extra={"connector_id": connector_id})
    return json_response({"connectorId": connector_id, "rotation": "requested"}, status_code=202)
