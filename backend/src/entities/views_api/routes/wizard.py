"""The guided-creation wizard's server half.

Six routes, four jobs.

**Planning** (`POST /entity-views/wizard/plan`) turns a type id plus the author's
answers into the explainable recommendation the review step renders. It writes
nothing, so it is safe to call on every step change — which the surface does,
because the section list an author orders in step 3 has to come from the same
rules that will compose the draft in step 5.

**Creating** (`POST /entity-views/wizard/draft`) re-plans from the SAME rules and
the SAME answers and creates the draft from its own output, then consumes the
saved answers. The client never sends a definition. That is the whole reason the
review step can promise determinism: if a composed document arrived from the
browser, "the same schema and the same answers always produce exactly this draft"
would be a claim about the client.

**Generating** (`POST /entity-views/wizard/generate`) is
the third starting point: a schema-constrained model call, validated by the publish
gate, given exactly one repair turn, and falling back to the deterministic
archetype draft when the model cannot produce something the gate accepts. It also
sends no definition, for the same reason and one more: "AI-generated" has to be a
fact about what this service did, not a label a caller can assert.

**Progress** (`GET`/`PUT`/`DELETE /entity-views/{entityTypeId}/wizard`) is "Save &
finish later" and its resume/discard pair. The answers live on their own
occ-protected WIZARD row: see ``view_definitions.build_wizard_row`` for why they
are not a field on the draft and are not in the definition contract.

## Why the archetype body is fetched, not embedded

``wizard_rules`` is pure and the archetype compositions are published platform
catalog content — the same documents an author can import directly. Reading them
over the declared Templates seam is what keeps the wizard's output and a direct
import of the same archetype the same document. It also means a re-released
archetype reaches the wizard without a deploy, which is the currency promise
template re-adopt keeps for published views.

## Permissions: all six routes require ``entity-views:create``

Including the DELETE. Discarding your own saved answers destroys no view, no
version and no draft — requiring ``entity-views:delete`` would make "abandon this
wizard" need a lifecycle-destructive capability, and an author who can start a
wizard but not walk away from it is a trap. The row is create-path scratch and
the create capability governs it.

``generate`` is create too, and not a capability of its own. What it produces is a
DRAFT, and the author's authority over drafts is what governs it; a separate
``entity-views:generate`` would be a permission that gates a technique rather than
an outcome. The one place it needs more is ``replace_existing_draft``, which
destroys a draft and therefore needs ``:delete``, exactly like the draft route.

"""

import rbac
from aws_lambda_powertools import Logger
from domain.errors import (
    DraftAlreadyExistsError,
    ViewPermissionDeniedError,
    WizardPlanNotInstantiableError,
    WizardProgressNotFoundError,
)
from domain.view_definitions import (
    INITIAL_REVISION,
    build_draft_row,
    build_wizard_row,
    next_revision,
    scope_for_partition,
)
from domain.wizard_rules import WizardAnswers, answers_from_wire
from handler import app, tracer
from infra.model_gateway import generation_configured
from infra.views_repository import ViewsRepository
from routes.definition_gate import (
    require_known_entity_type,
    validate_and_gate,
    writable_partition_for_request,
)
from routes.generation import (
    definition_without,
    deterministic_fallback_for,
    gated_or_fallen_back,
    generate_definition,
    plan_for_answers,
    provenance_for,
)

from models import (
    GenerationProvenanceResponse,
    ViewDraftDetailResponse,
    WizardAnswersModel,
    WizardDraftRequest,
    WizardGenerateRequest,
    WizardGenerateResponse,
    WizardPlanRequest,
    WizardPlanResponse,
    WizardProgressRequest,
    WizardProgressResponse,
)
from shared_utilities import (
    json_response,
    no_content_response,
    parse_request_body,
    utc_iso,
)
from shared_utilities.exceptions import ValidationError

logger = Logger(child=True)

_repository = ViewsRepository()

#: The provenance a wizard-created draft carries forever.
_PROVENANCE_WIZARD = "wizard"

#: The provenance an AI-path draft carries forever — INCLUDING one that fell back to the
#: deterministic archetype. See the generate route for why the fallback is not `wizard`.
_PROVENANCE_AI = "ai"


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------


