"""Per-capability delegation posture routes.

Platform admins set/read a tenant's delegation postures here; the enforcement
that consumes them lives in ``services.delegation_gate`` (called by the
tenant-config routes in ``manage_tenants``). Setting a posture is platform-only:
the delegation control itself is hard platform-only (never delegatable), so a
tenant ``*:*`` can never reach these routes' capability.

Routes:
  * ``GET  /tenants/<id>/delegation``                 — list effective postures
  * ``PUT  /tenants/<id>/delegation/<capability>``    — set a capability's posture
"""

import os

from aws_lambda_powertools import Logger
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from handler import app, tracer

from domain.delegation import (
    InvalidDelegationPosture,
    DelegationPosture,
    default_posture,
    known_capabilities,
    validate_control,
)
from infra.repository import TenantRepository
from models import SetDelegationRequest
from shared_utilities import error_response, get_current_context, json_response, parse_request_body

logger = Logger(child=True)
metrics = Metrics()

TABLE_NAME = os.environ.get("TENANTS_TABLE_NAME", "")
repository = TenantRepository(TABLE_NAME)


@app.get("/tenants/<tenant_id>/delegation")
@tracer.capture_method
def list_delegation(tenant_id: str):
    """List a tenant's effective per-capability delegation postures.

    Merges explicit override records over the per-capability defaults so the
    caller sees the effective posture for every known capability.
    """
    metrics.add_metric(name="ListTenantDelegation", unit=MetricUnit.Count, value=1)

    overrides = {d["capability"]: d for d in repository.list_delegations(tenant_id)}
    items = []
    for capability in sorted(known_capabilities()):
        record = overrides.get(capability)
        if record:
            items.append(
                {
                    "capability": capability,
                    "posture": record["posture"],
                    "forcedValue": record.get("forced_value"),
                    "source": "override",
                }
            )
        else:
            items.append(
                {
                    "capability": capability,
                    "posture": default_posture(capability).value,
                    "forcedValue": None,
                    "source": "default",
                }
            )
    return json_response(data={"items": items})


@app.put("/tenants/<tenant_id>/delegation/<capability>")
@tracer.capture_method
def set_delegation(tenant_id: str, capability: str):
    """Set a capability's delegation posture (platform-only).

    Author-time validation (``validate_control``) rejects a non-``reserved``
    posture on a never-delegatable capability and ``forced`` on a non-toggle or
    without a value — surfaced as ``400 VALIDATION_ERROR``. The route capability
    ``delegation`` is hard platform-only in the edge route table, so a tenant
    ``*:*`` never reaches here (defense in depth: the posture write is also
    platform-authored).
    """
    metrics.add_metric(name="SetTenantDelegation", unit=MetricUnit.Count, value=1)
    ctx = get_current_context()
    request = parse_request_body(app, SetDelegationRequest)

    try:
        control = validate_control(
            capability,
            DelegationPosture(request.posture),
            forced_value=request.forcedValue,
        )
    except (InvalidDelegationPosture, ValueError) as exc:
        return error_response(400, "VALIDATION_ERROR", str(exc))

    repository.set_delegation(
        tenant_id,
        control.capability,
        control.posture.value,
        forced_value=control.forced_value,
        updated_by=ctx.user_id or "platform",
    )
    return json_response(
        data={
            "capability": control.capability,
            "posture": control.posture.value,
            "forcedValue": control.forced_value,
        }
    )
