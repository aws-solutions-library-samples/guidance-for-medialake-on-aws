"""GET /activity/<event_id> — one activity event by id."""

try:
    from ..handler import app, tracer
except ImportError:
    from handler import app, tracer  # type: ignore[no-redef]
import repositories
import scope as scope_module
import search_gateway
from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.exceptions import FgacDenialError
from scope import fgac_denied_response

from shared_utilities import json_response

logger = Logger(child=True)


@app.get("/activity/<event_id>")
@tracer.capture_method
def get_event(event_id: str):
    """Get a single activity event by ID.

    Scoped exactly like ``GET /activity``: a platform admin
    (``platform.activity`` authority) may name the owning tenant with
    ``tenantId`` — which is how a record in another tenant's partition, or in
    the reserved ``SYSTEM`` partition that shipped-content events land in, can
    be opened at all, since the list route already shows them. A tenant admin's
    ``tenantId`` is ignored: they are locked to their own context tenant and
    can never read another tenant's record.

    Index-first with a DynamoDB fallback: the index serves the hot window the
    UI lists from, and DynamoDB answers for an event the index has aged out
    (its 30 days are the record's 30 days today, but the two retentions are
    independently configurable) or not yet ingested.
    """
    params = app.current_event.query_string_parameters or {}
    tenant_id, platform_scope = scope_module.resolve_scope(params)

    try:
        record = search_gateway.get_activity_event(
            event_id, tenant_id=tenant_id, platform_scope=platform_scope
        )
    except FgacDenialError:
        return fgac_denied_response(tenant_id, "read")
    if record is None and tenant_id:
        record = repositories.get_audit_record(tenant_id, event_id)
    if not record:
        raise NotFoundError(f"Activity event {event_id} not found")

    return json_response(record)
