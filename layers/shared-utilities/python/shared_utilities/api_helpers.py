"""API handler helpers for Media Lake Lambda functions.

The canonical set of helper functions that every API handler needs.
Eliminates the copy-paste of parse_request_body, json_response,
error_response, get_user_id, and get_tenant_id across handlers.

Usage:
    from shared_utilities.api_helpers import parse_request_body, json_response

    @app.post("/items")
    def create_item():
        request = parse_request_body(app, CreateItemRequest)
        item = repository.create(request)
        return json_response(item, status_code=201)
"""

import contextlib
import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler import (
    APIGatewayRestResolver,
    Response,
    content_types,
)
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from pydantic import BaseModel, ValidationError

from shared_utilities.time_utils import utc_iso


def _json_default(value: Any) -> Any:
    """``json.dumps`` default handler that preserves numeric Decimals.

    Integers round-trip as ``int``, fractional Decimals as ``float`` so API
    responses carrying DynamoDB numbers do not leak as JSON strings. Falls
    back to ``str()`` for any other non-serializable type (datetimes, UUIDs,
    enums, etc.).
    """
    if isinstance(value, Decimal):
        # Preserve integer Decimals as ints; fractional as float.
        return int(value) if value == int(value) else float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, set):
        return list(value)
    return str(value)


#: Meta keys the envelope generates itself, which a caller may never supply.
#:
#: ``requestId`` and ``correlationId`` are only present when the request context
#: carries them, so relying on merge order to protect them would leave the slot free
#: exactly when it is empty — and a forged request id makes a response unjoinable to
#: the request that produced it. ``summary`` has its own dedicated parameter.
_RESERVED_META_KEYS = frozenset({"timestamp", "requestId", "correlationId", "summary"})

logger = Logger(child=True)