@app.post("/entity-views/wizard/plan")
@tracer.capture_method
def wizard_plan():
    """Plan a view for a type from its schema and the author's answers. Writes nothing.

    The response is a Pydantic model, which matters here: ``json_response`` skips its
    recursive snake→camel converter for models, so the archetype's own ``header`` and
    ``graph`` blocks — authored camelCase documents carried verbatim — reach the client
    with ``titleBinding`` intact rather than rewritten to ``title_binding``.

    Raises:
        ViewPermissionDeniedError: 403 (ENTITYVIEW-009) without ``create``.
        ArchetypeUnavailableError: 503 (ENTITYVIEW-030) when the base cannot be read.
    """
    ctx = rbac.require_permission(rbac.PERM_CREATE)
    req = parse_request_body(app, WizardPlanRequest)
    answers = _answers_or_refuse(req.answers)

    partition_tenant_id = writable_partition_for_request(ctx.tenant_id)
    plan, chosen = plan_for_answers(
        req.entity_type_id,
        answers,
        partition_tenant_id=partition_tenant_id,
        tenant_id=ctx.tenant_id,
    )
    has_draft = _repository.get_draft(partition_tenant_id, req.entity_type_id) is not None

    return json_response(
        WizardPlanResponse.from_plan(
            plan,
            chosen=chosen,
            has_draft=has_draft,
            # Read here rather than on a capability route of its own: the surface asks
            # "what should step 1 offer" exactly when it asks for a plan, and a second
            # request for one boolean is a second thing that can be stale relative to
            # the first.
            ai_generation_available=generation_configured(),
        )
    )


@app.post("/entity-views/wizard/draft")
@tracer.capture_method
def wizard_draft():
    """Create the draft the review step showed, and consume the saved answers. 201.

    Raises:
        WizardPlanNotInstantiableError: 422 (ENTITYVIEW-031) — placeholders remain.
        UnknownPlanSectionError: 400 (ENTITYVIEW-032) — an excluded id is not in the plan.
        DraftAlreadyExistsError: 409 (ENTITYVIEW-004) — a draft already exists.
    """
    ctx = rbac.require_permission(rbac.PERM_CREATE)
    req = parse_request_body(app, WizardDraftRequest)
    answers = _answers_or_refuse(req.answers)

    partition_tenant_id = writable_partition_for_request(ctx.tenant_id)
    plan, _chosen = plan_for_answers(
        req.entity_type_id,
        answers,
        partition_tenant_id=partition_tenant_id,
        tenant_id=ctx.tenant_id,
    )
    if plan.definition is None:
        raise WizardPlanNotInstantiableError(placeholders=sorted(plan.unresolved_placeholders))

    definition = definition_without(plan, req.exclude_sections)

    # The SAME gate every other write goes through. A wizard draft is not
    # trusted for being ours: the archetype body came from a catalog this service does
    # not own, and the author's exclusions can legitimately leave a document the
    # publish rules refuse. The refusal the author then sees names the rule.
    entity_type_id, scope = validate_and_gate(definition, ctx.tenant_id)

    if req.replace_existing_draft and not ctx.has_permission(rbac.PERM_DELETE):
        # Checked AFTER validation and BEFORE any write, like every other refusal here: an
        # author who cannot destroy a draft must not reach the one write that does, and
        # telling them so is more useful than a 409 they have no way to resolve.
        raise ViewPermissionDeniedError(rbac.PERM_DELETE)

    now = utc_iso()
    row = build_draft_row(
        entity_type_id=entity_type_id,
        scope=scope,
        definition=definition,
        revision=INITIAL_REVISION,
        actor=ctx.user_id,
        now=now,
        generation_provenance=_PROVENANCE_WIZARD,
        # The RECIPE, so the rebuild route can re-run this request against today's facts.
        # Stored here rather than left on the WIZARD row because that row is CONSUMED by this
        # create, deliberately — see `_consume_progress`.
        generation_answers=answers.to_dict(),
    )
    if req.replace_existing_draft:
        _repository.replace_draft(partition_tenant_id, row)
    else:
        _repository.put_draft(partition_tenant_id, entity_type_id, row, expected_revision=None)

    _consume_progress(partition_tenant_id, entity_type_id)

    return json_response(ViewDraftDetailResponse.from_row(row), status_code=201)


# ---------------------------------------------------------------------------
# Save & finish later / resume / discard
# ---------------------------------------------------------------------------


