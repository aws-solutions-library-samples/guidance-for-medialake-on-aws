"""Entity batch client: ``POST /v1/entities/batch`` for pipeline nodes.

A node that writes many entities or links submits them as *operations*; this client
owns everything an author must never type:

- **Chunking.** At most :data:`MAX_OPERATIONS` (100) operations per request.
- **Deterministic ``batchId``.** Derived from the run id, the step and the chunk
  index (and a phase label when one node submits twice), so a re-run of the same
  node run replays instead of writing again. Every operation also gets an explicit
  idempotency key ``{batchId}:{ref}`` that does *not* change when the operation is
  resubmitted, so an operation applied on a resubmit is replayed by a later re-run.
  The service keeps idempotency records for 24 hours; after that there is no replay
  guarantee.
- **Run provenance.** ``run`` is ``{runId, contributions}`` (from
  :func:`medialake_node_core.provenance.produced_by`). The service verifies the run
  and derives the pipeline run and step shown in Activity from it; the body never
  carries identity or a step.
- **``$ref`` and ``expectedVersion``.** ``{"$ref": ref}`` names an earlier ``create``.
  Inside one request the service resolves it; across requests this client replaces it
  with the created entity id. Versioned operations (``updateCore``,
  ``setPrimaryAsset``) carry the core version this submission last saw for the
  entity, so a chunk or a resubmit starts from the right version.
- **Resubmission.** Only ``notAttempted`` operations are sent again, up to
  :data:`MAX_ATTEMPTS` requests per chunk.

The result is a list of :class:`OperationOutcome` in operation order. :meth:`EntityBatchClient.submit`
raises :class:`EntityBatchFailed` when any operation was rejected for its input,
:class:`EntityBatchRetryable` when every rejection was the service failing
(:data:`TRANSIENT_CODES`, so a step retry replays what applied and sends the rest again),
and :class:`EntityBatchIncomplete` when only ``notAttempted`` operations remain after the
bounded resubmits; all three carry the outcome table.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from medialake_node_core.errors import NodePermanentError, NodeTransientError

__all__ = [
    "BATCH_OPERATIONS",
    "MAX_ATTEMPTS",
    "MAX_OPERATIONS",
    "TRANSIENT_CODES",
    "EntityBatchClient",
    "EntityBatchFailed",
    "EntityBatchIncomplete",
    "EntityBatchRetryable",
    "OperationOutcome",
    "batch_id_for",
    "format_outcome_table",
    "plain_cause",
    "raise_for_outcomes",
]

#: The service accepts at most this many operations per request.
MAX_OPERATIONS = 100
#: Requests per chunk: the first plus resubmits of ``notAttempted`` operations.
MAX_ATTEMPTS = 3
#: Operations this client accepts: the batch catalog of this release.
BATCH_OPERATIONS = frozenset(
    {
        "create",
        "updateCore",
        "addRelationship",
        "removeRelationship",
        "addAssetRelationship",
        "setPrimaryAsset",
        "addEvidence",
        "removeEvidence",
        "writeMetadata",
    }
)
#: Rejection codes that say the service failed, not the operation: the write was not
#: applied (``INTERNAL_ERROR``: a DynamoDB internal error or a transaction still in
#: progress; ``CONFLICT_RETRY``: lost races past the service's own retries), so sending
#: the same operation again under the same idempotency key is safe.
TRANSIENT_CODES = frozenset({"INTERNAL_ERROR", "CONFLICT_RETRY"})
#: Operations that carry the core version the client last read.
_VERSIONED = frozenset({"updateCore", "setPrimaryAsset"})

APPLIED, REPLAYED, REJECTED, NOT_ATTEMPTED = "applied", "replayed", "rejected", "notAttempted"

_CAUSES = {
    "VERSION_CONFLICT": "Someone else changed this entity after it was read, so the change was not applied.",
    "DEPENDENCY_FAILED": "An earlier operation this one depends on did not apply.",
    "FORBIDDEN": "The pipeline's identity does not have permission for this operation.",
    "IDEMPOTENCY_MISMATCH": (
        "The same idempotency key was used with different input in the last 24 hours."
    ),
    "VALIDATION_ERROR": "The service refused the operation's input.",
    "NOT_FOUND": "The entity or relationship does not exist.",
    "CONFLICT": "The change conflicts with the current state.",
    "UNPROCESSABLE_ENTITY": "The service could not accept the operation as written.",
    "BAD_REQUEST": "The service refused the operation as written.",
    "INTERNAL_ERROR": "The service failed while applying the operation; it was not applied.",
    "EXPECTED_VERSION_REQUIRED": (
        "The operation needs the entity's core version, and none was known to send."
    ),
    "NOT_ATTEMPTED": "The service ran out of time before starting this operation.",
}


def plain_cause(code: str, message: str = "") -> str:
    """A sentence an author can act on for a rejection code, plus the service's message."""
    base = _CAUSES.get(code or "", "The service rejected the operation.")
    message = (message or "").strip()
    return f"{base} ({message})" if message and message not in base else base


