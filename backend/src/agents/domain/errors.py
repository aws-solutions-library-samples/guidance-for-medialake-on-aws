"""Agent Fabric error codes and the typed state-machine refusal.

``FabricErrorCode`` is the Fabric's machine-readable error vocabulary. It mirrors
``contracts/agent-fabric/vocabulary.schema.json#/$defs/FabricErrorCode`` exactly
and adds ``SERVER_LIMIT_REACHED``, the 409 returned past a server/target
limit. The enum is validated member-for-member against the contract by the
contract suite; keep the two in sync.

Pure Python, zero AWS imports (AGENTS.md domain rule).
"""

from __future__ import annotations

from enum import Enum
from typing import Any


class FabricErrorCode(str, Enum):
    """The Agent Fabric error vocabulary (Error codes).

    The members through ``NO_HEALTHY_DEPLOYMENT`` match
    ``contracts/agent-fabric/vocabulary.schema.json#/$defs/FabricErrorCode`` one
    to one. ``SERVER_LIMIT_REACHED`` is added on top of the contract.
    """

    MODEL_NOT_ALLOWED = "MODEL_NOT_ALLOWED"
    RUN_NOT_OPEN = "RUN_NOT_OPEN"
    SELECTION_CONFLICT = "SELECTION_CONFLICT"
    POLICY_CONFLICT = "POLICY_CONFLICT"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    APPROVAL_REJECTED = "APPROVAL_REJECTED"
    APPROVAL_EXPIRED = "APPROVAL_EXPIRED"
    INTERRUPT_NOT_OPEN = "INTERRUPT_NOT_OPEN"
    NOT_APPROVER = "NOT_APPROVER"
    AUTHORIZATION_REQUIRED = "AUTHORIZATION_REQUIRED"
    TOOL_QUARANTINED = "TOOL_QUARANTINED"
    POLICY_DENIED = "POLICY_DENIED"
    DELEGATION_DENIED = "DELEGATION_DENIED"
    LIMIT_EXCEEDED = "LIMIT_EXCEEDED"
    SEQUENCE_GAP = "SEQUENCE_GAP"
    IDEMPOTENCY_MISMATCH = "IDEMPOTENCY_MISMATCH"
    ACTOR_MISMATCH = "ACTOR_MISMATCH"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    NO_HEALTHY_DEPLOYMENT = "NO_HEALTHY_DEPLOYMENT"
    # A registration past a server or target limit.
    SERVER_LIMIT_REACHED = "SERVER_LIMIT_REACHED"


class SharedErrorCode(str, Enum):
    """The ``shared_utilities.exceptions.ErrorCodes`` values the Fabric returns.

    The API's ``Error.code`` is "shared_utilities codes plus FabricErrorCode", and its
    responses name them: BadRequest is VALIDATION_ERROR, Forbidden is FORBIDDEN,
    NotFound is NOT_FOUND, Conflict includes CONFLICT, Unavailable is
    SERVICE_UNAVAILABLE. Spelled here, not imported, so the domain stays free of
    the layer; ``test_errors.py`` checks each value against the layer.
    """

    VALIDATION_ERROR = "VALIDATION_ERROR"
    FORBIDDEN = "FORBIDDEN"
    NOT_FOUND = "NOT_FOUND"
    CONFLICT = "CONFLICT"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    UNPROCESSABLE_ENTITY = "UNPROCESSABLE_ENTITY"
    RATE_LIMITED = "RATE_LIMITED"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"


ErrorCode = FabricErrorCode | SharedErrorCode

