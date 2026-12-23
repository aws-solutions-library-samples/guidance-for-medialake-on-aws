"""API middleware for Media Lake Lambda functions.

Provides a single decorator that replaces the 3-decorator Powertools stack
and handles all cross-cutting concerns: correlation, request context,
logger enrichment, X-Ray annotations, and response headers.

Usage:
    from shared_utilities.middleware import api_middleware

    @api_middleware(logger, tracer, metrics)
    def lambda_handler(event, context):
        return app.resolve(event, context)
"""

import json
import os
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from functools import wraps
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.logging import correlation_paths
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities.log_redaction import install_log_redaction
from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    set_request_context,
)
from shared_utilities.space_manifest import SPACE_ID_MAX_LENGTH, SPACE_ID_RE
from shared_utilities.trace_capture import (
    request_summary,
    reset_omit_response_body,
    response_summary,
)


def _extract_claims(event: dict[str, Any]) -> dict[str, Any]:
    """Extract JWT claims from API Gateway event."""
    authorizer = event.get("requestContext", {}).get("authorizer", {})
    if not authorizer:
        return {}

    # Cognito authorizer
    if "claims" in authorizer:
        return authorizer["claims"]

    # HTTP API JWT authorizer
    if "jwt" in authorizer:
        return authorizer["jwt"].get("claims", {})

    return dict(authorizer)


def _authorizer_admitted_tenantless(event: dict[str, Any]) -> bool:
    """True when the custom Lambda authorizer admitted this request as tenantless.

    Read ONLY from the flat custom-authorizer context, never from JWT claims
    (``authorizer.claims`` / ``authorizer.jwt``): a claim is token content, while
    the authorizer context is written solely by the authorizer, which stamps
    ``tenantlessRoute`` only for a tenantless token on a route in its
    ``TENANTLESS_ROUTES``. That keeps the sanctioned set in one place.
    """
    authorizer = (event.get("requestContext") or {}).get("authorizer") or {}
    if not isinstance(authorizer, dict) or "claims" in authorizer or "jwt" in authorizer:
        return False
    return authorizer.get("tenantlessRoute") == "true"


def _authorizer_member_role(event: dict[str, Any]) -> str:
    """The ``memberRole`` the custom Lambda authorizer stamped, or "".

    Like ``tenantlessRoute``, read only from the flat authorizer context, which
    the authorizer alone writes, never from token claims.
    """
    authorizer = (event.get("requestContext") or {}).get("authorizer") or {}
    if not isinstance(authorizer, dict) or "claims" in authorizer or "jwt" in authorizer:
        return ""
    return str(authorizer.get("memberRole") or "").strip()


#: The values ``actorKind`` may carry. Anything else is read as none.
_ACTOR_KINDS = frozenset({"user", "team", "service"})


def _authorizer_actor_kind(event: dict[str, Any]) -> str:
    """The ``actorKind`` the custom Lambda authorizer stamped, or "".

    Read only from the flat authorizer context, like ``memberRole``: it decides whose
    collections a pipeline node reaches, so token content must never be able to set it.
    """
    authorizer = (event.get("requestContext") or {}).get("authorizer") or {}
    if not isinstance(authorizer, dict) or "claims" in authorizer or "jwt" in authorizer:
        return ""
    kind = str(authorizer.get("actorKind") or "").strip()
    return kind if kind in _ACTOR_KINDS else ""


def _parse_teams(value: Any) -> list[str]:
    """Parse a team list from a claim (a list, or a comma-separated string)."""
    if not value:
        return []
    if isinstance(value, list):
        return [str(v) for v in value if v]
    if isinstance(value, str):
        cleaned = value.strip("[]")
        return [t.strip() for t in cleaned.split(",") if t.strip()]
    return []