@dataclass
class OperationOutcome:
    """What happened to one operation."""

    ref: str
    operation: str
    entity: str
    status: str
    code: str = ""
    cause: str = ""
    result: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status in (APPLIED, REPLAYED)

    def as_row(self) -> dict[str, str]:
        """The outcome-table row: ref, operation, entity, status, code, cause."""
        return {
            "ref": self.ref,
            "operation": self.operation,
            "entity": self.entity,
            "status": self.status,
            "code": self.code,
            "cause": self.cause,
        }


#: Rows of the outcome table written into an error message; the full list stays on
#: the exception (``outcomes`` / ``table``).
_MESSAGE_ROWS = 50


def format_outcome_table(outcomes: list[OperationOutcome], *, only_problems: bool = True) -> str:
    """The outcome table as text: one line per operation (problems only by default)."""
    rows = [o for o in outcomes if not (only_problems and o.ok)]
    lines = ["ref | operation | entity | status | code | cause"]
    lines.extend(
        f"{o.ref} | {o.operation} | {o.entity or '-'} | {o.status} | {o.code or '-'} | {o.cause or '-'}"
        for o in rows[:_MESSAGE_ROWS]
    )
    if len(rows) > _MESSAGE_ROWS:
        lines.append(f"... and {len(rows) - _MESSAGE_ROWS} more")
    return "\n".join(lines)


class EntityBatchFailed(NodePermanentError):  # noqa: N818 - reads as a status, like MetadataWriteRejected
    """At least one operation was rejected. ``outcomes`` / ``table`` list every operation."""

    def __init__(self, outcomes: list[OperationOutcome]) -> None:
        rejected = sum(1 for o in outcomes if o.status == REJECTED)
        self.outcomes = outcomes
        self.table = [o.as_row() for o in outcomes]
        super().__init__(
            f"{rejected} of {len(outcomes)} entity operations were rejected.\n"
            f"{format_outcome_table(outcomes)}"
        )


class EntityBatchRetryable(NodeTransientError):  # noqa: N818
    """Every rejection was the service failing (:data:`TRANSIENT_CODES`), none the input.

    Transient so the step is retried: nothing rejected was applied, and the retry sends
    the same idempotency keys, so the operations that did apply are replayed, not repeated.
    """

    def __init__(self, outcomes: list[OperationOutcome]) -> None:
        rejected = sum(1 for o in outcomes if o.status == REJECTED)
        self.outcomes = outcomes
        self.table = [o.as_row() for o in outcomes]
        super().__init__(
            f"{rejected} of {len(outcomes)} entity operations failed in the service and were "
            f"not applied; the step is retried.\n{format_outcome_table(outcomes)}"
        )


