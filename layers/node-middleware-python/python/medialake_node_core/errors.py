"""Contract error classes + classifier.

The error taxonomy is a **wire contract** defined in
``contracts/errors/error-classes.json``: six named classes with
retryability and backoff parameters. The Python class *names* below are
what Step Functions matches in ``Retry``/``Catch`` ``ErrorEquals``
blocks — Lambda serialises an unhandled exception's class name as the
``errorType``, and the ASL generator (``sfn_generator.py``) emits
per-class retry policy from the same contract file.

Classification (the tables live below and mirror the contract file's
``aliases`` / ``awsErrorCodes`` / ``httpStatus`` / ``classification``):

* An exception that *is already* one of the contract classes is
  re-raised as-is (``classified=True``).
* Known AWS error codes / class names / HTTP statuses map onto a
  contract class (``classified=True``).
* ``KeyError`` / ``TypeError`` / ``AttributeError`` — almost always handler
  bugs — map to :class:`NodePermanentError` with ``classified=False``.
* Everything else maps to :class:`NodeExecutionError` with
  ``classified=False`` — retryable, capped at the platform default of
  3 attempts by the ASL generator ("honestly labeled
  unclassified").

This module is runtime-agnostic (no Lambda / signal imports) so it can
be shared by any executing tier.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "CONTRACT_ERROR_CLASSES",
    "NodeContractError",
    "NodeCredentialError",
    "NodeExecutionError",
    "NodePermanentError",
    "NodeThrottledError",
    "NodeTimeoutError",
    "NodeTransientError",
    "classify_error",
    "http_status_class",
    "raise_for_status",
]


class NodeThrottledError(Exception):
    """Rate-limited / throttled by a downstream service — retry with long backoff."""

    retryable = True


class NodeTransientError(Exception):
    """Temporary infrastructure or dependency failure — retry with standard params."""

    retryable = True


class NodePermanentError(Exception):
    """Deterministic business/input failure — never retried."""

    retryable = False


class NodeTimeoutError(Exception):
    """Execution deadline exceeded (SIGALRM guard or downstream deadline) — retryable."""

    retryable = True


class NodeContractError(Exception):
    """Input/output contract violation — deterministic, never retried."""

    retryable = False


class NodeCredentialError(Exception):
    """Credential/secret resolution or authorization failure — never retried."""

    retryable = False


class NodeExecutionError(Exception):
    """Unclassified catch-all — retryable, capped at the platform default (3).

    Not part of the six-class wire contract; it is the honest label for
    an exception the classifier does not recognise (``classified=False``).
    The ASL generator retries it with the standard transient parameters
    capped at 3 attempts.
    """

    retryable = True


#: The six wire-contract classes, in contract-file order.
CONTRACT_ERROR_CLASSES: tuple[type[Exception], ...] = (
    NodeThrottledError,
    NodeTransientError,
    NodePermanentError,
    NodeTimeoutError,
    NodeContractError,
    NodeCredentialError,
)

# ---------------------------------------------------------------------------
# Classification tables — the same tables as contracts/errors/error-classes.json
# (``aliases`` / ``awsErrorCodes`` / ``httpStatus`` per class, plus the top-level
# ``classification`` block). ``test_error_classification.py`` fails when this
# code and the contract file disagree; the JS middleware has the same test.
# ---------------------------------------------------------------------------

#: Exception *class name* → contract class. Matched against the class and every
#: base class, most specific first, so a subclass of a recognised name classifies
#: the same way. Name-based so this module never imports third-party exception
#: types. Includes the JS spellings (no ``Error`` suffix); they never occur in
#: Python and are listed so both runtimes hold one table.
_NAME_ALIASES: dict[str, type[Exception]] = {
    # NodeThrottledError
    "ThrottlingError": NodeThrottledError,
    "ThrottlingException": NodeThrottledError,
    "TooManyRequestsException": NodeThrottledError,
    "Http429": NodeThrottledError,
    # Pipeline state (medialake_node_core.state): an update that kept conflicting
    # waits like a throttle.
    "StateConflictExhausted": NodeThrottledError,
    # NodeTransientError
    "ConnectionError": NodeTransientError,
    "ServiceUnavailableError": NodeTransientError,
    "Http5xx": NodeTransientError,
    # The Asset Service itself failed (5xx), AFTER HttpClient exhausted its own
    # 5xx backoff. Worth one more attempt at the Step Functions level, because a
    # rolling deploy of the Asset Service outlasts the in-process retry budget.
    "SubjectServiceError": NodeTransientError,
    "EndpointConnectionError": NodeTransientError,
    # ctx.external_http ran out of retries or deadline (a ConnectionError subclass
    # in Python; named so JS agrees).
    "TransientFetchError": NodeTransientError,
    # Pipeline state: a revision conflict that escaped its handler, and a store
    # that was throttled, 5xx, or missing an overflow body twice.
    "StateRevisionConflict": NodeTransientError,
    "StateUnavailable": NodeTransientError,
    # NodePermanentError
    "ValueError": NodePermanentError,
    "NotFoundError": NodePermanentError,
    "UnsupportedMediaError": NodePermanentError,
    "AssetNotFoundError": NodePermanentError,
    # Subject resolution refusals (medialake_node_core.assets). Every one is
    # deterministic for the run: the representation does not exist, is in cold
    # storage pending a restore that takes hours, offers no single entry point,
    # or the caller is not entitled to it. None can succeed on a retry.
    "SubjectUnavailableError": NodePermanentError,
    "SubjectUnresolvedError": NodePermanentError,
    "SubjectArchivedError": NodePermanentError,
    "SubjectAmbiguousError": NodePermanentError,
    "SubjectDeniedError": NodePermanentError,
    "SubjectUnavailable": NodePermanentError,
    "SubjectUnresolved": NodePermanentError,
    "SubjectArchived": NodePermanentError,
    "SubjectAmbiguous": NodePermanentError,
    "SubjectDenied": NodePermanentError,
    "SubjectResolutionError": NodePermanentError,
    # The asset service refused a storage placement or retrieval (asset-storage-tiering):
    # a connector that has not opted in, a read-only bucket, a conflicting change.
    "StorageTierRefusedError": NodePermanentError,
    "StorageTierRefused": NodePermanentError,
    "PurposeForbidden": NodePermanentError,
    # A config reference that cannot resolve resolves the same way every attempt.
    "PrevReferenceError": NodePermanentError,
    "UnresolvedReferenceError": NodePermanentError,
    # Malformed or unresolvable {{subject.*}} / {{assets.*}} references (both
    # ValueError subclasses in Python; named so JS, which has no such base, agrees).
    "SubjectRefError": NodePermanentError,
    "AssetRefError": NodePermanentError,
    # ctx.external_http refused a URL by policy; a credential too short to scrub.
    "FetchRefusedError": NodePermanentError,
    "SecretTooShortError": NodePermanentError,
    # Pipeline state: a document over its scope's maxDocumentBytes.
    "StateTooLarge": NodePermanentError,
    # NodeTimeoutError
    "TimeoutError": NodeTimeoutError,
    "NodeTimeout": NodeTimeoutError,
    "AbortError": NodeTimeoutError,
    # requests (Timeout, ReadTimeout) and botocore (ReadTimeoutError,
    # ConnectTimeoutError) deadline errors — none subclass the builtin TimeoutError.
    "Timeout": NodeTimeoutError,
    "ReadTimeout": NodeTimeoutError,
    "ReadTimeoutError": NodeTimeoutError,
    "ConnectTimeoutError": NodeTimeoutError,
    # NodeContractError
    "ValidationError": NodeContractError,
    "SchemaValidationError": NodeContractError,
    "OutputContractError": NodeContractError,
    "PrefixViolationError": NodeContractError,
    "MetadataValidationError": NodeContractError,
    # Pipeline state: what the node's state declaration or the pipeline's
    # settings.state forbid — the same every attempt.
    "StateAccessDenied": NodeContractError,
    "StateGroupRequired": NodeContractError,
    "StateNotEnabled": NodeContractError,
    "StateKindMismatch": NodeContractError,
    # NodeCredentialError
    "SecretResolutionError": NodeCredentialError,
    "Http401": NodeCredentialError,
    "Http403": NodeCredentialError,
    "AccessDeniedException": NodeCredentialError,
}

#: Names the classifier deliberately cannot attribute to a cause
#: (``classification.unclassified``). Reported ``classified=False`` either way.
#:
#: ``JSONDecodeError`` subclasses ``ValueError`` but is more often a truncated
#: response than bad input, so it is retried rather than inheriting ValueError's
#: permanence. ``KeyError`` / ``TypeError`` / ``AttributeError`` are almost always
#: handler bugs, which fail identically on every attempt: not retried.
_UNCLASSIFIED_RETRYABLE: frozenset[str] = frozenset({"JSONDecodeError"})
_UNCLASSIFIED_NON_RETRYABLE: frozenset[str] = frozenset({"KeyError", "TypeError", "AttributeError"})

#: AWS error code → contract class (botocore ``ClientError``'s ``Error.Code``; the
#: exception class name is always ``ClientError`` and carries no signal).
_BOTO_CODE_ALIASES: dict[str, type[Exception]] = {
    "ThrottlingException": NodeThrottledError,
    "Throttling": NodeThrottledError,
    "TooManyRequestsException": NodeThrottledError,
    "RequestLimitExceeded": NodeThrottledError,
    "ProvisionedThroughputExceededException": NodeThrottledError,
    "SlowDown": NodeThrottledError,
    "ServiceUnavailable": NodeTransientError,
    "ServiceUnavailableException": NodeTransientError,
    "InternalError": NodeTransientError,
    "InternalServerError": NodeTransientError,
    "AccessDenied": NodeCredentialError,
    "AccessDeniedException": NodeCredentialError,
    "UnauthorizedException": NodeCredentialError,
    "ExpiredTokenException": NodeCredentialError,
    "InvalidClientTokenId": NodeCredentialError,
}

#: HTTP status → contract class (``httpStatus``). 404 and 409 are deliberately
#: absent: a 404 can be read-after-write lag and a 409 an optimistic-concurrency
#: conflict, both of which a retry can clear.
_HTTP_STATUS_EXACT: dict[int, type[Exception]] = {
    400: NodePermanentError,
    401: NodeCredentialError,
    403: NodeCredentialError,
    408: NodeTimeoutError,
    422: NodePermanentError,
    429: NodeThrottledError,
}
_HTTP_STATUS_RANGES: tuple[tuple[range, type[Exception]], ...] = (
    (range(500, 600), NodeTransientError),
)

#: The Models Service answers a 4xx only for a request it will refuse again (an
#: unknown model reference, a destination that cannot serve the mode, a prompt that
#: does not compile), so for its client error any 4xx the table above does not
#: name is permanent (``classification.modelsService``).
_MODELS_ERROR_NAME = "ModelInvocationError"
_MODELS_OTHER_CLIENT_ERROR: type[Exception] = NodePermanentError


def http_status_class(status: int) -> type[Exception] | None:
    """The contract class for an HTTP status, or ``None`` when it says nothing."""
    exact = _HTTP_STATUS_EXACT.get(status)
    if exact is not None:
        return exact
    for status_range, error_class in _HTTP_STATUS_RANGES:
        if status in status_range:
            return error_class
    return None


def _boto_error_code(exc: BaseException) -> str | None:
    """Extract ``Error.Code`` from a botocore ``ClientError``-shaped exception."""
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        error = response.get("Error")
        if isinstance(error, dict):
            code = error.get("Code")
            if isinstance(code, str):
                return code
    return None


def _http_status(exc: BaseException) -> int | None:
    """An HTTP status the exception carries: its own ``status_code`` or its response's."""
    own = getattr(exc, "status_code", None)
    if isinstance(own, int):
        return own
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if isinstance(status, int):
        return status
    return None


