"""ResourceTracker — LIFO rollback registry for partially-deployed resources.

The Deploy Lambda registers every AWS resource it successfully creates with a
``ResourceTracker`` instance. If any subsequent provisioning step raises, the
tracker's ``rollback_all()`` method walks the registry in reverse order
(LIFO) and invokes each resource's delete callback, ensuring that dependent
resources are removed before the resources they depend on.

Delete callbacks registered with the tracker are expected to be idempotent
— they must treat "already gone" errors (``ResourceNotFoundException``,
``NoSuchEntity``, ``NotFoundException``, ``ResourceNotFound``, HTTP 404)
as success so rollback is safe to re-run after partial completion. This
module provides a :func:`safe_delete` helper that wraps a boto3 delete call
with exactly that behaviour; callers compose it into their ``delete_fn``.

The tracker itself catches every exception raised by a delete callback,
logs a warning, appends the offending ARN to a failed-ARN list, and
continues with the remaining callbacks. ``rollback_all`` returns the list
of ARNs whose delete callback raised.

Covers:
    * ``track()`` registers each created resource with its delete
      callback.
    * ``rollback_all()`` invokes delete callbacks in
      strict LIFO order.
    * ``rollback_all()`` on an empty tracker returns an
      empty list and does not raise.
    * A failing delete callback does not abort the
      remaining rollbacks.
    * :func:`safe_delete` treats ``ResourceNotFoundException`` /
      ``NoSuchEntity`` errors as success, making rollback safe to re-run.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

__all__ = ["ResourceTracker", "safe_delete"]

logger = Logger(child=True)


#: AWS error codes that indicate the resource is already gone. A delete call
#: that surfaces one of these codes has already achieved the intended
#: outcome and is therefore treated as success by :func:`safe_delete`.
_ALREADY_GONE_ERROR_CODES: Final[frozenset[str]] = frozenset(
    {
        "ResourceNotFoundException",
        "NoSuchEntity",
        "NotFoundException",
        "ResourceNotFound",
    }
)


@dataclass(frozen=True, slots=True)
class _TrackedResource:
    """A resource registered with a :class:`ResourceTracker`.

    Attributes:
        resource_type: Category label (e.g. ``"lambda"``, ``"iam-role"``).
            Used for logging only; it has no semantic effect on rollback.
        arn: The ARN (or name, for resources such as IAM roles that are
            addressed by name) identifying the resource. Passed to
            ``delete_fn`` during rollback.
        delete_fn: Idempotent callable invoked during rollback with ``arn``
            as its only argument.
    """

    resource_type: str
    arn: str
    delete_fn: Callable[[str], None]


def _is_already_gone(exc: ClientError) -> bool:
    """Return ``True`` if ``exc`` indicates the resource is already deleted.

    A delete call whose response matches is a no-op — the intended outcome
    has already been achieved — and is therefore treated as success by
    both :func:`safe_delete` and :meth:`ResourceTracker.rollback_all`.
    """
    response = exc.response or {}
    error_code = response.get("Error", {}).get("Code", "")
    status_code = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return error_code in _ALREADY_GONE_ERROR_CODES or status_code == 404


def safe_delete(delete_call: Callable[[], None]) -> None:
    """Invoke ``delete_call`` and swallow "already gone" AWS errors.

    Compose this helper into a ``delete_fn`` registered with
    :meth:`ResourceTracker.track` to make the callback idempotent. Any
    :class:`botocore.exceptions.ClientError` whose ``Error.Code`` is listed
    in :data:`_ALREADY_GONE_ERROR_CODES`, or whose HTTP status is 404, is
    treated as success. Every other exception is re-raised for the tracker
    to log and continue.

    Args:
        delete_call: Zero-argument callable that performs the boto3 delete
            (typically a ``lambda`` that captures the ARN and client, e.g.
            ``lambda: lambda_client.delete_function(FunctionName=arn)``).

    Example:
        >>> tracker.track(
        ...     "lambda",
        ...     fn_arn,
        ...     lambda arn: safe_delete(
        ...         lambda: lambda_client.delete_function(FunctionName=arn)
        ...     ),
        ... )
    """
    try:
        delete_call()
    except ClientError as exc:
        if _is_already_gone(exc):
            error_code = (exc.response or {}).get("Error", {}).get("Code", "")
            status_code = (exc.response or {}).get("ResponseMetadata", {}).get("HTTPStatusCode")
            logger.debug(
                "safe_delete: resource already gone",
                extra={"error_code": error_code, "status_code": status_code},
            )
            return
        raise


class ResourceTracker:
    """LIFO rollback registry for provisioned AWS resources.

    The tracker records every resource created during a deployment, paired
    with an idempotent delete callback. If provisioning fails, call
    :meth:`rollback_all` to delete every tracked resource in reverse
    registration order. On successful deployment, call :meth:`clear` to
    discard the tracked resources without invoking the callbacks.
    """

    def __init__(self) -> None:
        """Create a new, empty tracker."""
        self._resources: list[_TrackedResource] = []

    def track(
        self,
        resource_type: str,
        arn: str,
        delete_fn: Callable[[str], None],
    ) -> None:
        """Register a resource for potential rollback.

        Resources are stored in registration order; :meth:`rollback_all`
        invokes the delete callbacks in the reverse of that order.

        Args:
            resource_type: Category label for logging (e.g. ``"lambda"``,
                ``"iam-role"``, ``"sfn"``).
            arn: ARN or name of the resource, passed back to ``delete_fn``.
            delete_fn: Idempotent delete callback accepting the ARN. Should
                treat "already gone" errors as success — compose with
                :func:`safe_delete` for the standard behaviour.
        """
        self._resources.append(
            _TrackedResource(resource_type=resource_type, arn=arn, delete_fn=delete_fn)
        )

    def rollback_all(self) -> list[str]:
        """Invoke delete callbacks in strict reverse order (LIFO).

        Every tracked resource is attempted exactly once. If a callback
        raises :class:`botocore.exceptions.ClientError` whose ``Error.Code``
        indicates the resource is already gone (see
        :data:`_ALREADY_GONE_ERROR_CODES`) or whose HTTP status is ``404``,
        the exception is treated as success — making rollback safe to
        re-run after partial completion. Any other exception
        (except ``BaseException`` — i.e. ``KeyboardInterrupt`` /
        ``SystemExit`` propagate) is caught, a warning is logged, and the
        ARN is appended to the failed list so the caller can surface
        partial-failure information. Processing continues with the
        remaining resources.

        The tracker is emptied before returning so a subsequent call
        returns an empty list rather than re-attempting the same deletes.

        Returns:
            ARNs of resources whose delete callback raised an exception
            other than an ``already gone`` error, in the order the deletes
            were attempted (reverse registration order). Empty if every
            callback succeeded, was suppressed as already-gone, or the
            tracker was already empty.
        """
        failed_arns: list[str] = []
        # Reverse iteration ensures dependent resources (e.g. EventBridge
        # rules) are deleted before the resources they depend on (e.g. the
        # SFN state machine they target).
        for entry in reversed(self._resources):
            try:
                entry.delete_fn(entry.arn)
            except ClientError as exc:
                if _is_already_gone(exc):
                    logger.debug(
                        "ResourceTracker: resource already gone; treating as success",
                        extra={
                            "resource_type": entry.resource_type,
                            "arn": entry.arn,
                            "error_code": (exc.response or {}).get("Error", {}).get("Code"),
                        },
                    )
                    continue
                logger.warning(
                    "ResourceTracker: rollback delete failed",
                    extra={
                        "resource_type": entry.resource_type,
                        "arn": entry.arn,
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                    },
                )
                failed_arns.append(entry.arn)
            except Exception as exc:  # noqa: BLE001 — best-effort rollback must continue
                logger.warning(
                    "ResourceTracker: rollback delete failed",
                    extra={
                        "resource_type": entry.resource_type,
                        "arn": entry.arn,
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                    },
                )
                failed_arns.append(entry.arn)
        self._resources.clear()
        return failed_arns

    def clear(self) -> None:
        """Discard all tracked resources without invoking their callbacks.

        Call this after a successful deployment so the tracker is ready
        for reuse (or simply to release the references).
        """
        self._resources.clear()

    @property
    def count(self) -> int:
        """Number of resources currently tracked."""
        return len(self._resources)

    @property
    def arns(self) -> list[str]:
        """Tracked ARNs in registration order (a fresh copy each call)."""
        return [entry.arn for entry in self._resources]