@app.get("/entity-views/<entity_type_id>/wizard")
@tracer.capture_method
def get_wizard_progress(entity_type_id: str):
    """Return saved answers plus the resume pre-check. 404 when nothing was saved."""
    ctx = rbac.require_permission(rbac.PERM_CREATE)
    partition_tenant_id = writable_partition_for_request(ctx.tenant_id)

    row = _repository.get_wizard(partition_tenant_id, entity_type_id)
    if row is None:
        raise WizardProgressNotFoundError(
            f"No saved wizard progress for entity type '{entity_type_id}'"
        )

    return json_response(
        _progress_response(entity_type_id, row, partition_tenant_id=partition_tenant_id)
    )


@app.put("/entity-views/<entity_type_id>/wizard")
@tracer.capture_method
def put_wizard_progress(entity_type_id: str):
    """Save the wizard's answers under occ. Returns the saved row and the pre-check."""
    ctx = rbac.require_permission(rbac.PERM_CREATE)
    req = parse_request_body(app, WizardProgressRequest)
    answers = _answers_or_refuse(req.answers)

    partition_tenant_id = writable_partition_for_request(ctx.tenant_id)
    scope = scope_for_partition(partition_tenant_id)

    # Read for creation provenance only; the conditional write below still guards the
    # race, exactly as `update_draft` does.
    existing = _repository.get_wizard(partition_tenant_id, entity_type_id) or {}
    row = build_wizard_row(
        entity_type_id=entity_type_id,
        scope=scope,
        answers=answers.to_dict(),
        revision=INITIAL_REVISION if req.revision is None else next_revision(req.revision),
        actor=ctx.user_id,
        now=utc_iso(),
        created_by=existing.get("created_by"),
        created_at=existing.get("created_at"),
        step=req.step,
        exclude_sections=req.exclude_sections,
    )
    _repository.put_wizard(partition_tenant_id, entity_type_id, row, expected_revision=req.revision)

    return json_response(
        _progress_response(entity_type_id, row, partition_tenant_id=partition_tenant_id)
    )


@app.delete("/entity-views/<entity_type_id>/wizard")
@tracer.capture_method
def delete_wizard_progress(entity_type_id: str):
    """Discard saved wizard answers. 204, or 404 when there were none."""
    ctx = rbac.require_permission(rbac.PERM_CREATE)
    partition_tenant_id = writable_partition_for_request(ctx.tenant_id)

    if not _repository.delete_wizard(partition_tenant_id, entity_type_id):
        raise WizardProgressNotFoundError(
            f"No saved wizard progress for entity type '{entity_type_id}'"
        )

    return no_content_response()


# ---------------------------------------------------------------------------
# The shared planning path
# ---------------------------------------------------------------------------


def _consume_progress(partition_tenant_id: str, entity_type_id: str) -> None:
    """Delete the saved answers now that they produced a draft. Best effort.

    The draft exists; a surviving WIZARD row would only make the management surface
    show ``◔ Wizard in progress`` next to a draft that already came out of it, which
    the author can clear with Discard. Failing the create over it would throw away a
    draft that is already written — the outcome the author actually asked for.
    """
    try:
        _repository.delete_wizard(partition_tenant_id, entity_type_id)
    except Exception:  # noqa: BLE001 — a secondary cleanup must not fail the create
        logger.exception(
            "wizard answers survived a successful draft create",
            extra={"entity_type_id": entity_type_id},
        )


def _answers_or_refuse(model: WizardAnswersModel) -> WizardAnswers:
    """Normalize wire answers into rule input, turning a bad vocabulary into a 400.

    ``answers_from_wire`` and ``base_for_answers`` raise ``ValueError`` for an
    unrecognized starting point / archetype, and (on the deterministic routes) for the AI
    starting point, because they are pure domain code with no HTTP vocabulary. Translating
    here keeps that true and keeps the refusal a 400 rather than a 500.
    """
    try:
        return answers_from_wire(model.model_dump(by_alias=True))
    except ValueError as exc:
        raise ValidationError(str(exc), field="answers") from exc