def _is_models_error(exc: BaseException) -> bool:
    """Whether ``exc`` is the Models client's error (matched by name, like the aliases)."""
    return any(klass.__name__ == _MODELS_ERROR_NAME for klass in type(exc).__mro__)


def classify_error(exc: BaseException) -> tuple[type[Exception], bool]:
    """Classify an exception into a contract error class.

    Order (``classification.description`` in the contract file): an exception
    that already is a contract class; botocore error codes; class names, most
    specific first (aliases and the unclassified lists); the Models Service rule;
    HTTP status; otherwise the retryable catch-all.

    Returns:
        ``(error_class, classified)``. ``classified`` is ``False`` for the
        catch-all and for the ``unclassified`` names (``KeyError`` and friends
        raise :class:`NodePermanentError` with ``classified=False``).
    """
    # 1. Already a contract class (or the catch-all itself).
    for cls in CONTRACT_ERROR_CLASSES:
        if isinstance(exc, cls):
            return cls, True
    if isinstance(exc, NodeExecutionError):
        # An explicitly-raised catch-all is still honest about being
        # unclassified — its whole point is "we do not know".
        return NodeExecutionError, False

    # 2. botocore ClientError codes (class name alone carries no signal).
    boto_code = _boto_error_code(exc)
    if boto_code is not None and boto_code in _BOTO_CODE_ALIASES:
        return _BOTO_CODE_ALIASES[boto_code], True

    # 3. Class names, walking the MRO so the most specific name wins
    #    (JSONDecodeError before its ValueError base).
    for klass in type(exc).__mro__:
        name = klass.__name__
        if name in _NAME_ALIASES:
            return _NAME_ALIASES[name], True
        if name in _UNCLASSIFIED_RETRYABLE:
            return NodeExecutionError, False
        if name in _UNCLASSIFIED_NON_RETRYABLE:
            return NodePermanentError, False

    status = _http_status(exc)
    if status is not None:
        by_status = http_status_class(status)
        # 4. The Models Service's own failures. Before this an unknown model
        #    reference (a 404) fell through to the retryable catch-all, so a
        #    configuration error ran three attempts and minutes of backoff.
        if by_status is None and _is_models_error(exc) and 400 <= status < 500:
            return _MODELS_OTHER_CLIENT_ERROR, True
        # 5. HTTP status (requests.HTTPError et al, and raise_for_status).
        if by_status is not None:
            return by_status, True

    # 6. Unclassified catch-all.
    return NodeExecutionError, False