def _build_request_context(event: dict[str, Any]) -> RequestContext:
    """Build RequestContext from an API Gateway event.

    Supports two authorizer formats:
    - Cognito authorizer: claims nested under ``authorizer.claims`` with keys
      like ``sub``, ``custom:tenant_id``, ``custom:teams``.
    - Custom Lambda authorizer: flat context dict under ``authorizer`` with
      camelCase keys like ``userId``, ``tenantId``, ``teams``.

    Cognito groups (``cognito:groups``) are never read: they are pool-wide
    names shared by every tenant, so they are not team membership.
    """
    claims = _extract_claims(event)
    headers = event.get("headers", {}) or {}

    # Case-insensitive header lookup
    headers_lower = {k.lower(): v for k, v in headers.items()}

    # Correlation ID: from header or generate new
    correlation_id = headers_lower.get("x-correlation-id") or str(uuid.uuid4())
    request_id = str(uuid.uuid4())

    # Resolve tenant_id — Cognito key then custom authorizer key
    tenant_id = claims.get("custom:tenant_id") or claims.get("tenantId") or ""

    # Resolve user_id — Cognito key then custom authorizer key
    user_id = claims.get("sub") or claims.get("userId") or ""

    # Resolve principal type/id. The custom Lambda authorizer emits
    # ``principalType``/``principalId`` (PolicyGenerator); the Cognito authorizer
    # emits neither, so both default to the user path — existing JWT callers are
    # unchanged. Services carry principal_id from ``principalId``; users fall back
    # to their sub/userId so a "user" principal always has a usable id.
    principal_type = claims.get("principalType") or "user"
    principal_id = claims.get("principalId") or user_id

    # Resolve email — same key in both formats
    email = claims.get("email", "")

    # Teams: the user's team ids in the active tenant. ``custom:teams`` (Cognito
    # authorizer claims) or ``teams`` (custom Lambda authorizer context).
    _team_sources: list[str] = []
    for _key in ("custom:teams", "teams"):
        _team_sources.extend(_parse_teams(claims.get(_key)))
    # De-dup, order-preserving.
    _seen: set[str] = set()
    teams = [t for t in _team_sources if not (t in _seen or _seen.add(t))]

    # The member's role, as the custom authorizer read it from the membership row.
    # Feeds the ROLE assignment into grant filters. Read ONLY from the flat
    # custom-authorizer context, never from JWT claims, so token content can
    # never add a role's grants. Empty on the Cognito-authorizer path.
    member_role = _authorizer_member_role(event)

    # Extract permissions — Cognito key then custom authorizer key
    permissions_raw = claims.get("custom:permissions") or claims.get("permissions") or ""
    permissions = (
        [p.strip() for p in permissions_raw.split(",") if p.strip()] if permissions_raw else []
    )

    # Extract the serialized metadata_grants. The
    # custom Lambda authorizer injects it as the ``metadataGrants`` context field
    # (a JSON-array string of the principal's effective grants); the Cognito
    # authorizer emits nothing, so this defaults to "" (parsed → [] by the
    # RequestContext.metadata_grants property, deny-by-default). Kept verbatim so
    # the effective-capabilities ETag can hash the exact bytes. Follow the same
    # extraction pattern as teams/permissions — read straight off the authorizer
    # context claims dict.
    metadata_grants_json = claims.get("metadataGrants") or ""

    # Source IP
    forwarded = headers_lower.get("x-forwarded-for", "")
    source_ip = forwarded.split(",")[0].strip() if forwarded else ""
    if not source_ip:
        identity = event.get("requestContext", {}).get("identity", {})
        source_ip = identity.get("sourceIp", "") if identity else ""

    return RequestContext(
        tenant_id=tenant_id,
        user_id=user_id,
        email=email,
        correlation_id=correlation_id,
        request_id=request_id,
        teams=teams,
        member_role=member_role,
        permissions=permissions,
        # Tenant admin is a scope, never a team name: teams can be named
        # anything (ML-001 granted admin to anyone in a group called "Admins").
        is_admin="*:*" in permissions,
        source_ip=source_ip,
        user_agent=headers_lower.get("user-agent", ""),
        # Observability label only (guarded metric dimension). Empty when
        # unset — never a fake "dev" that mislabels another environment.
        environment=os.environ.get("ENVIRONMENT", ""),
        raw_claims=claims,
        principal_type=principal_type,
        principal_id=principal_id,
        metadata_grants_json=metadata_grants_json,
        actor_kind=_authorizer_actor_kind(event),
        **_gateway_run(claims),
    )