def _answers_from_row(stored: object) -> WizardAnswers:
    """Saved answers as rule input, with a stale vocabulary reported honestly.

    ``answers_from_wire`` is strict about the archetype and starting-point
    vocabularies, and a row saved before an archetype was withdrawn can hold a ``kind``
    that no longer exists. Letting that ``ValueError`` escape would make RESUME a 500 —
    an unrecoverable dead end on the one surface whose job is to get the author moving
    again. A 400 that says the saved answers are stale points at Discard, which is the
    action that actually helps.
    """
    try:
        return answers_from_wire(stored)
    except ValueError as exc:
        raise ValidationError(
            f"Saved wizard answers are no longer valid ({exc}); discard them and start again",
            field="answers",
        ) from exc


def _progress_response(
    entity_type_id: str, row: dict, *, partition_tenant_id: str
) -> WizardProgressResponse:
    """The saved answers plus the resume pre-check, from one draft read.

    The pre-check rides the progress read rather than being a second client request
    because "resume" and "a draft already exists" have to be known together: a surface
    that offers resume first and discovers the draft afterwards offers a CTA that 409s.
    """
    draft = _repository.get_draft(partition_tenant_id, entity_type_id) or {}
    provenance = draft.get("generation_provenance")
    revision = row.get("revision")
    stored_exclusions = row.get("exclude_sections")
    return WizardProgressResponse(
        entity_type_id=entity_type_id,
        revision=int(revision) if revision is not None else INITIAL_REVISION,
        answers=WizardAnswersModel.model_validate(_answers_from_row(row.get("answers")).to_dict()),
        step=row.get("step"),
        exclude_sections=[
            value
            for value in (stored_exclusions if isinstance(stored_exclusions, list) else [])
            if isinstance(value, str) and value
        ],
        updated_at=row.get("updated_at"),
        updated_by=row.get("updated_by"),
        has_draft=bool(draft),
        draft_generation_provenance=(
            str(provenance) if isinstance(provenance, str) and provenance else None
        ),
    )


# ---------------------------------------------------------------------------
# Generation (the wizard's third path)
# ---------------------------------------------------------------------------


