"""Validate a ``POST /entities/batch`` envelope and plan its operations.

Pure: no I/O. Everything here is decided before any write, so a malformed envelope
is refused whole and nothing runs.

- At most :data:`MAX_OPERATIONS` operations; each has a unique ``ref``, a known
  ``type`` and an object ``payload``.
- ``{"$ref": "r"}`` stands for the entity created by the earlier ``create``
  operation ``r``. Forward references, references to a non-create, and unknown
  refs are refused, which also rules out cycles.
- Each operation's idempotency key defaults to ``{batchId}:{ref}``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Final

from domain.operations import OperationSpec, spec_for

MAX_OPERATIONS: Final[int] = 100
MAX_BODY_BYTES: Final[int] = 1024 * 1024
_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
_KEY_MAX: Final[int] = 200


class BatchEnvelopeError(ValueError):
    """The envelope is refused as a whole; ``code`` names why."""

    def __init__(self, code: str, message: str, *, index: int | None = None):
        super().__init__(message)
        self.code = code
        self.index = index


@dataclass
class PlannedOperation:
    index: int
    ref: str
    type: str
    spec: OperationSpec
    payload: dict[str, Any]
    idempotency_key: str
    #: Earlier ``create`` refs this operation's payload refers to.
    depends_on: set[str] = field(default_factory=set)


def is_ref(value: Any) -> bool:
    return isinstance(value, dict) and set(value) == {"$ref"} and isinstance(value["$ref"], str)


def _refs_in(value: Any) -> set[str]:
    if is_ref(value):
        return {value["$ref"]}
    if isinstance(value, dict):
        return set().union(*(_refs_in(v) for v in value.values())) if value else set()
    if isinstance(value, list):
        return set().union(*(_refs_in(v) for v in value)) if value else set()
    return set()


def resolve(value: Any, created: dict[str, str]) -> Any:
    """*value* with every ``$ref`` replaced by the created entity id."""
    if is_ref(value):
        return created[value["$ref"]]
    if isinstance(value, dict):
        return {k: resolve(v, created) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve(v, created) for v in value]
    return value


def plan(body: Any, *, batch_id: str) -> list[PlannedOperation]:
    """The validated operations, request-ordered; ``BatchEnvelopeError`` otherwise."""
    if not isinstance(body, dict):
        raise BatchEnvelopeError("VALIDATION_ERROR", "the batch body must be a JSON object")
    unknown = set(body) - {"batchId", "run", "operations"}
    if unknown:
        raise BatchEnvelopeError(
            "VALIDATION_ERROR", f"unknown batch fields: {', '.join(sorted(unknown))}"
        )
    operations = body.get("operations")
    if not isinstance(operations, list) or not operations:
        raise BatchEnvelopeError("VALIDATION_ERROR", "operations must be a non-empty list")
    if len(operations) > MAX_OPERATIONS:
        raise BatchEnvelopeError(
            "BATCH_TOO_LARGE",
            f"{len(operations)} operations, over the limit of {MAX_OPERATIONS}; split the batch",
        )

    planned: list[PlannedOperation] = []
    creates: set[str] = set()
    seen: set[str] = set()
    keys: set[str] = set()
    for index, raw in enumerate(operations):
        if not isinstance(raw, dict):
            raise BatchEnvelopeError(
                "VALIDATION_ERROR", "each operation must be an object", index=index
            )
        extra = set(raw) - {"ref", "type", "payload", "idempotencyKey"}
        if extra:
            raise BatchEnvelopeError(
                "VALIDATION_ERROR",
                f"operation {index}: unknown fields {', '.join(sorted(extra))}",
                index=index,
            )
        ref = raw.get("ref")
        if not isinstance(ref, str) or not _REF.match(ref):
            raise BatchEnvelopeError(
                "VALIDATION_ERROR",
                f"operation {index}: ref must be 1-64 letters, digits, '.', '_', ':' or '-'",
                index=index,
            )
        if ref in seen:
            raise BatchEnvelopeError("DUPLICATE_REF", f"ref {ref!r} is used twice", index=index)
        seen.add(ref)
        op_type = raw.get("type")
        spec = spec_for(op_type) if isinstance(op_type, str) else None
        if spec is None:
            raise BatchEnvelopeError(
                "UNKNOWN_OPERATION", f"operation {ref!r}: unknown type {op_type!r}", index=index
            )
        payload = raw.get("payload")
        if not isinstance(payload, dict):
            raise BatchEnvelopeError(
                "VALIDATION_ERROR", f"operation {ref!r}: payload must be an object", index=index
            )
        depends = _refs_in(payload)
        for target in depends:
            if target not in creates:
                reason = (
                    "is not an earlier create"
                    if target in seen
                    else "does not name an earlier operation"
                )
                raise BatchEnvelopeError(
                    "INVALID_REF", f"operation {ref!r}: $ref {target!r} {reason}", index=index
                )
        key = raw.get("idempotencyKey", f"{batch_id}:{ref}")
        if not isinstance(key, str) or not key or len(key) > _KEY_MAX:
            raise BatchEnvelopeError(
                "VALIDATION_ERROR",
                f"operation {ref!r}: idempotencyKey must be 1-{_KEY_MAX} characters",
                index=index,
            )
        if key in keys:
            raise BatchEnvelopeError(
                "VALIDATION_ERROR", f"operation {ref!r}: idempotencyKey is used twice", index=index
            )
        keys.add(key)
        if spec.versioned and not isinstance(payload.get("expectedVersion"), int):
            raise BatchEnvelopeError(
                "EXPECTED_VERSION_REQUIRED",
                f"operation {ref!r}: {op_type} needs expectedVersion, the coreVersion last read",
                index=index,
            )
        planned.append(
            PlannedOperation(
                index=index,
                ref=ref,
                type=op_type,
                spec=spec,
                payload=payload,
                idempotency_key=key,
                depends_on=depends,
            )
        )
        if op_type == "create":
            creates.add(ref)
    return planned


def endpoints(operation: PlannedOperation, created: dict[str, str]) -> list[str]:
    """The entity ids this operation touches, with ``$ref`` resolved where known."""
    ids: list[str] = []
    for name in operation.spec.endpoints:
        value = operation.payload.get(name)
        if is_ref(value):
            value = created.get(value["$ref"], f"$ref:{value['$ref']}")
        if isinstance(value, str) and value:
            ids.append(value)
    if operation.type == "create":
        ids.append(created.get(operation.ref, f"$ref:{operation.ref}"))
    return ids