def _gateway_run(claims: dict[str, Any]) -> dict[str, str]:
    """The run facts the custom authorizer put in its context for a gateway call.

        Present only when the authorizer admitted a gateway delegated call
        (``actingService`` is the gateway client); a person's token or another
        service's call carries none, and no request header is read for them
    .
    """
    acting = str(claims.get("actingService") or "")
    if not acting:
        return {}
    return {
        "acting_service": acting,
        "agent_invocation_id": str(claims.get("runId") or ""),
        "agent_id": str(claims.get("agentId") or ""),
        "agent_version": str(claims.get("agentVersion") or ""),
        "agent_session_id": str(claims.get("agentSessionId") or ""),
        "agent_run_kind": str(claims.get("runKind") or ""),
    }


def _capture_response_enabled() -> bool:
    """Whether the function lets X-Ray see its (redacted) response summary.

    ``POWERTOOLS_TRACER_CAPTURE_RESPONSE=false`` was the opt-out from Powertools'
    raw capture (the assets API sets it); it now opts out of the redacted summary
    too, so a function that chose to keep responses out of X-Ray still does.
    """
    return os.environ.get("POWERTOOLS_TRACER_CAPTURE_RESPONSE", "true").strip().lower() not in (
        "false",
        "0",
        "no",
        "off",
    )


def _traced(
    tracer: Tracer, wrapped: Callable, *, capture_request: bool
) -> Callable[[Any, Any], Any]:
    """``tracer.capture_lambda_handler`` with explicit, redacted metadata.

    Powertools' own capture would put the raw return value (an API response body
    with presigned URLs, often over the segment size limit) into the trace, so it
    is turned off and :mod:`shared_utilities.trace_capture` summaries are put on
    the same ``## handler`` subsegment instead. ``capture_error`` keeps its default.
    A metadata failure is swallowed: a trace is never worth a 5xx.
    """

    @wraps(wrapped)
    def inner(event: Any, context: Any) -> Any:
        # A disabled tracer (tests, local runs) drops metadata, so do not build it.
        tracing = getattr(tracer, "disabled", False) is not True
        if tracing and capture_request:
            with suppress(Exception):
                tracer.put_metadata(key="handler_request", value=request_summary(event))
        # A warm container keeps module state: an earlier invocation's request to keep its
        # response out of the trace must not carry over to this one.
        reset_omit_response_body()
        response = wrapped(event, context)
        if tracing and _capture_response_enabled():
            with suppress(Exception):
                tracer.put_metadata(key="handler_response", value=response_summary(response))
        return response

    return tracer.capture_lambda_handler(inner, capture_response=False)