# The HTTP status a code answers with when the raiser does not say. A code that answers with more than one status (POLICY_DENIED is a
# 403 on the API and an MCP error result on the gateway) is given explicitly.
DEFAULT_HTTP_STATUS: dict[ErrorCode, int] = {
    SharedErrorCode.VALIDATION_ERROR: 400,
    SharedErrorCode.FORBIDDEN: 403,
    SharedErrorCode.NOT_FOUND: 404,
    SharedErrorCode.CONFLICT: 409,
    SharedErrorCode.PAYLOAD_TOO_LARGE: 413,
    SharedErrorCode.UNPROCESSABLE_ENTITY: 422,
    SharedErrorCode.RATE_LIMITED: 429,
    SharedErrorCode.SERVICE_UNAVAILABLE: 503,
    FabricErrorCode.MODEL_NOT_ALLOWED: 422,
    FabricErrorCode.RUN_NOT_OPEN: 409,
    FabricErrorCode.SELECTION_CONFLICT: 409,
    FabricErrorCode.POLICY_CONFLICT: 409,
    FabricErrorCode.APPROVAL_REQUIRED: 409,
    FabricErrorCode.APPROVAL_REJECTED: 409,
    FabricErrorCode.APPROVAL_EXPIRED: 409,
    FabricErrorCode.INTERRUPT_NOT_OPEN: 409,
    FabricErrorCode.NOT_APPROVER: 403,
    FabricErrorCode.AUTHORIZATION_REQUIRED: 409,
    FabricErrorCode.TOOL_QUARANTINED: 409,
    FabricErrorCode.POLICY_DENIED: 403,
    FabricErrorCode.DELEGATION_DENIED: 403,
    FabricErrorCode.LIMIT_EXCEEDED: 409,
    FabricErrorCode.SEQUENCE_GAP: 409,
    FabricErrorCode.IDEMPOTENCY_MISMATCH: 409,
    FabricErrorCode.ACTOR_MISMATCH: 403,
    FabricErrorCode.METHOD_NOT_ALLOWED: 405,
    FabricErrorCode.NO_HEALTHY_DEPLOYMENT: 503,
    FabricErrorCode.SERVER_LIMIT_REACHED: 409,
}


class FabricError(Exception):
    """Base for every agents-domain refusal.

    Carries what an API or gateway surface renders: the machine ``code``, the
    ``http_status`` (from ``DEFAULT_HTTP_STATUS`` unless given), ``details``
    for ``error.details`` (for example ``current`` on a version conflict) and
    ``retryable``.
    """

    def __init__(
        self,
        code: ErrorCode,
        message: str = "",
        *,
        http_status: int | None = None,
        details: dict[str, Any] | None = None,
        retryable: bool = False,
    ) -> None:
        if not isinstance(code, (FabricErrorCode, SharedErrorCode)):
            raise TypeError(f"not an agents error code: {code!r}")
        self.code = code
        self.message = message or code.value
        self.http_status = http_status if http_status is not None else DEFAULT_HTTP_STATUS[code]
        self.details = details or {}
        self.retryable = retryable
        super().__init__(self.message)


class ForbiddenError(FabricError):
    """403 FORBIDDEN: the caller fails a permission or owner check."""

    def __init__(self, message: str = "forbidden", **kwargs: Any) -> None:
        super().__init__(SharedErrorCode.FORBIDDEN, message, **kwargs)


class NotFoundError(FabricError):
    """404 NOT_FOUND: missing, another tenant's, or not the caller's."""

    def __init__(self, message: str = "not found", **kwargs: Any) -> None:
        super().__init__(SharedErrorCode.NOT_FOUND, message, **kwargs)


class UnprocessableError(FabricError):
    """422 with the failing field: a body that parses but breaks a rule."""

    def __init__(self, message: str, *, field: str | None = None, **kwargs: Any) -> None:
        details = dict(kwargs.pop("details", None) or {})
        if field is not None:
            details.setdefault("field", field)
        super().__init__(SharedErrorCode.UNPROCESSABLE_ENTITY, message, details=details, **kwargs)


class TransitionRefused(FabricError):
    """A state-machine transition the model does not allow.

    Raised by ``advance_run``, ``advance_interrupt`` and ``advance_action`` when
    the requested move is not a legal edge, or when the subject is already
    terminal (exactly one terminal status, written once). Carries the
    FabricErrorCode an API or gateway surface would return.
    """

    def __init__(
        self,
        code: ErrorCode,
        *,
        from_status: str,
        to_status: str,
        message: str = "",
    ) -> None:
        self.from_status = from_status
        self.to_status = to_status
        detail = message or f"refused transition {from_status} -> {to_status}"
        super().__init__(code, detail)