def raise_for_outcomes(
    outcomes: list[OperationOutcome],
    *,
    tolerated: Callable[[OperationOutcome], bool] | None = None,
) -> None:
    """Raise the error that matches *outcomes*, or return when none needs raising.

    Any rejection with an input code is permanent (:class:`EntityBatchFailed`). Rejections
    that are all service failures are retried (:class:`EntityBatchRetryable`), as are
    operations left ``notAttempted`` (:class:`EntityBatchIncomplete`). ``tolerated`` names
    outcomes the caller accepts (a removal of a link already gone); they decide nothing,
    and the error still carries every outcome as it was.
    """
    judged = [o for o in outcomes if not (tolerated and tolerated(o))]
    rejected = [o for o in judged if o.status == REJECTED]
    if rejected:
        if all(o.code in TRANSIENT_CODES for o in rejected):
            raise EntityBatchRetryable(outcomes)
        raise EntityBatchFailed(outcomes)
    if any(o.status == NOT_ATTEMPTED for o in judged):
        raise EntityBatchIncomplete(outcomes)


class EntityBatchIncomplete(NodeTransientError):  # noqa: N818
    """Only ``notAttempted`` operations remained after the bounded resubmits."""

    def __init__(self, outcomes: list[OperationOutcome]) -> None:
        pending = sum(1 for o in outcomes if o.status == NOT_ATTEMPTED)
        self.outcomes = outcomes
        self.table = [o.as_row() for o in outcomes]
        super().__init__(
            f"{pending} of {len(outcomes)} entity operations were not attempted by the "
            f"service after {MAX_ATTEMPTS} requests.\n{format_outcome_table(outcomes)}"
        )


def _safe(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "-", text or "")


def batch_id_for(run_id: str, step: str, chunk_index: int, phase: str = "") -> str:
    """The deterministic ``batchId`` of one chunk (valid for the service's pattern)."""
    seed = "\x00".join((run_id or "", step or "", phase or "", str(chunk_index)))
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]
    label = _safe(phase)[:20] or "b"
    return f"nb-{label}-{chunk_index}-{digest}"


def _is_ref(value: Any) -> bool:
    return isinstance(value, dict) and set(value) == {"$ref"} and isinstance(value["$ref"], str)


def _walk_refs(value: Any) -> set[str]:
    if _is_ref(value):
        return {value["$ref"]}
    if isinstance(value, dict):
        return set().union(*(_walk_refs(v) for v in value.values())) if value else set()
    if isinstance(value, list):
        return set().union(*(_walk_refs(v) for v in value)) if value else set()
    return set()


def _substitute(value: Any, known: dict[str, str], keep: set[str]) -> Any:
    """Replace ``$ref`` values that are not in the current request with real ids."""
    if _is_ref(value):
        name = value["$ref"]
        return value if name in keep or name not in known else known[name]
    if isinstance(value, dict):
        return {k: _substitute(v, known, keep) for k, v in value.items()}
    if isinstance(value, list):
        return [_substitute(v, known, keep) for v in value]
    return value


