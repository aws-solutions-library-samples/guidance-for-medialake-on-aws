"""GET /audit/<event_id> — Get a single audit event by ID."""

try:
    from ..handler import app, tracer
except ImportError:
    from handler import app, tracer  # type: ignore[no-redef]
import repositories
from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import NotFoundError

from shared_utilities import get_current_context, json_response

logger = Logger(child=True)


@app.get("/audit/<event_id>")
@tracer.capture_method
def get_event(event_id: str):
    """Get a single audit event by ID.

    Scoped exactly like ``GET /audit``: a platform admin (``platform.audit``
    authority) may name the owning tenant with ``tenantId`` — which is how a record
    in another tenant's partition, or in the reserved ``SYSTEM`` partition that
    shipped-content events land in, can be opened at all, since the list route
    already shows them. A tenant admin's ``tenantId`` is ignored: they are locked to
    their own context tenant and can never read another tenant's record.
    """
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}

    is_platform = ctx.has_permission("platform.audit:list") or ctx.has_permission(
        "platform.audit:read"
    )
    requested_tenant = params.get("tenant_id") or params.get("tenantId")
    tenant_id = requested_tenant if is_platform and requested_tenant else ctx.tenant_id

    record = repositories.get_audit_record(tenant_id, event_id)
    if not record:
        raise NotFoundError(f"Audit event {event_id} not found")

    return json_response(record)
