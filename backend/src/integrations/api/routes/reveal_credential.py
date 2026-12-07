"""POST /integrations/<integration_id>/reveal — return credential values in cleartext.

For callers that **cannot** reach Secrets Manager — an external/off-cluster client
holding a scoped API key. Everything running inside AWS resolves the secret ARN via
``POST /integrations/{id}/resolve`` and reads Secrets Manager directly under a
least-privilege grant; those callers must not use this route.

Design notes:

* It is a **dedicated resource**, deliberately not a query parameter on an existing
  read: a query string lands in CloudFront / API Gateway access logs, proxy logs and
  browser history, so ``?reveal=true`` would write secrets to half a dozen places.
* It carries its own capability, ``integrations.credentials:reveal`` — strictly
  stronger than ``:resolve`` (an ARN) and than ``integrations:read`` (a masked
  record). Holding read or resolve must never imply the ability to exfiltrate a
  value.
* Every call writes a ``CredentialAccessed`` audit row *before* returning, with the
  caller recorded, because this is the one path where the platform hands out plaintext.
* Not exposed in the UI.

.. warning::
   **KNOWN LIMITATION: the response body is captured in CloudWatch.** The shared API
   Gateway stage sets ``data_trace_enabled=True`` for every environment
   (``infra/constructs/edge/rest_api.py``), which logs full request and response
   payloads at the gateway, so while data tracing is on a reveal writes the
   plaintext secret to the execution log group. That setting is platform-wide and is
   not changed by this route.

   Consequently: **do not grant ``integrations.credentials:reveal`` in an environment
   holding real credentials.** It is granted to no principal today, which is the
   control keeping this latent. Exercise this route with synthetic throwaway values
   only. The Lambda's own event logging is already off (see ``api/handler.py``), so
   the gateway trace is the sole remaining exposure.
"""

from aws_lambda_powertools import Logger
from domain.models import AuditAction, IntegrationAuditRecord, IntegrationStatus
from handler import app, integration_service, tracer

from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    new_id,
    ttl_from_now,
    utc_now,
)

logger = Logger(child=True)

AUDIT_TTL_DAYS = 180

#: The capability this route requires, checked here as an EXACT string.
REVEAL_CAPABILITY = "integrations.credentials:reveal"


def _has_explicit_reveal_grant(ctx) -> bool:
    """Whether the caller holds ``integrations.credentials:reveal`` *explicitly*.

    The edge authorizer already gates this route on the same capability, but its
    matcher is wildcard-aware: a tenant super-admin holding ``*:*`` satisfies it,
    as does ``*:reveal``. That makes this route reachable today by any wildcard
    admin — which would defeat the control that keeps this route latent while the
    gateway traces bodies: while the shared API Gateway stage has
    ``data_trace_enabled=True``, a reveal writes the credential plaintext into the
    gateway execution log group.

    So this is a deliberate second, narrower check: the exact capability string must
    be present. It is NOT a claim that a tenant admin should never reveal a
    credential they own — it is a temporary guard that keeps plaintext out of
    CloudWatch until gateway body tracing is removed.

    **Remove this guard once the gateway no longer logs response bodies**
    (``data_trace_enabled`` scoped to
    non-production, or response-body redaction in the tracing path), together with
    the release note and the ``test_reveal_capability_ungranted`` guardrail.
    """
    return REVEAL_CAPABILITY in set(getattr(ctx, "permissions", None) or ())


def _caller() -> str:
    """Identify the caller for the audit record."""
    ctx = get_current_context()
    if ctx.is_service:
        return f"service:{ctx.principal_id or 'unknown'}"
    if ctx.is_api_key:
        return f"apikey:{ctx.principal_id or 'unknown'}"
    return ctx.user_id or "unknown"


