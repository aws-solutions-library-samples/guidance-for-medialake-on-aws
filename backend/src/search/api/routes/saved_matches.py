"""PUT, DELETE and POST /search/saved-matches/{ownerRef}[/backfill] — a collection rule in Search.

``ownerRef`` is ``collection:{collectionId}:rule:{ruleId}``. Collections calls these routes with
its service identity (``search.saved-matches:write``, held by no human role); a user token is
refused here even if it reached the handler.

**PUT** takes ``{"savedMatchVersion": n, "rule": {...}}``: the owner's rule version and the rule
document. The rule is validated against the catalog of its own ``target`` and compiled to prove
it compiles; the validated document is stored in Search's own table, and the answer is ``202``
because the percolator index follows the table through its stream. The same version with the
same rule is a repeat and answers ``202`` with the same ``savedMatchId``. A lower version, or the
same version with a different rule, is ``409 SAVED_MATCH_VERSION_CONFLICT``. A tenant's 501st
saved match is ``409 SAVED_MATCH_LIMIT_EXCEEDED``.

A new version (and a repeat whose backfill failed or was cancelled) starts a backfill job and
the answer carries its ``backfillId``: the job streams the documents that already match as
``SavedMatchHit`` events and ends with ``SavedMatchBackfillCompleted``. A repeat while the job is
running or done answers with that job's id and starts nothing.

**POST /search/saved-matches/preview** takes ``{"rule": {...}}``, validates it like a registration and
answers ``{"target", "count"}``: the documents of the tenant's owning content index that match now,
from a ``size=0`` count query. Nothing is stored and no job starts. Same service-only capability.

**POST …/backfill** starts a new backfill of the stored saved match ("Sync now", and the retry
of a failed one). It supersedes a job that is still running: the old job stops and never emits a
completion. ``404`` when the saved match is not registered.

**DELETE** removes the row (and frees its slot) and answers ``202`` whether or not it existed, so
Collections can call it again after a failure. The stream removes the percolator document.

The tenant is the signed caller's tenant (``X-Tenant-ID``), never a body field.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from domain.rule_document import RuleDocumentError, RuleTarget, validate_rule_document
from domain.rule_query import compile_rule
from domain.saved_match import (
    MAX_RULE_BYTES,
    SavedMatchRecord,
    canonical_rule,
    parse_owner_ref,
    saved_match_id,
)
from domain.saved_match_backfill import BackfillState
from handler import app, tracer
from infra import saved_match_backfill_store, saved_match_preview, saved_match_store
from infra.rule_catalog import rule_catalog
from pydantic import Field

from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    parse_request_body,
)
from shared_utilities.exceptions import ForbiddenError, NotFoundError, ValidationError
from shared_utilities.models import BaseRequest

#: The service capability both routes require (Collections' ceiling; no human role holds it).
SAVED_MATCHES_WRITE = "search.saved-matches:write"


class PutSavedMatchRequest(BaseRequest):
    """The owner's rule version and the rule document."""

    saved_match_version: int = Field(..., ge=1, le=2_147_483_647)
    rule: dict[str, Any]


class PreviewRequest(BaseRequest):
    """A rule document to count. No version: nothing is registered."""

    rule: dict[str, Any]


def _authorize(ctx) -> None:
    if getattr(ctx, "is_service", False) is not True or not ctx.has_permission(SAVED_MATCHES_WRITE):
        raise ForbiddenError(f"Registering a saved match requires {SAVED_MATCHES_WRITE}")


def _validated_rule(rule: dict[str, Any]):
    """``(target, document, canonical_json)`` of a rule.

    Shared by the registration and the preview, so a rule that previews is a rule that registers.

    Raises:
        ValidationError: the target is unknown or the rule is too large.
        RuleDocumentError: the document is not valid (the caller answers ``INVALID_RULE``).
    """
    try:
        target = RuleTarget(rule.get("target"))
    except ValueError:
        allowed = ", ".join(t.value for t in RuleTarget)
        raise ValidationError(
            f"rule.target must be one of: {allowed}", field="rule.target"
        ) from None
    canonical = canonical_rule(rule)
    if len(canonical.encode()) > MAX_RULE_BYTES:
        raise ValidationError(f"rule is larger than {MAX_RULE_BYTES} bytes", field="rule")
    document = validate_rule_document(rule, rule_catalog(target))
    # Prove it compiles now, so a rule the index would refuse is never stored.
    compile_rule(document)
    return target, document, canonical