def api_middleware(
    logger: Logger,
    tracer: Tracer,
    metrics: Metrics,
    *,
    log_event: bool | None = None,
) -> Callable:
    """Decorator that combines Powertools decorators with request context setup.

    Replaces the standard 3-decorator stack:
        @logger.inject_lambda_context(...)
        @tracer.capture_lambda_handler(capture_response=False)
        @metrics.log_metrics(capture_cold_start_metric=True)

    And adds:
        - Request context population (tenant, user, correlation)
        - Logger enrichment with tenant_id, user_id, correlation_id
        - X-Ray annotations for trace filtering
        - Redacted, size-capped ``handler_request`` / ``handler_response`` trace
          metadata in place of Powertools' raw response capture (see
          :mod:`shared_utilities.trace_capture`)
        - One allowlisted access record per request (``request_completed``)
        - Credential redaction on every record the logger writes
        - Automatic context cleanup

    Request logging is allowlist-first. The raw API Gateway event carries the
    ``Authorization`` header and the request body (passwords, API keys, client
    secrets), so it is NOT logged by default. What every request gets instead is
    :func:`_access_record` — method, route template, status, latency, ids and the
    envelope error code — which is built field by field and reads no body field and
    one header only: ``X-Space-Id``, kept as ``space_id`` when it is a well-formed
    Space id (see :func:`_space_id_claim`). :func:`install_log_redaction` is the backstop for
    anything else a handler logs.

    Args:
        logger: Powertools Logger instance.
        tracer: Powertools Tracer instance.
        metrics: Powertools Metrics instance.
        log_event: Whether to also log the raw incoming event. ``None`` (the
            default) defers to ``POWERTOOLS_LOGGER_LOG_EVENT``, which is off unless
            an operator sets it for a debugging session; even then the event goes
            through redaction. ``False`` forces it off regardless of that variable —
            use it for routes whose bodies carry credentials.

    Returns:
        Decorator function.

    Usage:
        logger = Logger()
        tracer = Tracer()
        metrics = Metrics()

        @api_middleware(logger, tracer, metrics)
        def lambda_handler(event, context):
            return app.resolve(event, context)
    """

    def decorator(func: Callable) -> Callable:
        # Redact before anything can be logged — including the cold-start event
        # log when an operator has turned POWERTOOLS_LOGGER_LOG_EVENT on.
        install_log_redaction(logger)

        # Apply Powertools decorators in reverse order (innermost first)
        wrapped = func

        # Metrics (innermost)
        wrapped = metrics.log_metrics(capture_cold_start_metric=True)(wrapped)

        # Tracer: no raw response capture; redacted summaries instead.
        wrapped = _traced(tracer, wrapped, capture_request=True)

        # Logger (outermost Powertools decorator)
        wrapped = logger.inject_lambda_context(
            correlation_id_path=correlation_paths.API_GATEWAY_REST,
            log_event=log_event,
        )(wrapped)

        @wraps(func)
        def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
            started = time.perf_counter()
            response: Any = None
            raised: str | None = None
            try:
                # Build and set request context
                ctx = _build_request_context(event)
                set_request_context(ctx)

                # Tenant validation — no USER path is exempt. Every API
                # handler partitions data by tenant, so a user request that
                # reaches the business handler without a usable tenant_id can
                # only produce a cross-tenant read/write or an unpartitioned
                # key. Fail closed here, before any handler code runs.
                #
                # Two structural exceptions, both IAM boundaries rather than
                # JWT surfaces:
                # * ``/internal/*`` routes — wired AWS_IAM at API Gateway
                #   with a resource policy pinning the calling role.
                # * ``principal_type == "service"`` — the custom authorizer's
                #   SigV4/service-principal context (no tenant claim exists;
                #   e.g. templates publish/hydrate). These handlers verify
                #   the payload tenant server-side against the owning record.
                # * an AWS_IAM method — API Gateway verified the SigV4 signature
                #   and no authorizer ran, so the request carries no authorizer
                #   context and ``requestContext.identity.userArn`` names the
                #   signer (API Gateway sets it only for IAM-authorized methods).
                #   The handler binds the caller from that identity itself (the
                #   agents routes, the teams agents reads).
                path = str(event.get("path", "") or "")
                request_context = event.get("requestContext") or {}
                sigv4_verified = not request_context.get("authorizer") and bool(
                    (request_context.get("identity") or {}).get("userArn")
                )
                is_iam_boundary = (
                    path.startswith("/internal/")
                    or "/internal/" in path
                    or ctx.principal_type == "service"
                    or sigv4_verified
                )
                # A first-tenant bootstrap route (accepting your own invitation).
                # Decided once, by the custom authorizer, against its
                # route_permissions.TENANTLESS_ROUTES — never re-derived here.
                is_tenantless_route = _authorizer_admitted_tenantless(event)
                if (
                    not (ctx.tenant_id or "").strip()
                    and not is_iam_boundary
                    and not is_tenantless_route
                ):
                    from shared_utilities.exceptions import (
                        ForbiddenError,
                    )

                    logger.warning(
                        "Rejecting request without valid tenant context",
                        extra={
                            "path": path,
                            "http_method": event.get("httpMethod", ""),
                        },
                    )
                    raise ForbiddenError("Valid tenant context required")

                # Enrich logger with request context
                logger.append_keys(
                    tenant_id=ctx.tenant_id,
                    user_id=ctx.user_id,
                    correlation_id=ctx.correlation_id,
                    request_id=ctx.request_id,
                )

                # Add X-Ray annotations for trace filtering
                try:
                    if ctx.tenant_id:
                        tracer.put_annotation("tenant_id", ctx.tenant_id)
                    if ctx.user_id:
                        tracer.put_annotation("user_id", ctx.user_id)
                except Exception:
                    pass  # X-Ray not available (direct invoke or tracing disabled)

                # Call the wrapped handler (with Powertools decorators)
                response = wrapped(event, context)

                # Inject correlation headers into response
                if isinstance(response, dict) and "headers" in response:
                    response["headers"]["X-Correlation-Id"] = ctx.correlation_id
                    response["headers"]["X-Request-Id"] = ctx.request_id

                return response
            except BaseException as exc:
                raised = type(exc).__name__
                raise
            finally:
                _log_access_record(logger, event, response, started, raised)
                clear_request_context()

        return handler

    return decorator


