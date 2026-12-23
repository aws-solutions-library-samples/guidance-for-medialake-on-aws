"""``POST /entities/batch`` — up to 100 entity writes in one request.

Each operation runs through the SAME code as its single route (``apply_*`` in the
route modules), inside a :class:`~routes._provenance.BatchScope`, so it validates,
records Activity and commits its events exactly as the single route would. The
batch adds:

- **One verified run.** ``run`` is verified before any operation; if it does not
  verify, the request is refused and nothing runs.
- **Per-operation permissions** from :mod:`domain.operations`, the same strings the
  single routes require. A forbidden operation is rejected on its own.
- **Idempotency.** Each operation's key (default ``{batchId}:{ref}``) is recorded
  in its own transaction; a repeat with the same input is ``replayed`` without a
  write, a repeat with different input is ``IDEMPOTENCY_MISMATCH``.
- **``$ref``** to an earlier ``create`` in the batch. If that create was rejected
  its dependants are ``DEPENDENCY_FAILED``; if it was not attempted they are too.
- **Version threading.** ``updateCore`` and ``setPrimaryAsset`` carry the
  ``expectedVersion`` the client last read; the batch adds the core changes it has
  already applied to that entity. After a rejected core change, later versioned
  operations on the same entity are ``DEPENDENCY_FAILED`` rather than run against a
  guessed version.
- **A 20-second start budget.** No operation starts after it; the rest are
  ``notAttempted``. Results are always in request order.

Operations run sequentially in request order, which also gives every shared entity
endpoint request order and makes ``ACT#`` order equal request order. The answer is
200 for any accepted envelope; envelope and authorization failures use their normal
status codes.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from aws_lambda_powertools.event_handler.exceptions import ServiceError
from aws_lambda_powertools.metrics import MetricUnit, single_metric
from domain import write_errors as we
from domain.batch_plan import (
    MAX_BODY_BYTES,
    BatchEnvelopeError,
    PlannedOperation,
    endpoints,
    plan,
    resolve,
)
from handler import app, count_size_refusal, logger, metrics, tracer
from infra import entity_writes, idempotency
from pydantic import ValidationError as PydanticValidationError
from routes._provenance import BatchScope, batch_scope, verify_run
from routes.asset_relationships import apply_create_asset_relationship
from routes.create_entity import entity_id_for, mint_entity
from routes.evidence import apply_attach_evidence, apply_remove_evidence
from routes.primary_asset import apply_set_primary_asset
from routes.relationships import apply_create_relationship, apply_delete_relationship
from routes.update_entity import apply_update
from routes.versioned_metadata import apply_write_metadata

from models import (
    AttachEvidenceRequest,
    CreateEntityRequest,
    CreateRelationshipRequest,
    ProducedByRequest,
    SetPrimaryAssetRequest,
    UpdateEntityRequest,
)
from shared_utilities import error_response, get_current_context, json_response
from shared_utilities.exceptions import MediaLakeError, ValidationError

#: No operation starts after this many seconds, leaving headroom under the API
#: Gateway and Lambda timeouts for the operations already running.
START_BUDGET_SECONDS = 20.0

_BATCH_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,99}$")

APPLIED, REPLAYED, REJECTED, NOT_ATTEMPTED = "applied", "replayed", "rejected", "notAttempted"


@dataclass
class _Outcome:
    """What one executed operation reports: its compact result and core changes."""

    result: dict[str, Any]
    #: ``{entity_id: core versions added}`` for entities whose ``CORE`` changed.
    deltas: dict[str, int] = field(default_factory=dict)


class _Rejected(Exception):  # noqa: N818 - control flow, carries an error code
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ----------------------------------------------------------------------
# Route
# ----------------------------------------------------------------------


@app.post("/entities/batch")
@tracer.capture_method
def entity_batch():
    ctx = get_current_context()
    raw = app.current_event.body or ""
    if len(raw.encode("utf-8") if isinstance(raw, str) else raw) > MAX_BODY_BYTES:
        return _envelope_error(413, "BATCH_TOO_LARGE", "the batch body is over 1 MB; split it")
    try:
        body = json.loads(raw) if raw else None
    except ValueError:
        return _envelope_error(400, "VALIDATION_ERROR", "the batch body is not valid JSON")

    batch_id = (body or {}).get("batchId") if isinstance(body, dict) else None
    if batch_id is None:
        batch_id = f"batch-{uuid.uuid4().hex}"
    elif not isinstance(batch_id, str) or not _BATCH_ID.match(batch_id):
        return _envelope_error(
            400, "VALIDATION_ERROR", "batchId must be 1-100 letters, digits, '.', '_', ':' or '-'"
        )
    try:
        operations = plan(body, batch_id=batch_id)
    except BatchEnvelopeError as exc:
        status = 413 if exc.code == "BATCH_TOO_LARGE" else 400
        return _envelope_error(status, exc.code, str(exc), index=exc.index)

    # The run is global: verified once, before anything runs.
    try:
        produced_by = ProducedByRequest.model_validate(body.get("run") or {})
    except PydanticValidationError as exc:
        return _envelope_error(400, "VALIDATION_ERROR", f"run: {_pydantic_message(exc)}")
    run_id, writer_run = verify_run(ctx, produced_by)

    runner = _Runner(
        ctx, batch_id, run_id=run_id, writer_run=writer_run, contributions=produced_by.contributions
    )
    retries_before = entity_writes.conflict_retries()
    results = runner.run(operations)

    counts = {APPLIED: 0, REPLAYED: 0, REJECTED: 0, NOT_ATTEMPTED: 0}
    for item in results:
        counts[item["status"]] += 1
    _emit_metrics(
        results,
        counts,
        conflict_retries=entity_writes.conflict_retries() - retries_before,
        deadline_hits=runner.deadline_hits,
    )
    logger.info(
        "entity batch finished",
        extra={"batch_id": batch_id, "operations": len(results), **counts},
    )
    return json_response(data={"batchId": batch_id, "results": results, "counts": counts})


def _emit_metrics(
    results: list[dict[str, Any]],
    counts: dict[str, int],
    *,
    conflict_retries: int,
    deadline_hits: int,
) -> None:
    """Per-batch operational metrics: outcomes, rejections by code,
    lost-race retries and operations the start budget stopped.

    Never raises: telemetry must not change what a batch answers.
    """
    try:
        names = {
            APPLIED: "BatchOperationsApplied",
            REPLAYED: "BatchOperationsReplayed",
            REJECTED: "BatchOperationsRejected",
            NOT_ATTEMPTED: "BatchOperationsNotAttempted",
        }
        for outcome, name in names.items():
            metrics.add_metric(name=name, unit=MetricUnit.Count, value=counts[outcome])
        metrics.add_metric(
            name="BatchConflictRetries", unit=MetricUnit.Count, value=conflict_retries
        )
        metrics.add_metric(name="BatchDeadlineHits", unit=MetricUnit.Count, value=deadline_hits)
        by_code: dict[str, int] = {}
        for item in results:
            if item["status"] == REJECTED:
                code = str(item["error"]["code"])
                by_code[code] = by_code.get(code, 0) + 1
        for code, count in by_code.items():
            with single_metric(
                name="BatchRejectionsByCode",
                unit=MetricUnit.Count,
                value=count,
                namespace=os.environ.get("POWERTOOLS_METRICS_NAMESPACE", "entities"),
            ) as metric:
                metric.add_dimension(name="ErrorCode", value=code)
    except Exception:  # noqa: BLE001 - see docstring
        logger.warning("batch: metrics not emitted", exc_info=True)


def _envelope_error(status: int, code: str, message: str, *, index: int | None = None):
    """A refused envelope: nothing ran. The shared `{error, meta}` shape of every other
    route; the offending operation is named as a `details` entry."""
    details = (
        [{"field": f"operations[{index}]", "message": message, "operationIndex": index}]
        if index is not None
        else None
    )
    return error_response(status, code, message, details=details)


# ----------------------------------------------------------------------
# Execution
# ----------------------------------------------------------------------


class _Runner:
    def __init__(self, ctx, batch_id: str, *, run_id, writer_run, contributions):
        self.ctx = ctx
        self.batch_id = batch_id
        self.run_id = run_id
        self.writer_run = writer_run
        self.contributions = contributions
        self.actor = str(getattr(ctx, "principal_id", "") or getattr(ctx, "user_id", "") or "")
        self.created: dict[str, str] = {}
        self.ref_status: dict[str, str] = {}
        self.bumps: dict[str, int] = {}
        self.unsettled: set[str] = set()
        self.deadline = time.monotonic() + START_BUDGET_SECONDS
        self.deadline_hits = 0

    def run(self, operations: list[PlannedOperation]) -> list[dict[str, Any]]:
        records = idempotency.get_many(
            self.ctx.tenant_id, self.actor, [op.idempotency_key for op in operations]
        )
        return [self._one(op, records.get(op.idempotency_key)) for op in operations]

    # One operation -------------------------------------------------------

    def _one(self, op: PlannedOperation, record: dict[str, Any] | None) -> dict[str, Any]:
        base = {"ref": op.ref, "type": op.type}

        upstream = [self.ref_status.get(dep) for dep in op.depends_on]
        if NOT_ATTEMPTED in upstream:
            return self._finish(op, {**base, "status": NOT_ATTEMPTED})
        if REJECTED in upstream:
            return self._reject(op, base, we.DEPENDENCY_FAILED, "a $ref it depends on was rejected")

        if time.monotonic() > self.deadline:
            self.deadline_hits += 1
            return self._finish(op, {**base, "status": NOT_ATTEMPTED})

        digest = idempotency.request_hash(op.type, op.payload)
        if record is not None:
            return self._replay(op, base, record, digest)

        if not self.ctx.has_permission(op.spec.permission):
            return self._reject(op, base, "FORBIDDEN", f"{op.type} needs {op.spec.permission}")

        payload = resolve(op.payload, self.created)
        subject = payload.get("entityId") if isinstance(payload.get("entityId"), str) else None
        expected = None
        if op.spec.versioned:
            if subject in self.unsettled:
                return self._reject(
                    op,
                    base,
                    we.DEPENDENCY_FAILED,
                    "an earlier change to this entity in the batch did not apply",
                )
            expected = int(payload["expectedVersion"]) + self.bumps.get(subject or "", 0)

        claim = idempotency.claim(
            self.ctx.tenant_id,
            self.actor,
            op.idempotency_key,
            digest=digest,
            batch_id=self.batch_id,
        )
        scope = BatchScope(
            batch_id=self.batch_id,
            sequence=op.index,
            run_id=self.run_id,
            writer_run=self.writer_run,
            contributions=self.contributions,
            idempotency=claim,
        )
        try:
            with batch_scope(scope):
                outcome = _EXECUTORS[op.type](self, op, payload, expected)
        except Exception as exc:  # noqa: BLE001 - every failure is reported per operation
            raced = idempotency.get(self.ctx.tenant_id, self.actor, op.idempotency_key)
            if raced is not None:
                return self._replay(op, base, raced, digest)
            code, message = _error_of(exc, op)
            return self._reject(op, base, code, message)

        if not claim.committed and not idempotency.record_uncommitted(claim):
            # Converged without a write, and someone else recorded the key meanwhile.
            raced = idempotency.get(self.ctx.tenant_id, self.actor, op.idempotency_key)
            if raced is not None and raced.get("request_hash") != digest:
                return self._reject(op, base, we.IDEMPOTENCY_MISMATCH, _MISMATCH)
        stored = {**outcome.result, **({"deltas": outcome.deltas} if outcome.deltas else {})}
        try:
            idempotency.save_result(claim, stored)
        except Exception:  # noqa: BLE001 - the record already proves the operation ran
            logger.warning("batch: replay result not saved", extra={"ref": op.ref}, exc_info=True)
        self._absorb(op, outcome.result, outcome.deltas)
        return self._finish(op, {**base, "status": APPLIED, "result": outcome.result})

    def _replay(self, op, base, record: dict[str, Any], digest: str) -> dict[str, Any]:
        if record.get("request_hash") != digest:
            return self._reject(op, base, we.IDEMPOTENCY_MISMATCH, _MISMATCH)
        stored = _plain(record.get("result") or {})
        deltas = stored.pop("deltas", {}) if isinstance(stored, dict) else {}
        if op.type == "create" and "entityId" not in stored:
            # The record proves the create ran; its id is derived from the key.
            stored["entityId"] = entity_id_for(self.ctx.tenant_id, self._mint_key(op))
        self._absorb(op, stored, {k: int(v) for k, v in (deltas or {}).items()})
        return self._finish(op, {**base, "status": REPLAYED, "result": stored})

    def _absorb(self, op, result: dict[str, Any], deltas: dict[str, int]) -> None:
        if op.type == "create" and result.get("entityId"):
            self.created[op.ref] = str(result["entityId"])
        for entity_id, delta in deltas.items():
            self.bumps[entity_id] = self.bumps.get(entity_id, 0) + int(delta)

    def _reject(self, op, base, code: str, message: str):
        count_size_refusal(code)
        if op.spec.versioned:
            for entity_id in endpoints(op, self.created):
                self.unsettled.add(entity_id)
        return self._finish(
            op, {**base, "status": REJECTED, "error": {"code": code, "message": message}}
        )

    def _finish(self, op, item: dict[str, Any]) -> dict[str, Any]:
        self.ref_status[op.ref] = item["status"]
        if item["status"] == NOT_ATTEMPTED and op.spec.versioned:
            for entity_id in endpoints(op, self.created):
                self.unsettled.add(entity_id)
        return item

    def _mint_key(self, op: PlannedOperation) -> str:
        """A create's mint key: the caller's, or one derived from its idempotency key,
        so a retried create converges on the same entity even after the record expires."""
        given = op.payload.get("mintKey")
        if isinstance(given, str) and given:
            return given
        digest = hashlib.sha256(f"{self.actor}\x00{op.idempotency_key}".encode()).hexdigest()
        return f"batch:{digest}"


_MISMATCH = "this idempotency key was used with different input in the last 24 hours"


# ----------------------------------------------------------------------
# Executors: payload → the single route's apply function
# ----------------------------------------------------------------------


def _without(payload: dict[str, Any], *names: str) -> dict[str, Any]:
    return {k: v for k, v in payload.items() if k not in names}


def _require(payload: dict[str, Any], name: str) -> str:
    value = payload.get(name)
    if not isinstance(value, str) or not value:
        raise ValidationError(f"{name} is required")
    return value


def _create(runner: _Runner, op, payload, _expected) -> _Outcome:
    for refused in ("relationships", "producedBy"):
        if refused in payload:
            raise ValidationError(
                f"{refused} is not accepted in a batch create: use addRelationship "
                "operations and the batch's run"
            )
    req = CreateEntityRequest.model_validate({**payload, "mintKey": runner._mint_key(op)})
    item, status = mint_entity(runner.ctx, req, require_governed_type=True)
    return _Outcome(
        {
            "entityId": item["entity_id"],
            "coreVersion": int(item.get("core_version") or 1),
            **({"existed": True} if status == 200 else {}),
            **({"resolvedFrom": item["resolved_from"]} if item.get("resolved_from") else {}),
        }
    )


def _update_core(runner: _Runner, _op, payload, expected) -> _Outcome:
    entity_id = _require(payload, "entityId")
    req = UpdateEntityRequest.model_validate(
        {**_without(payload, "entityId"), "expectedVersion": expected}
    )
    after = apply_update(runner.ctx, entity_id, req)
    version = int(after.get("core_version") or 0)
    return _Outcome(
        {"entityId": entity_id, "coreVersion": version},
        {entity_id: version - expected} if version > expected else {},
    )


def _add_relationship(runner: _Runner, _op, payload, _expected) -> _Outcome:
    entity_id = _require(payload, "entityId")
    req = CreateRelationshipRequest.model_validate(_without(payload, "entityId"))
    forward, created = apply_create_relationship(runner.ctx, entity_id, req)
    return _Outcome(
        {
            "relationshipId": forward.get("relationship_id"),
            **({} if created else {"existed": True}),
        }
    )


def _remove_relationship(runner: _Runner, _op, payload, _expected) -> _Outcome:
    entity_id = _require(payload, "entityId")
    relationship_id = _require(payload, "relationshipId")
    deleted = apply_delete_relationship(runner.ctx, entity_id, relationship_id)
    target = str(deleted.get("target_id") or "")
    return _Outcome(
        {"relationshipId": relationship_id},
        {target: 1} if deleted.get("primary_asset_repointed") and target else {},
    )


def _add_asset_relationship(runner: _Runner, _op, payload, _expected) -> _Outcome:
    asset_id = _require(payload, "assetId")
    req = CreateRelationshipRequest.model_validate(_without(payload, "assetId"))
    item, created = apply_create_asset_relationship(runner.ctx, asset_id, req)
    target = req.target_entity_id
    return _Outcome(
        {
            "relationshipId": item.get("relationship_id"),
            **({} if created else {"existed": True}),
        },
        {target: 1} if item.get("primary_asset_assigned") else {},
    )


def _set_primary_asset(runner: _Runner, _op, payload, expected) -> _Outcome:
    entity_id = _require(payload, "entityId")
    req = SetPrimaryAssetRequest.model_validate(
        {**_without(payload, "entityId"), "expectedVersion": expected}
    )
    after = apply_set_primary_asset(runner.ctx, entity_id, req)
    version = int(after.get("core_version") or 0)
    return _Outcome(
        {"entityId": entity_id, "coreVersion": version},
        {entity_id: version - expected} if version > expected else {},
    )


def _add_evidence(runner: _Runner, _op, payload, _expected) -> _Outcome:
    entity_id = _require(payload, "entityId")
    req = AttachEvidenceRequest.model_validate(_without(payload, "entityId"))
    row = apply_attach_evidence(runner.ctx, entity_id, req)
    return _Outcome(
        {
            "entityId": entity_id,
            "modality": row.get("modality"),
            "evidenceKey": row.get("evidence_key"),
        }
    )


def _remove_evidence(runner: _Runner, _op, payload, _expected) -> _Outcome:
    entity_id = _require(payload, "entityId")
    modality = _require(payload, "modality")
    evidence_key = _require(payload, "evidenceKey")
    apply_remove_evidence(runner.ctx, entity_id, modality, evidence_key)
    return _Outcome({"entityId": entity_id, "modality": modality, "evidenceKey": evidence_key})


def _write_metadata(runner: _Runner, _op, payload, _expected) -> _Outcome:
    entity_id = _require(payload, "entityId")
    patch = payload.get("patch")
    if not isinstance(patch, dict) or not patch:
        raise ValidationError("patch must be a non-empty object of namespace patches")
    if "schemaWrites" in patch or "system" in patch:
        raise ValidationError("a system metadata envelope is not accepted in a batch")
    outcome = apply_write_metadata(runner.ctx, entity_id, patch)
    response = outcome.response
    data = _response_json(response)
    if response.status_code >= 400:
        error = (data or {}).get("error") or {}
        raise _Rejected(
            str(
                error.get("code")
                or ("FORBIDDEN" if response.status_code == 403 else "VALIDATION_ERROR")
            ),
            str(error.get("message") or "metadata write refused"),
        )
    before, after = outcome.core_version_before, outcome.core_version_after
    result = (data or {}).get("data") or {}
    return _Outcome(
        {
            "entityId": entity_id,
            "complianceStatus": result.get("complianceStatus"),
            **({"coreVersion": after} if after is not None else {}),
        },
        {entity_id: after - before}
        if before is not None and after is not None and after > before
        else {},
    )


_EXECUTORS: dict[str, Callable[..., _Outcome]] = {
    "create": _create,
    "updateCore": _update_core,
    "addRelationship": _add_relationship,
    "removeRelationship": _remove_relationship,
    "addAssetRelationship": _add_asset_relationship,
    "setPrimaryAsset": _set_primary_asset,
    "addEvidence": _add_evidence,
    "removeEvidence": _remove_evidence,
    "writeMetadata": _write_metadata,
}


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------


def _error_of(exc: Exception, op: PlannedOperation) -> tuple[str, str]:
    if isinstance(exc, _Rejected):
        return exc.code, str(exc)
    if isinstance(exc, MediaLakeError):
        return exc.error_code, str(exc)
    if isinstance(exc, PydanticValidationError):
        return "VALIDATION_ERROR", _pydantic_message(exc)
    if isinstance(exc, ServiceError):
        code = {
            400: "BAD_REQUEST",
            403: "FORBIDDEN",
            404: "NOT_FOUND",
            409: "CONFLICT",
            422: "UNPROCESSABLE_ENTITY",
        }
        return code.get(exc.status_code, "BAD_REQUEST"), str(exc.msg)
    logger.exception("batch: operation failed unexpectedly", extra={"ref": op.ref, "type": op.type})
    return "INTERNAL_ERROR", "the operation failed; it was not applied"


def _pydantic_message(exc: PydanticValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(p) for p in error.get('loc', ())) or 'payload'}: {error.get('msg')}"
        for error in exc.errors()
    )


def _response_json(response) -> dict[str, Any] | None:
    body = getattr(response, "body", None)
    if isinstance(body, (bytes, bytearray)):
        body = body.decode("utf-8")
    try:
        return json.loads(body) if isinstance(body, str) and body else None
    except ValueError:
        return None


def _plain(value: Any) -> Any:
    """DynamoDB Decimals back to ints/floats for the JSON response."""
    from decimal import Decimal

    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value