#: Characters of a response body kept in a :func:`raise_for_status` message.
_BODY_EXCERPT_CHARS = 500


def raise_for_status(response: Any, *, service: str = "", action: str = "") -> None:
    """Raise the contract error an HTTP response's status calls for; return on < 400.

    For a node calling a service directly. A 429 raises :class:`NodeThrottledError`,
    a 5xx :class:`NodeTransientError`, a 400 :class:`NodePermanentError`, and so on
    (the contract's ``httpStatus`` table). A status the table does not name (404,
    409) raises :class:`NodeExecutionError` — retried, honestly unclassified. Use
    this instead of ``raise RuntimeError(f"... status {code}")``, which classified
    every failure the same way.

    The exception carries ``status_code`` and ``response``; its message includes the
    first 500 characters of the body, which the middleware scrubs of credentials
    before writing it anywhere.

    Args:
        response: Anything with an integer ``status_code`` (``requests.Response``)
            or ``status``; ``text`` is read for the excerpt when present.
        service: Who answered, for the message ("Entity Service").
        action: What was being done, for the message ("creating an entity").
    """
    status = getattr(response, "status_code", None)
    if not isinstance(status, int):
        status = getattr(response, "status", None)
    if not isinstance(status, int) or status < 400:
        return
    error_class = http_status_class(status) or NodeExecutionError
    message = f"{service or 'service'} returned HTTP {status}"
    if action:
        message += f" {action}"
    try:
        body = getattr(response, "text", "")
        body = body() if callable(body) else body
    except Exception:  # a body that cannot be read must not mask the status
        body = ""
    if isinstance(body, str) and body.strip():
        message += f": {body.strip()[:_BODY_EXCERPT_CHARS]}"
    error = error_class(message)
    error.status_code = status  # type: ignore[attr-defined]
    error.response = response  # type: ignore[attr-defined]
    raise error