def _invalid_rule_response(exc: RuleDocumentError):
    return error_response(
        status_code=400,
        code="INVALID_RULE",
        message="The rule document is not valid.",
        details=[
            {"field": v.path, "message": f"{v.code.value}: {v.message}"} for v in exc.violations
        ],
    )


def _accepted(tenant_id: str, owner_ref: str, **extra: Any):
    return json_response(
        {
            "savedMatchId": saved_match_id(tenant_id, owner_ref),
            "ownerRef": owner_ref,
            **extra,
        },
        status_code=202,
    )


def _start_backfill(record: SavedMatchRecord, now: str):
    """Write a new job for ``record`` and queue it. The job it replaces is superseded."""
    job = saved_match_backfill_store.start(record, now)
    saved_match_backfill_store.enqueue(job)
    return job


def _backfill_for_put(record: SavedMatchRecord, changed: bool, now: str):
    """The job a registration answers with: a new one, or the live one of a repeat."""
    if changed:
        return _start_backfill(record, now)
    job = saved_match_backfill_store.get(record.tenant_id, record.owner_ref)
    if job is None or job.saved_match_version != record.saved_match_version:
        # The first PUT stored the row and failed before it started the job.
        return _start_backfill(record, now)
    if job.state == BackfillState.COMPLETED:
        return job
    if job.active:
        # The first PUT may have written the row and failed before it queued the message. A
        # second message is harmless: a worker's writes are conditional on the checkpoint.
        saved_match_backfill_store.enqueue(job)
        return job
    # Failed or cancelled: the repeat is the owner's retry.
    return _start_backfill(record, now)


@app.put("/search/saved-matches/<owner_ref>")
@tracer.capture_method
def put_saved_match(owner_ref: str):
    """Validate and store a saved match; the percolator index follows."""
    ctx = get_current_context()
    _authorize(ctx)
    parse_owner_ref(owner_ref)
    body = parse_request_body(app, PutSavedMatchRequest)

    try:
        target, _document, canonical = _validated_rule(body.rule)
    except RuleDocumentError as exc:
        return _invalid_rule_response(exc)

    record = SavedMatchRecord(
        tenant_id=ctx.tenant_id,
        owner_ref=owner_ref,
        saved_match_id=saved_match_id(ctx.tenant_id, owner_ref),
        target=target.value,
        saved_match_version=body.saved_match_version,
        rule_json=canonical,
    )
    now = datetime.now(UTC).isoformat()
    changed = saved_match_store.put(record, now)
    job = _backfill_for_put(record, changed, now)
    return _accepted(
        ctx.tenant_id,
        owner_ref,
        savedMatchVersion=record.saved_match_version,
        repeated=not changed,
        backfillId=job.backfill_id,
    )


@app.post("/search/saved-matches/<owner_ref>/backfill")
@tracer.capture_method
def backfill_saved_match(owner_ref: str):
    """Start a new backfill of a registered saved match."""
    ctx = get_current_context()
    _authorize(ctx)
    parse_owner_ref(owner_ref)
    record = saved_match_store.get(ctx.tenant_id, owner_ref)
    if record is None:
        raise NotFoundError("No saved match is registered under this ownerRef")
    job = _start_backfill(record, datetime.now(UTC).isoformat())
    return _accepted(
        ctx.tenant_id,
        owner_ref,
        savedMatchVersion=record.saved_match_version,
        backfillId=job.backfill_id,
    )


@app.post("/search/saved-matches/preview")
@tracer.capture_method
def preview_saved_match():
    """How many documents of the tenant a rule matches now. Stores nothing, starts nothing."""
    ctx = get_current_context()
    _authorize(ctx)
    body = parse_request_body(app, PreviewRequest)
    try:
        target, document, _canonical = _validated_rule(body.rule)
    except RuleDocumentError as exc:
        return _invalid_rule_response(exc)
    count = saved_match_preview.count(ctx.tenant_id, target.value, compile_rule(document))
    return json_response({"target": target.value, "count": count})


@app.delete("/search/saved-matches/<owner_ref>")
@tracer.capture_method
def delete_saved_match(owner_ref: str):
    """Remove a saved match. Answers 202 whether or not it was registered."""
    ctx = get_current_context()
    _authorize(ctx)
    parse_owner_ref(owner_ref)
    removed = saved_match_store.delete(ctx.tenant_id, owner_ref)
    # The job row of its backfill goes too, also when the saved match was already gone (a
    # delete that failed half way is repeated by the caller).
    saved_match_backfill_store.delete(ctx.tenant_id, owner_ref)
    return _accepted(ctx.tenant_id, owner_ref, removed=removed is not None)