def _entity_of(
    op: dict[str, Any], result: dict[str, Any], created: dict[str, str] | None = None
) -> str:
    """The entity an operation is about: the result's id, else its payload target."""
    value = result.get("entityId")
    if isinstance(value, str) and value:
        return value
    payload = op.get("payload") or {}
    for key in ("entityId", "assetId"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
        if _is_ref(value):
            name = value["$ref"]
            return (created or {}).get(name) or f"$ref:{name}"
    return ""


class EntityBatchClient:
    """Submit entity operations through ``POST {base}/v1/entities/batch``.

    Args:
        http: The middleware ``HttpClient`` (``ctx.http``).
        base_url: Entity Service base URL, without a trailing slash.
        run: ``{"runId": ..., "contributions": [...]}`` (``produced_by(...)``) or ``None``.
        step: The step name of this node (``ctx.step_name``); part of every ``batchId``.
        max_attempts: Requests per chunk, including resubmits of ``notAttempted`` operations.
    """

    def __init__(
        self,
        http: Any,
        base_url: str,
        *,
        run: dict[str, Any] | None,
        step: str = "",
        max_attempts: int = MAX_ATTEMPTS,
    ) -> None:
        self._http = http
        self._base = base_url.rstrip("/")
        self._run = run or None
        self._run_id = str((run or {}).get("runId") or "")
        self._step = step or ""
        self._max_attempts = max(1, int(max_attempts))
        #: ref -> entity id, for creates applied or replayed by this client.
        self._created: dict[str, str] = {}
        #: entity id -> last core version reported by an applied/replayed operation.
        self._versions: dict[str, int] = {}
        #: Number of HTTP requests sent.
        self.requests = 0
        self._seen_refs: set[str] = set()

    # -- public ---------------------------------------------------------------

    def submit(
        self, operations: list[dict[str, Any]], *, phase: str = ""
    ) -> list[OperationOutcome]:
        """Run *operations* in order; raise unless every one applied or replayed.

        Each operation is ``{"ref", "type", "payload"}``. Refs must be unique across the
        whole client lifetime. A ``phase`` label separates the ``batchId`` of two
        submissions made by one node step.
        """
        outcomes = self.submit_collect(operations, phase=phase)
        raise_for_outcomes(outcomes)
        return outcomes

    def submit_collect(
        self, operations: list[dict[str, Any]], *, phase: str = ""
    ) -> list[OperationOutcome]:
        """Like :meth:`submit` but returns every outcome without raising on operation status."""
        # Validate the whole list before recording any ref, so a refused submission leaves
        # the client as it was and can be corrected and submitted again.
        refs: list[str] = []
        for op in operations:
            ref = op.get("ref")
            if not isinstance(ref, str) or not ref:
                raise ValueError("every entity operation needs a non-empty 'ref'")
            if ref in self._seen_refs or ref in refs:
                raise ValueError(f"entity operation ref {ref!r} is used twice")
            if op.get("type") not in BATCH_OPERATIONS:
                raise ValueError(f"unknown entity operation type {op.get('type')!r}")
            refs.append(ref)
        self._seen_refs.update(refs)

        outcomes: list[OperationOutcome] = []
        for index in range(0, len(operations), MAX_OPERATIONS):
            chunk = operations[index : index + MAX_OPERATIONS]
            batch_id = batch_id_for(self._run_id, self._step, index // MAX_OPERATIONS, phase)
            outcomes.extend(self._run_chunk(chunk, batch_id))
        return outcomes

    # -- internals ------------------------------------------------------------

    def _run_chunk(self, chunk: list[dict[str, Any]], batch_id: str) -> list[OperationOutcome]:
        final: dict[str, OperationOutcome] = {}
        keys = {op["ref"]: f"{batch_id}:{op['ref']}" for op in chunk}
        pending = list(chunk)
        for attempt in range(self._max_attempts):
            if not pending:
                break
            sendable: list[dict[str, Any]] = []
            in_request = {op["ref"] for op in pending}
            for op in pending:
                blocked = self._blocked(op, in_request, final)
                if blocked is not None:
                    final[op["ref"]] = blocked
                else:
                    sendable.append(op)
            pending = []
            if not sendable:
                break
            request_id = batch_id if attempt == 0 else f"{batch_id}.r{attempt}"
            results = self._post(request_id, sendable, keys)
            for op, item in zip(sendable, results, strict=True):
                outcome = self._absorb(op, item)
                final[op["ref"]] = outcome
                if outcome.status == NOT_ATTEMPTED:
                    pending.append(op)
        return [
            final.get(op["ref"])
            or OperationOutcome(
                ref=op["ref"],
                operation=op["type"],
                entity=_entity_of(op, {}),
                status=NOT_ATTEMPTED,
                code="NOT_ATTEMPTED",
                cause=plain_cause("NOT_ATTEMPTED"),
            )
            for op in chunk
        ]

    def _blocked(
        self, op: dict[str, Any], in_request: set[str], final: dict[str, OperationOutcome]
    ) -> OperationOutcome | None:
        """A local outcome when the operation cannot be sent as written, else ``None``."""
        for name in sorted(_walk_refs(op.get("payload"))):
            if name in in_request or name in self._created:
                continue
            return OperationOutcome(
                ref=op["ref"],
                operation=op["type"],
                entity=_entity_of(op, {}),
                status=REJECTED,
                code="DEPENDENCY_FAILED",
                cause=plain_cause("DEPENDENCY_FAILED", f"$ref {name!r} did not produce an entity"),
            )
        return None

    def _build(self, op: dict[str, Any], in_request: set[str], key: str) -> dict[str, Any]:
        payload = _substitute(op.get("payload") or {}, self._created, in_request)
        if op["type"] in _VERSIONED and isinstance(payload, dict):
            payload = dict(payload)
            entity = payload.get("entityId")
            # The version an earlier operation of this client reported wins over the
            # caller's: it was read after the caller's value, so it is the fresher one. An
            # unknown entity keeps whatever the caller sent; the service answers a missing
            # version with EXPECTED_VERSION_REQUIRED (see _CAUSES).
            if isinstance(entity, str) and entity in self._versions:
                payload["expectedVersion"] = self._versions[entity]
            elif _is_ref(entity) and "expectedVersion" not in payload:
                # A create in this request starts at core version 1.
                payload["expectedVersion"] = 1
        return {"ref": op["ref"], "type": op["type"], "payload": payload, "idempotencyKey": key}

    def _post(
        self, request_id: str, ops: list[dict[str, Any]], keys: dict[str, str]
    ) -> list[dict[str, Any]]:
        in_request = {op["ref"] for op in ops}
        body: dict[str, Any] = {
            "batchId": request_id,
            "operations": [self._build(op, in_request, keys[op["ref"]]) for op in ops],
        }
        if self._run:
            body["run"] = self._run
        self.requests += 1
        response = self._http.post(f"{self._base}/v1/entities/batch", json=body)
        status = int(getattr(response, "status_code", 0) or 0)
        if not 200 <= status < 300:
            message = ""
            try:
                error = (response.json() or {}).get("error") or {}
                message = f"{error.get('code', '')} {error.get('message', '')}".strip()
            except Exception:
                message = ""
            text = f"The entity batch request failed with status {status}. {message}".strip()
            if status == 429 or status >= 500:
                raise NodeTransientError(text)
            raise NodePermanentError(text)
        results = ((response.json() or {}).get("data") or {}).get("results")
        if not isinstance(results, list) or len(results) != len(ops):
            raise NodeTransientError(
                "The entity batch response did not contain one result per operation."
            )
        return results

    def _absorb(self, op: dict[str, Any], item: dict[str, Any]) -> OperationOutcome:
        status = str(item.get("status") or "")
        result = item.get("result") if isinstance(item.get("result"), dict) else {}
        entity = _entity_of(op, result, self._created)
        if status in (APPLIED, REPLAYED):
            if op["type"] == "create" and result.get("entityId"):
                self._created[op["ref"]] = str(result["entityId"])
            entity_id = result.get("entityId")
            version = result.get("coreVersion")
            if isinstance(entity_id, str) and isinstance(version, int):
                self._versions[entity_id] = version
            return OperationOutcome(
                ref=op["ref"], operation=op["type"], entity=entity, status=status, result=result
            )
        if status == NOT_ATTEMPTED:
            return OperationOutcome(
                ref=op["ref"],
                operation=op["type"],
                entity=entity,
                status=NOT_ATTEMPTED,
                code="NOT_ATTEMPTED",
                cause=plain_cause("NOT_ATTEMPTED"),
            )
        error = item.get("error") if isinstance(item.get("error"), dict) else {}
        code = str(error.get("code") or "REJECTED")
        return OperationOutcome(
            ref=op["ref"],
            operation=op["type"],
            entity=entity,
            status=REJECTED,
            code=code,
            cause=plain_cause(code, str(error.get("message") or "")),
        )