def error_class_by_name(name: str) -> type[Exception] | None:
    """Return the contract class (or catch-all) for a class *name*, if any."""
    for cls in (*CONTRACT_ERROR_CLASSES, NodeExecutionError):
        if cls.__name__ == name:
            return cls
    return None


def build_contract_error(
    exc: BaseException,
) -> tuple[type[Exception], bool, dict[str, Any]]:
    """Classify ``exc`` and return ``(class, classified, context)``.

    ``context`` carries the classifier's evidence for ``error.json`` —
    the original exception type plus any botocore/HTTP signal used.
    """
    error_class, classified = classify_error(exc)
    context: dict[str, Any] = {"original_error": type(exc).__name__}
    boto_code = _boto_error_code(exc)
    if boto_code is not None:
        context["aws_error_code"] = boto_code
    status = _http_status(exc)
    if status is not None:
        context["http_status"] = status
    if _is_models_error(exc):
        models_code = getattr(exc, "code", None)
        if isinstance(models_code, str) and models_code:
            context["models_error_code"] = models_code
    table = getattr(exc, "table", None)
    if isinstance(table, list):
        # A batch outcome table (``EntityBatchFailed.table``): a run view reads it
        # structured instead of parsing the message. Only dict rows, copied.
        context["table"] = [dict(row) for row in table if isinstance(row, dict)]
    return error_class, classified, context