def _envelope_error_code(response: Any) -> str | None:
    """The ``error.code`` of an error envelope, or None. Never returns the message."""
    if not isinstance(response, dict) or int(response.get("statusCode") or 0) < 400:
        return None
    body = response.get("body")
    if not isinstance(body, str) or not body.startswith("{"):
        return None
    try:
        error = json.loads(body).get("error")
    except (ValueError, AttributeError):
        return None
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) else None


SPACE_ID_HEADER = "x-space-id"


def _space_id_claim(event: dict[str, Any]) -> str | None:
    """The caller's claimed Space id, or None unless it is a well-formed id.

    The header is the caller's claim, not proof: nothing decides on it. The one value let
    into the log is a string that fullmatches the Space id pattern and is at most 32
    characters. Anything else yields None, so no part of a raw value is ever logged.
    """
    headers = event.get("headers")
    if not isinstance(headers, dict):
        return None
    for name, value in headers.items():
        if isinstance(name, str) and name.lower() == SPACE_ID_HEADER:
            if (
                isinstance(value, str)
                and len(value) <= SPACE_ID_MAX_LENGTH
                and SPACE_ID_RE.fullmatch(value)
            ):
                return value
            return None
    return None


def _access_record(
    event: dict[str, Any], response: Any, started: float, raised: str | None = None
) -> dict[str, Any]:
    """The per-request access record — ALLOWLIST ONLY.

    Every field is named here; nothing is copied from the event wholesale. In
    particular no header value (the one exception is ``space_id``: the ``X-Space-Id``
    claim, kept only when it is a well-formed Space id), query string, path parameter or
    body field is read: ``route`` is the API Gateway resource template (``/me/{proxy+}``), not the
    concrete path, and sizes are reported instead of content. Adding a field means
    deciding, here and in review, that it can never hold a credential.

    Called from ``finally``, so the request context may already describe a
    rejected request (no tenant) — or be absent if the handler raised before it
    was set, in which case the ids come back empty. When the handler RAISED there
    is no response and so no status: ``status_code`` is None and ``exception``
    names the type (the type only — an exception message can quote a payload).
    """
    from shared_utilities.request_context import get_request_context

    ctx = get_request_context()
    space_id = _space_id_claim(event)
    status = response.get("statusCode") if isinstance(response, dict) else None
    body = response.get("body") if isinstance(response, dict) else None
    return {
        "http_method": event.get("httpMethod", ""),
        "route": event.get("resource", ""),
        "status_code": status,
        "error_code": _envelope_error_code(response),
        "exception": raised,
        "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        "request_bytes": len(event.get("body") or ""),
        "response_bytes": len(body) if isinstance(body, str) else 0,
        "principal_type": ctx.principal_type,
        "principal_id": ctx.principal_id,
        "tenant_id": ctx.tenant_id,
        "request_id": ctx.request_id,
        "correlation_id": ctx.correlation_id,
        **({"space_id": space_id} if space_id else {}),
    }