@app.post("/integrations/<integration_id>/reveal")
@tracer.capture_method
def reveal_credential(integration_id: str):
    """Return the decrypted credential values for an integration."""
    ctx = get_current_context()

    # Tenant is resolved first purely so a denied attempt can be audited against the
    # right partition. It comes from the authorizer's context (for a service, the
    # tenant it admitted against the verified role), never from a lookup or a raw
    # header, so resolving it first discloses nothing.
    tenant_id = (ctx.tenant_id or "").strip()
    if not tenant_id:
        return error_response(
            status_code=400,
            code="VALIDATION_ERROR",
            message="Tenant context is required",
        )

    # Authorization is still checked BEFORE any record lookup, so a caller who may
    # not reveal cannot use this route to discover whether an integration exists.
    # The refused attempt is audited: an unauthorized principal probing the plaintext
    # route is precisely what an operator needs to see.
    if not _has_explicit_reveal_grant(ctx):
        _audit(tenant_id, integration_id, _caller(), result="failure")
        return error_response(
            status_code=403,
            code="FORBIDDEN",
            message=f"{REVEAL_CAPABILITY} must be granted explicitly to reveal a credential",
        )

    record = integration_service.repository.get_by_id(tenant_id, integration_id)
    if record is None or record.get("status") == IntegrationStatus.DELETED.value:
        _audit(tenant_id, integration_id, _caller(), result="failure")
        return error_response(
            status_code=404,
            code="INTEGRATION_NOT_FOUND",
            message=f"Integration not found: {integration_id}",
        )

    # Only an ACTIVE integration may be revealed.
    #
    # This mirrors the gate in ``IntegrationService.get_credentials`` /
    # ``resolve_by_name``. Previously only ``deleted`` was refused here, which left
    # the plaintext path strictly MORE permissive than the ARN-only path: a
    # ``revoked`` or ``expired`` credential could still be exfiltrated in cleartext
    # while ``resolve`` correctly refused it. ``revoked`` in particular is an
    # explicit security decision, so honouring it matters most on this route.
    status = record.get("status", "")
    if status != IntegrationStatus.ACTIVE.value:
        # The failed attempt is audited: a caller probing a revoked credential is
        # exactly the access pattern an operator needs to see.
        _audit(tenant_id, integration_id, _caller(), result="failure")
        return error_response(
            status_code=400,
            code="INTEGRATION_NOT_ACTIVE",
            message="Integration is not in active status",
        )

    secret_arn = record.get("secret_arn", "")
    caller = _caller()

    try:
        credentials = integration_service.secrets_gateway.get_secret_value(secret_arn=secret_arn)
    except Exception:
        # A failed reveal is still an access ATTEMPT on plaintext — record it.
        _audit(tenant_id, integration_id, caller, result="failure")
        logger.exception("Credential reveal failed", extra={"integration_id": integration_id})
        return error_response(
            status_code=502,
            code="CREDENTIAL_UNAVAILABLE",
            message="Credential could not be retrieved",
        )

    _audit(tenant_id, integration_id, caller, result="success")

    logger.warning(
        "Credential revealed in cleartext",
        extra={
            "integration_id": integration_id,
            "tenant_id": tenant_id,
            "revealed_to": caller,
        },
    )

    return json_response(
        data={
            "integrationId": integration_id,
            "authMethod": record.get("auth_method"),
            "provider": record.get("provider"),
            "value": credentials,
            "revealedAt": utc_now().isoformat(),
        }
    )


def _audit(tenant_id: str, integration_id: str, caller: str, *, result: str) -> None:
    """Record the reveal in the integration audit trail."""
    integration_service.repository.create_audit_record(
        IntegrationAuditRecord(
            tenant_id=tenant_id,
            audit_id=new_id(),
            integration_id=integration_id,
            action=AuditAction.CREDENTIAL_ACCESSED,
            performed_by=caller,
            performed_by_service=caller,
            result=result,
            timestamp=utc_now(),
            metadata={"access": "reveal", "cleartext": True},
            ttl=ttl_from_now(days=AUDIT_TTL_DAYS),
        )
    )