@app.post("/entity-views/wizard/generate")
@tracer.capture_method
def wizard_generate():
    """Generate a draft with the model, validating → one repair → deterministic fallback.

    201 on every branch of the LOOP. There is no "generation failed" status, because the
    fallback is always valid: every branch ends in a document, and the response carries the
    honest account of which branch ran beside it. A 5xx for a model that did not answer would
    tell an author their type cannot have a page.

    ## What is checked BEFORE the model is paid for

    Three refusals, in this order, all of them ahead of the invocation:

    1. ``entity-views:create`` — the route's own gate;
    2. ``entity-views:delete`` when replacing a draft — an author who cannot land the result
       must not spend a model call producing one;
    3. the entity TYPE must be one this service will accept (``require_known_entity_type``),
       and a draft must not already exist unless the author asked to replace it.

    (3) is the pair that a first cut left out, and both were reachable: the type check lives
    inside ``validate_and_gate``, which runs AFTER the loop, so an unknown or deprecated type
    burned up to three invocations and then answered ENTITYVIEW-002; and a plain create over
    an existing draft burned the same and then answered 409. Neither refusal is one the model
    could have changed. The draft read is a single ``get_draft`` — the same read the plan route
    already makes to compute ``hasDraft``.

    ## The gate is the SAME gate, and it runs on the model's output

    ``validate_and_gate`` is what every other write goes through. The loop's own
    ``validate`` runs the same rules at publish strictness, so a document that reaches the
    write has been judged twice by one validator. The second call is not redundant: the loop
    judges a CANDIDATE, and only the gate resolves the scope and entity-type id the row is
    keyed on. If the gate refuses anyway — the facts can move between the loop's last read and
    the write — the model's document is dropped and the deterministic fallback is stored
    instead, which is the same recovery the loop itself would have taken.

    ## The fallback is planned from CURRENT facts, lazily

    ``fallback_definition`` re-plans through ``plan_for_answers`` — the same one function the
    deterministic paths use — and is passed as a callable so a successful generation never
    pays for a plan it discards. That also makes the AC's restart clause sound: a fallback
    reached after the facts moved is planned from the facts as they are now.

    ## Where a 4xx/5xx IS still possible, stated rather than implied

    The fallback is only as available as the archetype it plans from. A Templates seam that
    cannot answer raises ``ArchetypeUnavailableError`` (503) and an archetype that cannot be
    instantiated for this type raises ``WizardPlanNotInstantiableError`` (422) — the SAME two
    refusals ``POST wizard/draft`` raises for the same answers, not generation-specific ones.
    "There is always a draft" is a claim about the model never being the reason there is not.

    Raises:
        ViewPermissionDeniedError: 403 (ENTITYVIEW-009) without ``create``, or without
            ``delete`` when replacing an existing draft.
        UnknownEntityTypeError: 400 (ENTITYVIEW-002) — the type does not exist.
        TypeCatalogUnavailableError: 503 (ENTITYVIEW-038) — the owner could not be asked.
        DraftAlreadyExistsError: 409 (ENTITYVIEW-004) — checked before the model spend.
        ArchetypeUnavailableError: 503 (ENTITYVIEW-030) — the fallback's base is unreadable.
        WizardPlanNotInstantiableError: 422 (ENTITYVIEW-031) — placeholders remain.
    """
    ctx = rbac.require_permission(rbac.PERM_CREATE)
    req = parse_request_body(app, WizardGenerateRequest)
    answers = _answers_or_refuse(req.answers)

    partition_tenant_id = writable_partition_for_request(ctx.tenant_id)

    if req.replace_existing_draft and not ctx.has_permission(rbac.PERM_DELETE):
        # BEFORE the model call, not after: spending a model invocation on an author who
        # cannot land the result is a cost with no possible outcome.
        raise ViewPermissionDeniedError(rbac.PERM_DELETE)

    # The two refusals the model cannot change, both ahead of the spend. The type check is
    # the SAME function `validate_and_gate` runs, so it cannot answer differently later.
    require_known_entity_type(ctx.tenant_id, req.entity_type_id)
    existing_draft = _repository.get_draft(partition_tenant_id, req.entity_type_id)
    if existing_draft is not None and not req.replace_existing_draft:
        raise DraftAlreadyExistsError(
            draft_author=existing_draft.get("updated_by") or existing_draft.get("created_by"),
            draft_updated_at=existing_draft.get("updated_at"),
        )

    now = utc_iso()
    # ONE generator, shared with the rebuild route. A second copy of the bundle /
    # validate / repair / fallback assembly here is the "two composers" mistake a
    # already paid for once: a rebuild whose generation differed from the original's would make
    # "rebuilt from the current schema" a comparison between two different generators.
    result, provenance = generate_definition(
        req.entity_type_id,
        answers,
        partition_tenant_id=partition_tenant_id,
        tenant_id=ctx.tenant_id,
        now=now,
    )

    # The model has no business choosing which type or partition it wrote for, so both are
    # taken from the gate's answer rather than from the document's own `entityTypeId`.
    result, entity_type_id, scope = gated_or_fallen_back(
        result,
        ctx.tenant_id,
        deterministic_fallback_for(
            req.entity_type_id,
            answers,
            partition_tenant_id=partition_tenant_id,
            tenant_id=ctx.tenant_id,
        ),
    )
    # RE-DERIVED after the gate, because the recovery can change the outcome and the residual
    # findings. A record built before it would say `generated` beside the archetype draft.
    provenance = provenance_for(result, now=now)
    row = build_draft_row(
        entity_type_id=entity_type_id,
        scope=scope,
        definition=result.definition,
        revision=INITIAL_REVISION,
        actor=ctx.user_id,
        now=now,
        # `ai` even on a fallback: the AI path is HOW this draft came to exist, and the
        # provenance record says which branch produced the document. Labelling a fallback
        # `wizard` would make the two paths indistinguishable on the management surface
        # while telling the author their AI request was a rules run.
        generation_provenance=_PROVENANCE_AI,
        generation_record=provenance,
        generation_answers=answers.to_dict(),
    )
    if req.replace_existing_draft:
        _repository.replace_draft(partition_tenant_id, row)
    else:
        _repository.put_draft(partition_tenant_id, entity_type_id, row, expected_revision=None)

    _consume_progress(partition_tenant_id, entity_type_id)

    logger.info(
        "Entity view draft generated",
        extra={
            "entity_type_id": entity_type_id,
            "outcome": result.outcome,
            "used_model": result.used_model,
            "restarts": result.restarts,
            "attempts": len(result.attempts),
            "residual_findings": len(result.residual_findings),
        },
    )

    return json_response(
        WizardGenerateResponse(
            draft=ViewDraftDetailResponse.from_row(row),
            generation=GenerationProvenanceResponse.from_record(provenance),
        ),
        status_code=201,
    )