def _log_access_record(
    logger: Logger, event: Any, response: Any, started: float, raised: str | None
) -> None:
    """Write the access record. Logging must never fail or alter the response."""
    try:
        if isinstance(event, dict):
            record = _access_record(event, response, started, raised)
            logger.info("request_completed", extra=record)
    except Exception:  # an access log line is never worth a 5xx
        pass


def background_middleware(
    logger: Logger,
    tracer: Tracer,
    metrics: Metrics,
    *,
    log_event: bool | None = None,
) -> Callable:
    """Middleware for background Lambda handlers (SQS, S3, EventBridge).

    Similar to api_middleware but doesn't extract JWT claims or set
    API-specific context. Sets correlation ID from event metadata.

    The raw event is NOT logged by default: worker events carry emails, names
    and other payload fields (``UserCreated``, ``TenantDeletionRequested``), so
    logging every one would copy them into CloudWatch. Same contract as
    :func:`api_middleware`: credential redaction is installed on the logger, and
    X-Ray gets a redacted ``handler_response`` summary instead of the raw return
    value.

    Args:
        logger: Powertools Logger instance.
        tracer: Powertools Tracer instance.
        metrics: Powertools Metrics instance.
        log_event: Whether to log the raw incoming event. ``None`` (the default)
            defers to ``POWERTOOLS_LOGGER_LOG_EVENT``, off unless an operator sets
            it to debug; even then the event goes through redaction. ``False``
            forces it off.

    Returns:
        Decorator function.
    """

    def decorator(func: Callable) -> Callable:
        install_log_redaction(logger)
        wrapped = func
        wrapped = metrics.log_metrics(capture_cold_start_metric=True)(wrapped)
        # No raw response capture; a redacted summary instead. A worker event is
        # not an API request, so no request summary.
        wrapped = _traced(tracer, wrapped, capture_request=False)
        wrapped = logger.inject_lambda_context(log_event=log_event)(wrapped)

        @wraps(func)
        def handler(event: dict[str, Any], context: LambdaContext) -> Any:
            try:
                correlation_id = str(uuid.uuid4())

                # Try to extract correlation from EventBridge detail
                # publish_event() serializes via asdict() → snake_case field names,
                # but accept camelCase as a fallback for any legacy producers.
                detail = event.get("detail", {})
                if isinstance(detail, dict):
                    correlation_id = (
                        detail.get("correlation_id")
                        or detail.get("correlationId")
                        or correlation_id
                    )

                ctx = RequestContext(
                    correlation_id=correlation_id,
                    request_id=str(uuid.uuid4()),
                    # Observability label only — empty when unset, never a
                    # fake "dev" that mislabels another environment.
                    environment=os.environ.get("ENVIRONMENT", ""),
                )
                set_request_context(ctx)

                logger.append_keys(
                    correlation_id=ctx.correlation_id,
                    request_id=ctx.request_id,
                )

                return wrapped(event, context)
            finally:
                clear_request_context()

        return handler

    return decorator
