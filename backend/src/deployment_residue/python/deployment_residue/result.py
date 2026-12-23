"""Result container, blocked-message formatting and boto3 error helpers."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from botocore.exceptions import EndpointConnectionError, UnknownEndpointError

from .scope import Scope

MAX_MESSAGE_CHARS = 900

_ACCESS_DENIED = (
    "AccessDenied",
    "AccessDeniedException",
    "UnauthorizedOperation",
    "AccessDeniedFault",
)
_NOT_FOUND = (
    "ResourceNotFoundException",
    "NotFoundException",
    "NoSuchBucket",
    "NoSuchEntity",
    "NoSuchEntityException",
    "WAFNonexistentItemException",
    "ParameterNotFound",
    "NotFoundFault",
    "ResourceNotFoundFault",
)
STILL_DELETING = (
    "ResourceInUseException",
    "InvalidStateException",
    "ConcurrentModificationException",
    "ConflictException",
    "WAFAssociatedItemException",
    "OperationInProgress",
    "ResourceInUse",
    "ConflictingOperationException",
)


def error_code(exc: Exception) -> str:
    return (getattr(exc, "response", None) or {}).get("Error", {}).get("Code", "")


def is_access_denied(exc: Exception) -> bool:
    return error_code(exc) in _ACCESS_DENIED


def is_unsupported_region(exc: Exception) -> bool:
    """The service has no endpoint here, so nothing of its kind can exist."""
    return isinstance(exc, (EndpointConnectionError, UnknownEndpointError))


def not_found(exc: Exception) -> bool:
    return error_code(exc) in _NOT_FOUND


def paged(call: Callable[..., dict], key: str, token_in: str, token_out: str, **kwargs) -> list:
    items: list = []
    token = None
    while True:
        page = call(**({token_in: token} if token else {}), **kwargs)
        items.extend(page.get(key) or [])
        token = page.get(token_out)
        if not token:
            return items


class Result:
    def __init__(self) -> None:
        self.removed: list[str] = []
        self.pending: list[str] = []
        self.blocked: list[dict[str, str]] = []
        self.skipped: list[str] = []
        self.info: list[str] = []

    def skip(self, label: str) -> None:
        if label not in self.skipped:
            self.skipped.append(label)

    def block(self, resource: str, remedy: str) -> None:
        self.blocked.append({"resource": resource, "remedy": remedy})

    def as_dict(self, dry_run: bool = False) -> dict[str, Any]:
        return {
            ("wouldRemove" if dry_run else "removed"): list(self.removed),
            "pending": list(self.pending),
            "blocked": list(self.blocked),
            "skipped": list(self.skipped),
            "info": list(self.info),
        }


def format_blocked(
    result: dict[str, Any], scope: Scope | None = None, limit: int = MAX_MESSAGE_CHARS
) -> str:
    """One message (at most ``limit`` chars) naming each blocked or still-deleting
    resource and what to do about it. CloudFormation keeps about 1000 characters."""
    parts = [f"{item['resource']} ({item['remedy']})" for item in result.get("blocked") or []]
    parts += [
        f"{name} (still deleting; retry the deploy in a few minutes)"
        for name in result.get("pending") or []
    ]
    where = f" of {scope.deployment}" if scope else ""
    head = f"{len(parts)} resource(s){where} left by a previous deployment must be dealt with: "
    message = head
    for i, part in enumerate(parts):
        piece = ("; " if i else "") + part
        tail = f"; and {len(parts) - i - 1} more" if i < len(parts) - 1 else ""
        if len(message) + len(piece) + len(tail) > limit:
            rest = len(parts) - i
            if i == 0:
                return (message + part)[: limit - 3] + "..."
            return message + f"; and {rest} more"
        message += piece
    return message