def _build_meta(
    app: APIGatewayRestResolver | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a ``meta`` block for response envelopes.

    Priority: RequestContext ➜ ``app`` fallback ➜ timestamp-only.

    Args:
        app: Optional Powertools resolver (used when RequestContext is empty).
        extra: Additional meta fields to merge in.

    Returns:
        Meta dict with at least ``timestamp``.
    """
    from shared_utilities.request_context import get_request_context

    meta: dict[str, Any] = {"timestamp": utc_iso()}

    ctx = get_request_context()
    if ctx.request_id:
        meta["requestId"] = ctx.request_id
    if ctx.correlation_id:
        meta["correlationId"] = ctx.correlation_id

    # Fallback to app when context is not populated
    if "requestId" not in meta and app is not None:
        with contextlib.suppress(AttributeError):
            meta["requestId"] = app.current_event.request_context.request_id

    if extra:
        meta.update(extra)

    return meta


def parse_request_body(app: APIGatewayRestResolver, model: type[BaseModel]) -> BaseModel:
    """Parse and validate request body against a Pydantic model.

    Args:
        app: The APIGatewayRestResolver instance.
        model: Pydantic model class to validate against.

    Returns:
        Validated model instance.

    Raises:
        BadRequestError: If validation fails, with field-level detail.
    """
    try:
        body = app.current_event.json_body or {}
        return model.model_validate(body)
    except ValidationError as e:
        raise BadRequestError(_validation_message(e.errors())) from None


#: How many field errors one 400 names. Enough to cover a request missing several
#: required fields (tenant delete needs three confirmations), short enough to read.
_MAX_REPORTED_ERRORS = 5


def _validation_message(errors: list) -> str:
    """Every failing field in one message, so a caller fixes them in one round trip.

    Naming only the first failure made a request missing three fields take three
    attempts, each 400 revealing the next one. A single error reads exactly as before.
    """
    parts = []
    for err in errors[:_MAX_REPORTED_ERRORS]:
        field = ".".join(str(loc) for loc in err.get("loc", []))
        message = err.get("msg", "Validation failed")
        parts.append(f"{field}: {message}" if field else message)
    if len(errors) > _MAX_REPORTED_ERRORS:
        parts.append(f"and {len(errors) - _MAX_REPORTED_ERRORS} more")
    return "; ".join(parts) or "Validation failed"


def json_response(
    data: BaseModel | dict | list,
    status_code: int = 200,
    *,
    include_meta: bool = True,
    app: APIGatewayRestResolver | None = None,
    meta: dict[str, Any] | None = None,
    convert_case: bool = True,
    preserve_keys: frozenset[str] | set[str] | None = None,
) -> Response:
    """Create a JSON response with standard envelope.

    All dict keys in ``data`` are automatically converted from
    ``snake_case`` to ``camelCase`` at the API boundary so frontend
    consumers only ever see camelCase (set ``convert_case=False`` to
    opt out for payloads that are already camelCase, e.g. when
    serializing a Pydantic model with ``alias_generator=to_camel``).

    Args:
        data: Response data (Pydantic model, dict, or list).
        status_code: HTTP status code.
        include_meta: Whether to include meta block with timestamp.
        app: Optional resolver for request ID in meta.
        meta: Extra meta fields to merge with auto-populated meta.
        convert_case: Convert snake_case dict keys to camelCase.
            Pydantic models are already emitted via ``by_alias=True``
            so the conversion is skipped for them regardless of this
            flag.
        preserve_keys: Dict keys whose values are opaque user data that
            must NOT be case-converted (see :func:`to_camel_case_dict`).

    Returns:
        API Gateway Response object.
    """
    if isinstance(data, BaseModel):
        # Pydantic's own alias generator handles casing — skip the
        # recursive converter so field-level overrides (e.g. custom
        # ``serialization_alias``) are respected.
        response_data = data.model_dump(mode="json", by_alias=True, exclude_none=True)
    else:
        response_data = (
            to_camel_case_dict(data, preserve_keys=preserve_keys) if convert_case else data
        )

    # Enforce data-is-always-object invariant: wrap lists in {"items": ...}
    if isinstance(response_data, list):
        response_data = {"items": response_data}

    body: dict[str, Any] = {
        "data": response_data,
    }

    if include_meta:
        body["meta"] = _build_meta(app=app, extra=meta)

    return Response(
        status_code=status_code,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps(body, default=_json_default),
    )


def paginated_response(
    items: list[Any],
    *,
    next_cursor: str | None = None,
    has_more: bool | None = None,
    page_size: int | None = None,
    app: APIGatewayRestResolver | None = None,
    convert_case: bool = True,
    preserve_keys: frozenset[str] | set[str] | None = None,
    summary: dict[str, Any] | None = None,
    extra_meta: dict[str, Any] | None = None,
) -> Response:
    """Create a paginated JSON response matching the frontend ``ApiListResponse``.

    Like :func:`json_response`, dict keys in each item are converted
    from ``snake_case`` to ``camelCase`` by default so the frontend
    never sees snake_case. Set ``convert_case=False`` when the caller
    has already emitted camelCase (e.g. via Pydantic aliases).

    Output format::

        {
            "data": {
                "items": [...],
                "pagination": {
                    "nextCursor": "..." | null,
                    "hasMore": true | false,
                    "pageSize": 20
                }
            },
            "meta": { "timestamp": "...", "requestId": "...", "correlationId": "..." }
        }

    Args:
        items: List of items for the current page.
        next_cursor: Opaque cursor for the next page, or ``None``.
        has_more: Whether more pages exist. Defaults to ``next_cursor is not None``.
        page_size: Requested page size.
        app: Optional resolver for request ID in meta.
        convert_case: Convert snake_case item keys to camelCase.
        preserve_keys: Dict keys whose values are opaque user data that
            must NOT be case-converted (see :func:`to_camel_case_dict`).
        summary: Optional whole-collection counts for the listing (summary-style
            ``meta.summary`` — e.g. status tallies backing sidebar badges and
            stats tiles, so every count surface shares the list's source).
            Keys are camelCased; ``None`` omits the field.
        extra_meta: Additional response-level metadata, camelCased. Used for facts
            about the RESPONSE rather than the items — the tiered invocation reads
            report which storage tier answered here, because a caller that has to
            infer that from whether the list came back empty cannot tell "nothing
            happened" from "this tier no longer holds it". Merged under the
            generated keys, so it cannot overwrite ``requestId`` or ``timestamp``.

    Returns:
        API Gateway ``Response`` object.
    """
    if has_more is None:
        has_more = next_cursor is not None

    # Pydantic models serialize through their own alias generator (camelCase)
    # — without this they'd hit ``json.dumps``'s ``str()`` fallback and leak
    # as repr strings.
    normalized_items = [
        item.model_dump(mode="json", by_alias=True, exclude_none=True)
        if isinstance(item, BaseModel)
        else item
        for item in items
    ]

    converted_items = (
        to_camel_case_dict(normalized_items, preserve_keys=preserve_keys)
        if convert_case
        else normalized_items
    )

    pagination: dict[str, Any] = {
        "nextCursor": next_cursor,
        "hasMore": has_more,
    }
    if page_size is not None:
        pagination["pageSize"] = page_size

    meta = _build_meta(app=app)
    if summary is not None:
        meta = {**meta, "summary": to_camel_case_dict(summary)}
    if extra_meta:
        # Reserved keys are stripped by NAME, not merged under. Merge order alone is
        # not enough: ``requestId`` and ``correlationId`` are only present when the
        # request context carries them, so an absent one would leave the slot free and
        # a caller could supply a request id that never existed — making the logs
        # unjoinable to the request that produced them. Dropped rather than raised,
        # because a metadata mistake must not turn a working list endpoint into a 500.
        supplied = to_camel_case_dict(extra_meta)
        forged = sorted(set(supplied) & _RESERVED_META_KEYS)
        if forged:
            logger.warning(
                "Ignoring reserved meta keys supplied by caller",
                extra={"reserved_keys": forged},
            )
        meta = {
            **{k: v for k, v in supplied.items() if k not in _RESERVED_META_KEYS},
            **meta,
        }
    body: dict[str, Any] = {
        "data": {
            "items": converted_items,
            "pagination": pagination,
        },
        "meta": meta,
    }

    return Response(
        status_code=200,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps(body, default=_json_default),
    )


def error_response(
    status_code: int,
    code: str,
    message: str,
    field: str | None = None,
    details: list[dict[str, Any]] | None = None,
) -> Response:
    """Create a standardized error response.

    Args:
        status_code: HTTP status code.
        code: Machine-readable error code (e.g., ``"VALIDATION_ERROR"``).
        message: Human-readable error message.
        field: Optional field name — creates a single-entry details list.
        details: Optional list of ``{"field": ..., "message": ...}`` dicts.

    Returns:
        API Gateway Response object.
    """
    error: dict[str, Any] = {
        "code": code,
        "message": message,
    }

    # ``field`` shorthand → single-entry details list
    if field:
        error["details"] = [{"field": field, "message": message}]
    elif details:
        error["details"] = details

    body: dict[str, Any] = {
        "error": error,
        "meta": _build_meta(),
    }

    return Response(
        status_code=status_code,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps(body, default=_json_default),
    )


def no_content_response() -> Response:
    """Create a 204 No Content response.

    Returns:
        API Gateway Response with empty body.
    """
    return Response(
        status_code=204,
        content_type=content_types.APPLICATION_JSON,
        body="",
    )


def get_jwt_claims(app: APIGatewayRestResolver) -> dict[str, Any]:
    """Extract JWT claims from the API Gateway authorizer context.

    Supports both Cognito authorizer (claims in authorizer.claims)
    and custom Lambda authorizer (claims in authorizer directly).

    Args:
        app: The APIGatewayRestResolver instance.

    Returns:
        JWT claims dictionary.
    """
    authorizer = app.current_event.request_context.authorizer
    if not authorizer:
        return {}

    # Cognito authorizer puts claims under "claims" key
    if "claims" in authorizer:
        return authorizer["claims"]

    # Custom Lambda authorizer may put claims at top level
    # or under "jwt" for HTTP API
    if "jwt" in authorizer:
        return authorizer["jwt"].get("claims", {})

    return dict(authorizer)


def get_user_id(app: APIGatewayRestResolver) -> str:
    """Extract user ID (sub claim) from JWT.

    Args:
        app: The APIGatewayRestResolver instance.

    Returns:
        User ID string, or "anonymous" if not found.
    """
    claims = get_jwt_claims(app)
    return claims.get("sub", "anonymous")


def get_tenant_id(app: APIGatewayRestResolver) -> str:
    """Extract tenant ID from JWT custom claim.

    Args:
        app: The APIGatewayRestResolver instance.

    Returns:
        Tenant ID string, or "default" if not found.
    """
    claims = get_jwt_claims(app)
    return claims.get("custom:tenant_id", "default")


def get_header(
    app: APIGatewayRestResolver,
    name: str,
    default: str | None = None,
) -> str | None:
    """Get a request header value (case-insensitive).

    Args:
        app: The APIGatewayRestResolver instance.
        name: Header name.
        default: Default value if header not found.

    Returns:
        Header value or default.
    """
    return app.current_event.get_header_value(name) or default


def get_client_ip(app: APIGatewayRestResolver) -> str:
    """Extract client IP from X-Forwarded-For or source IP.

    Args:
        app: The APIGatewayRestResolver instance.

    Returns:
        Client IP address string.
    """
    forwarded = app.current_event.get_header_value("X-Forwarded-For")
    if forwarded:
        # X-Forwarded-For contains: client, proxy1, proxy2
        return forwarded.split(",")[0].strip()

    identity = app.current_event.request_context.identity
    if identity:
        return getattr(identity, "source_ip", "") or ""

    return ""


def get_user_agent(app: APIGatewayRestResolver) -> str:
    """Extract User-Agent header from request.

    Args:
        app: The APIGatewayRestResolver instance.

    Returns:
        User-Agent string or empty string.
    """
    return app.current_event.get_header_value("User-Agent") or ""


def require_self_access(
    app: APIGatewayRestResolver,
    target_user_id: str,
) -> None:
    """Verify the caller can access the target user's resources.

    Raises a 403 error response if the JWT sub doesn't match
    the target user ID.

    Args:
        app: The APIGatewayRestResolver instance.
        target_user_id: User ID from path parameter.

    Raises:
        ForbiddenError: If access is denied (handled by exception_handlers).
    """
    caller_id = get_user_id(app)
    # Fail closed: any mismatch is denied, INCLUDING the ``"anonymous"`` sentinel
    # get_user_id() returns when no verified ``sub`` is present. The previous
    # ``and caller_id != "anonymous"`` carve-out let a caller with no verified
    # identity access an arbitrary target user's resources.
    if caller_id != target_user_id:
        from shared_utilities.exceptions import ForbiddenError

        raise ForbiddenError("Access denied: cannot access another user's resources")


# ---------------------------------------------------------------------------
# Context-based extraction helpers (no ``app`` required)
# ---------------------------------------------------------------------------


def get_user_id_from_context() -> str:
    """Get user ID from the current :class:`RequestContext`.

    Returns:
        User ID, or ``"anonymous"`` if not available.
    """
    from shared_utilities.request_context import get_request_context

    ctx = get_request_context()
    return ctx.user_id or "anonymous"


def get_tenant_id_from_context() -> str:
    """Get tenant ID from the current :class:`RequestContext`.

    Returns:
        Tenant ID, or ``"default"`` if not available.
    """
    from shared_utilities.request_context import get_request_context

    ctx = get_request_context()
    return ctx.tenant_id or "default"


# ---------------------------------------------------------------------------
# Case conversion helpers
# ---------------------------------------------------------------------------


def _snake_to_camel_key(key: str) -> str:
    """Convert a single snake_case key to camelCase.

    Leading/trailing underscores and double underscores are preserved
    so internal/reserved keys (``__meta``, ``_private``) round-trip
    correctly.
    """
    if not key or "_" not in key:
        return key
    # Preserve leading underscores
    leading = len(key) - len(key.lstrip("_"))
    body = key[leading:]
    if "_" not in body:
        return key
    parts = body.split("_")
    head = parts[0]
    tail = "".join(p[:1].upper() + p[1:] for p in parts[1:] if p)
    return ("_" * leading) + head + tail


def to_camel_case_dict(data: Any, *, preserve_keys: frozenset[str] | set[str] | None = None) -> Any:
    """Recursively convert all dict keys from snake_case to camelCase.

    Applies to nested dicts and lists. Non-dict values are returned
    unchanged. Safe to call on any JSON-serializable payload — used at
    the API response boundary to hand camelCase payloads to frontends
    while keeping the Python domain layer in snake_case.

    Args:
        data: The value to convert. May be a dict, list, or any JSON-
            compatible scalar.
        preserve_keys: Dict keys whose *values* are opaque user data and
            must round-trip verbatim (e.g. pipeline node ``configuration``
            payloads keyed by manifest field names). The key itself is
            still converted; the subtree below it is left untouched.

    Returns:
        The same value with all dict keys converted to camelCase.
    """
    if isinstance(data, dict):
        return {
            _snake_to_camel_key(k): (
                v
                if preserve_keys and k in preserve_keys
                else to_camel_case_dict(v, preserve_keys=preserve_keys)
            )
            for k, v in data.items()
        }
    if isinstance(data, list):
        return [to_camel_case_dict(item, preserve_keys=preserve_keys) for item in data]
    return data


def _camel_to_snake_key(key: str) -> str:
    """Convert a single camelCase or PascalCase key to snake_case.

    Idempotent on strings that are already snake_case. Double underscores
    and leading/trailing underscores are preserved so reserved keys
    (``__meta``, ``_private``) pass through unchanged.
    """
    if not key:
        return key
    # Already snake_case — nothing to do
    if "_" in key and key.lower() == key:
        return key
    result: list[str] = []
    for i, ch in enumerate(key):
        if ch.isupper() and i > 0 and not key[i - 1].isupper():
            result.append("_")
        result.append(ch.lower())
    return "".join(result)


def to_snake_case_dict(data: Any) -> Any:
    """Recursively convert all dict keys from camelCase to snake_case.

    Applies to nested dicts and lists. Non-dict values are returned
    unchanged. Used at the API request boundary so handlers and Pydantic
    models can work in Python-idiomatic snake_case regardless of the
    wire-format casing the client sends.

    Args:
        data: The value to convert. May be a dict, list, or any JSON-
            compatible scalar.

    Returns:
        The same value with all dict keys converted to snake_case.
    """
    if isinstance(data, dict):
        return {_camel_to_snake_key(k): to_snake_case_dict(v) for k, v in data.items()}
    if isinstance(data, list):
        return [to_snake_case_dict(item) for item in data]
    return data
