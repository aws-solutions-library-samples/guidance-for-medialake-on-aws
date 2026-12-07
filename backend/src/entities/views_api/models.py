"""Pydantic request/response models for the Entity Views API.

The definition **body** is a schema-validated document (see
``contracts/entity-view-definition/``) and rides these models verbatim — it is
already camelCase, so alias generation only touches the row-level metadata
fields. Wire naming: ``revision`` = the optimistic-concurrency token,
``version`` = the lifecycle ``VERSION#{n}``.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from shared_utilities.models import BaseRequest, BaseResponse

# Row statuses on the wire (derived from the store's UPPERCASE row kinds —
# store vocabulary never leaks onto the wire).
STATUS_DRAFT = "draft"
STATUS_ACTIVE = "active"

_ROW_KIND_TO_STATUS = {"DRAFT": STATUS_DRAFT, "ACTIVE": STATUS_ACTIVE}


class UpdateDraftRequest(BaseRequest):
    """``PUT /entity-views/{entityTypeId}/draft`` body — occ save envelope.

    ``revision`` is the token the caller read; a mismatch is ENTITYVIEW-003.
    """

    revision: int = Field(..., ge=1, description="The occ revision the caller read")
    definition: dict[str, Any] = Field(..., description="The full definition document")


class RollbackRequest(BaseRequest):
    """``POST /entity-views/{entityTypeId}/rollback`` body — the target version.

    ``version`` is the lifecycle ``VERSION#{n}`` to re-promote (never the occ
    ``revision``).
    """

    version: int = Field(..., ge=1, description="The published version to re-promote")


class ViewLifecycleResponse(BaseResponse):
    """Publish/archive/rollback result envelope: which version, where."""

    entity_type_id: str
    scope: str
    version: int


# ---------------------------------------------------------------------------
# Generation provenance
# ---------------------------------------------------------------------------
#
# Declared HERE, above its consumers, rather than beside the wizard's generate route models at
# the bottom of this file. `ViewDraftDetailResponse` embeds it (6.2 renders provenance
# pre-publish) and `RebuildResponse` does too, and Pydantic resolves a forward reference at
# class-creation time — a model annotated with a name defined later in the same module raises
# `PydanticUserError` on import, which is a Lambda that fails to start rather than a test that
# fails.


class GenerationAttemptResponse(BaseResponse):
    """One model attempt's audit line (rendered by the builder's inspector).

    ``invoked`` separates a real model call from a bookkeeping row: restart markers are in
    this list because they are part of what happened, and a surface that counted rows to
    answer "how many times did we ask a model?" would over-report.
    """

    kind: str
    parsed: bool
    finding_count: int
    invoked: bool = True


class GenerationProvenanceResponse(BaseResponse):
    """What the generation run actually did — the honest account.

    All five provenance fields, from two sources that must not be confused. Everything at this
    level is what the loop OBSERVED and no model can misreport. ``model_notes`` is the model's own
    unverified account of its reasoning — its own object, absent on every fallback branch, and
    labelled as a claim wherever it renders.
    """

    outcome: str
    used_model: bool
    model_id: str | None = None
    generated_at: str | None = None
    bundle_fingerprint: str | None = None
    restarts: int = 0
    recommended_archetype: str | None = None
    detected_signals: list[str] = Field(default_factory=list)
    exemplar_count: int = 0
    attempts: list[GenerationAttemptResponse] = Field(default_factory=list)
    # Plain dicts, following `ViewFlagsResponse.findings` rather than
    # introducing a second finding model: a finding is `{code, field, rule, message,
    # severity}` and the surface renders it as prose either way.
    residual_findings: list[dict[str, Any]] = Field(default_factory=list)
    #: Tokens, latency, cost and the finish reason for the call that produced the document —
    #: The provenance record's "model metadata". Empty when the seam reported none; an empty block is not the
    #: same claim as "the model used zero tokens", so nothing is defaulted into it.
    telemetry: dict[str, Any] = Field(default_factory=dict)
    #: The MODEL's own claims: uncalibrated confidence, assumptions, rationale per major choice,
    #: unresolved questions. In their OWN object because every other field here is
    #: something the loop OBSERVED, and a confidence rendered beside a measured finding count
    #: would read as a measurement. Empty on every fallback branch — the model's account
    #: describes a document that was discarded.
    model_notes: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> GenerationProvenanceResponse:
        """Map the stored record onto the wire.

        Reads the record DEFENSIVELY: it is persisted on a draft row, so a row written by an
        earlier deployment of this feature must render rather than 500 a detail read.
        """
        return cls(
            outcome=str(record.get("outcome") or ""),
            used_model=bool(record.get("usedModel")),
            model_id=record.get("modelId"),
            generated_at=record.get("generatedAt"),
            bundle_fingerprint=record.get("bundleFingerprint"),
            restarts=int(record.get("restarts") or 0),
            recommended_archetype=record.get("recommendedArchetype"),
            detected_signals=[
                str(s) for s in (record.get("detectedSignals") or []) if isinstance(s, str)
            ],
            exemplar_count=int(record.get("exemplarCount") or 0),
            attempts=[
                GenerationAttemptResponse(
                    kind=str(a.get("kind") or ""),
                    parsed=bool(a.get("parsed")),
                    finding_count=int(a.get("findingCount") or 0),
                    # Absent on a row written before `invoked` existed. Defaulting to TRUE
                    # there is the honest read: every attempt those rows recorded WAS an
                    # invocation except the restart markers, and a row that old has none.
                    invoked=bool(a.get("invoked", True)),
                )
                for a in (record.get("attempts") or [])
                if isinstance(a, dict)
            ],
            telemetry=(
                dict(record["telemetry"]) if isinstance(record.get("telemetry"), dict) else {}
            ),
            model_notes=(
                dict(record["modelNotes"]) if isinstance(record.get("modelNotes"), dict) else {}
            ),
            residual_findings=[
                f for f in (record.get("residualFindings") or []) if isinstance(f, dict)
            ],
        )


class ViewSummaryResponse(BaseResponse):
    """One view row summary (list items — no definition body)."""

    entity_type_id: str
    scope: str
    status: str
    schema_version: str | None = None
    revision: int | None = None
    version: int | None = None
    created_at: str | None = None
    created_by: str | None = None
    updated_at: str | None = None
    updated_by: str | None = None
    #: HOW this document came to exist: ``blank|template|clone|wizard|ai``.
    #:
    #: Meaningful on DRAFT and VERSION rows, which is where the writers stamp it;
    #: ``build_active_row`` carries no lineage by contract, so an ACTIVE row honestly
    #: reports ``blank``. Exposed because publishing a WIZARD draft over a live view
    #: needs the explicit supersede acknowledgment, and the editor cannot tell a wizard
    #: draft from a hand-authored one without being told.
    generation_provenance: str = "blank"

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> ViewSummaryResponse:
        """Map a stored view row (snake_case attrs) onto the wire summary."""
        revision = row.get("revision")
        version = row.get("version")
        provenance = row.get("generation_provenance")
        return cls(
            entity_type_id=row.get("entity_type_id") or "",
            scope=row.get("scope") or "tenant",
            status=_ROW_KIND_TO_STATUS.get(str(row.get("row_kind")), STATUS_DRAFT),
            schema_version=row.get("schema_version"),
            revision=int(revision) if revision is not None else None,
            version=int(version) if version is not None else None,
            created_at=row.get("created_at"),
            created_by=row.get("created_by"),
            updated_at=row.get("updated_at"),
            updated_by=row.get("updated_by"),
            generation_provenance=(
                str(provenance) if isinstance(provenance, str) and provenance else "blank"
            ),
        )


class ViewDraftDetailResponse(ViewSummaryResponse):
    """A draft row with its full definition body (POST/PUT/GET detail).

    ``next_version`` is the server read model behind the editor's "Draft vN"
    display — latest published version + 1. Populated on the GET detail read
    (where the versions query already rides); ``None`` elsewhere.
    """

    definition: dict[str, Any] = Field(default_factory=dict)
    next_version: int | None = None
    #: The AI run's own account, when this draft came from one (generation stores it, the inspector renders
    #: it). Absent on every other provenance — the surface must not show an empty provenance
    #: panel beside a wizard draft and imply a generation with nothing to report.
    generation: GenerationProvenanceResponse | None = None

    @classmethod
    def from_row(
        cls, row: dict[str, Any], *, next_version: int | None = None
    ) -> ViewDraftDetailResponse:
        """Map a stored draft row onto the wire detail (definition verbatim)."""
        summary = ViewSummaryResponse.from_row(row)
        record = row.get("generation_record")
        return cls(
            **summary.model_dump(by_alias=False),
            definition=row.get("definition") or {},
            next_version=next_version,
            generation=(
                GenerationProvenanceResponse.from_record(record)
                if isinstance(record, dict) and record
                else None
            ),
        )


class ViewFlagResponse(BaseResponse):
    """One drift-plane conclusion about a view.

    ``count`` is present only where a number is the point — how many stale bindings, how
    many missing workflows — so a surface never renders "1" beside an already-singular
    chip.
    """

    kind: str
    severity: str
    message: str
    count: int | None = None


class ViewFlagsResponse(BaseResponse):
    """The FLAGS carrier row on the wire.

    ## Present-and-empty is not the same as absent

    A view that has never been checked carries **no** ``flags`` object at all; a view that
    was checked and is clean carries one with an empty list and a ``checkedAt``. Those are
    different facts and the management surface needs both — collapsing them would let a
    never-checked view read as healthy.

    ``fieldSetResolved`` is the same "clean vs unchecked" distinction the semantic gate
    already publishes, carried here for the same reason: no findings on an unresolvable
    type is silence, not a pass.

    ``checkedVersion`` is the lifecycle version whose body was validated, so a flag can
    never be misread as applying to a version published after the check.
    """

    flags: list[ViewFlagResponse] = Field(default_factory=list)
    findings: list[dict[str, Any]] = Field(default_factory=list)
    needs_attention: bool = False
    field_set_resolved: bool = True
    checked_version: int | None = None
    checked_at: str | None = None
    checked_by: str | None = None
    trigger: str | None = None

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> ViewFlagsResponse:
        """Map a stored FLAGS row onto the wire shape."""
        raw_flags = row.get("flags")
        checked_version = row.get("checked_version")
        return cls(
            flags=[
                ViewFlagResponse(
                    kind=str(flag.get("kind") or ""),
                    severity=str(flag.get("severity") or ""),
                    message=str(flag.get("message") or ""),
                    count=int(flag["count"]) if flag.get("count") is not None else None,
                )
                for flag in (raw_flags if isinstance(raw_flags, list) else [])
                if isinstance(flag, dict)
            ],
            findings=[f for f in (row.get("findings") or []) if isinstance(f, dict)],
            needs_attention=bool(row.get("needs_attention")),
            field_set_resolved=bool(row.get("field_set_resolved", True)),
            checked_version=int(checked_version) if checked_version is not None else None,
            checked_at=row.get("checked_at"),
            checked_by=row.get("checked_by"),
            trigger=row.get("trigger"),
        )


class ViewVersionResponse(BaseResponse):
    """One published version, without its body (the history behind rollback).

    ``is_current`` is computed against the live ACTIVE pointer rather than assumed to be
    the highest version: rollback re-promotes a prior version without minting a new one, so
    after one rollback the current version is NOT the maximum, and a panel that assumed it
    was would offer "roll back" to the version readers are already being served.

    ``editors`` is the draft's authorship trail, carried onto the version row at publish so
    it survives the draft's deletion.
    """

    version: int
    is_current: bool = False
    scope: str | None = None
    schema_version: str | None = None
    #: The publish actor and instant — this row's own provenance.
    created_at: str | None = None
    created_by: str | None = None
    editors: list[str] = Field(default_factory=list)
    generation_provenance: str = "blank"
    source_template: str | None = None
    source_version: str | None = None

    @classmethod
    def from_row(cls, row: dict[str, Any], *, current_version: Any = None) -> ViewVersionResponse:
        """Map a stored VERSION row onto the wire item (definition deliberately dropped)."""
        raw_version = row.get("version")
        try:
            version = int(raw_version)
        except (TypeError, ValueError):
            version = 0
        try:
            current = int(current_version) if current_version is not None else None
        except (TypeError, ValueError):
            current = None
        return cls(
            version=version,
            is_current=current is not None and current == version,
            scope=row.get("scope"),
            schema_version=row.get("schema_version"),
            created_at=row.get("created_at"),
            created_by=row.get("created_by"),
            editors=[e for e in (row.get("editors") or []) if isinstance(e, str)],
            generation_provenance=str(row.get("generation_provenance") or "blank"),
            source_template=row.get("source_template"),
            source_version=row.get("source_version"),
        )


class ViewOverviewItemResponse(BaseResponse):
    """One entity type's governance state — a row of the management surface.

    ## `status` and `consumersSee` are different questions

    They disagree for two of the five statuses, by design: an ARCHIVED tenant view resolves
    to the platform default, and an unpublished DRAFT resolves to the generic
    fallback. The surface renders both columns because that mismatch is what an admin opens
    it to find — see ``domain/view_overview.py``.

    ## `checkedAt: null` means NEVER CHECKED

    Not "checked and clean". A view the drift plane has never seen carries no conclusions
    and must not render as healthy; one it checked and found clean carries an empty
    ``flags`` list AND a timestamp. Same present-and-empty-is-not-absent contract
    {@link ViewFlagsResponse} states.

    ## `sourceCurrency: unknown` means THE SEAM FAILED

    Not "no source" — that is ``none``. Currency comes from a live bulk read of the
    Templates currency surface (Templates owns lineage, targeting and availability,
    so it answers and nothing caches it). When that read fails, every row it could not
    answer reports ``unknown``, and the surface says "currency unavailable" rather than
    implying the view is current. ``sourceTemplate`` / ``sourceVersion`` come from the
    same answer, falling back to the row's own lineage passthrough.
    """

    entity_type_id: str
    display_name: str | None = None
    #: ``False`` when a view row exists for a type the projection has no record of. Such a
    #: row is still listed — readers may be resolving it, so hiding it would misreport a
    #: live document.
    type_present: bool = True
    type_origin: str | None = None
    status: str
    consumers_see: str
    version: int | None = None
    draft_next_version: int | None = None
    #: The draft's occ token — what a rebuild-accept must present. NOT the same as
    #: ``draft_next_version``, which is what a PUBLISH would mint.
    draft_revision: int | None = None
    #: Why a rebuild is NOT on offer, or absent when it is. One of
    #: ``template`` / ``no-recipe`` / ``answers-unavailable`` — the same vocabulary
    #: ENTITYVIEW-042's ``details.reason`` uses, because it is the same decision, made once, on
    #: the server. The surface renders the answer instead of re-deriving it.
    rebuild_refusal: str | None = None
    has_draft: bool = False
    platform_version: int | None = None
    version_count: int = 0
    generation_provenance: str = "blank"
    source_template: str | None = None
    source_version: str | None = None
    source_currency: str = "unknown"
    flags: list[ViewFlagResponse] = Field(default_factory=list)
    needs_attention: bool = False
    checked_at: str | None = None
    field_set_resolved: bool = True
    #: Saved wizard answers exist for this type — the ``◔ Wizard in progress``
    #: chip and its resume/discard actions. Not a member of ``flags``: see
    #: ``ViewOverviewRow.wizard_in_progress`` for why a second flag producer was refused.
    wizard_in_progress: bool = False
    wizard_updated_at: str | None = None
    wizard_updated_by: str | None = None

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> ViewOverviewItemResponse:
        """Map a folded ``ViewOverviewRow`` dict onto the wire item."""
        return cls(
            **{key: value for key, value in row.items() if key != "flags"},
            flags=[
                ViewFlagResponse(
                    kind=str(flag.get("kind") or ""),
                    severity=str(flag.get("severity") or ""),
                    message=str(flag.get("message") or ""),
                    count=int(flag["count"]) if flag.get("count") is not None else None,
                )
                for flag in row.get("flags") or []
                if isinstance(flag, dict)
            ],
        )


class ViewDetailResponse(BaseResponse):
    """``GET /entity-views/{entityTypeId}`` — draft + active summary, and drift flags."""

    entity_type_id: str
    draft: ViewDraftDetailResponse | None = None
    active: ViewDraftDetailResponse | None = None
    #: The drift plane's last conclusion, or absent when this view has never been checked.
    flags: ViewFlagsResponse | None = None


# ---------------------------------------------------------------------------
# The guided-creation wizard
# ---------------------------------------------------------------------------


class WizardAnswersModel(BaseRequest):
    """The author's answers, as they travel and as they are stored.

    A ``BaseRequest`` rather than a response model because it is genuinely INPUT on
    three routes (plan, draft, save-progress) and is echoed back verbatim on the
    fourth (resume). Round-tripping the same shape is the point: a resume that
    returned a different vocabulary than the save accepted would need a translation
    layer whose only job is to disagree with itself eventually.

    Validation of the two enum answers lives in ``wizard_rules.answers_from_wire``,
    not here. The rules module owns the archetype and starting-point vocabularies, and
    a Pydantic ``Literal`` restating them is a second copy that goes stale the day an
    archetype is added.
    """

    starting_point: str = Field(
        "template",
        description=(
            "blank | template | ai. 'ai' is accepted by POST /entity-views/wizard/generate "
            "and refused by the deterministic plan/draft routes, which have no model behind "
            "them"
        ),
    )
    kind: str | None = Field(None, description="Author-declared archetype, or absent")
    priorities: list[str] = Field(
        default_factory=list, description="Section ids, most important first"
    )
    graph: bool = Field(True, description="Does the author want graph exploration?")
    scanning: bool = Field(True, description="Is this page for quick scanning?")


class WizardPlanRequest(BaseRequest):
    """``POST /entity-views/wizard/plan`` body — plan a view, write nothing."""

    entity_type_id: str = Field(..., min_length=1, description="The type to plan for")
    answers: WizardAnswersModel = Field(
        default_factory=WizardAnswersModel, description="The author's answers so far"
    )


class WizardDraftRequest(BaseRequest):
    """``POST /entity-views/wizard/draft`` body — create the draft from the plan.

    ## The client sends ANSWERS, never a definition

    The server re-plans from the same rules and the same answers and creates the draft
    from ITS OWN output. A route that accepted a composed definition would let a client
    post something the review step never showed, and the determinism the review step
    promises ("the same schema and the same answers always produce exactly this draft")
    would be a claim about the client rather than about the platform.

    ``exclude_sections`` is the include-toggle state — the one thing the author changes
    that the rules cannot derive. Ids not in the plan are refused (ENTITYVIEW-032).
    """

    entity_type_id: str = Field(..., min_length=1, description="The type to create for")
    answers: WizardAnswersModel = Field(
        default_factory=WizardAnswersModel, description="The author's final answers"
    )
    exclude_sections: list[str] = Field(
        default_factory=list, description="Plan section ids the author turned off"
    )
    replace_existing_draft: bool = Field(
        False,
        description="Replace an existing draft (the resume dialog's discard-and-recreate)",
    )


class WizardProgressRequest(BaseRequest):
    """``PUT /entity-views/{entityTypeId}/wizard`` body — save & finish later.

    ``revision`` absent means "I believe there is nothing saved yet" (a create guarded
    on absence); an integer is an occ save against that revision. Both collide into
    ENTITYVIEW-029 carrying the revision to adopt.
    """

    answers: WizardAnswersModel = Field(..., description="The answers to save")
    revision: int | None = Field(
        None, ge=1, description="The occ revision the caller read, or absent to create"
    )
    step: str | None = Field(None, description="The step the author left from (resume hint)")
    exclude_sections: list[str] = Field(
        default_factory=list, description="The review step's include-toggle state"
    )


class WizardProgressResponse(BaseResponse):
    """Saved wizard answers plus what the resume path needs to decide what to offer.

    ``has_draft`` is the AC's resume pre-check, answered HERE rather than by a second
    client request: "resume" and "a draft already exists for this type" have to be
    known together or the surface offers a resume that then fails to create anything.
    ``draft_generation_provenance`` says whether that draft came from a wizard run,
    because "open the draft you already made" and "you have a hand-authored draft on
    this type" are different sentences.
    """

    entity_type_id: str
    revision: int
    answers: WizardAnswersModel
    step: str | None = None
    #: The review step's include toggles, so a resume does not silently re-enable sections
    #: the author turned off. NOT part of ``answers``: it is a decision about one plan.
    exclude_sections: list[str] = Field(default_factory=list)
    updated_at: str | None = None
    updated_by: str | None = None
    has_draft: bool = False
    draft_generation_provenance: str | None = None


class WizardPlanSectionResponse(BaseResponse):
    """One planned section, with the signal that put it there and why it is off."""

    section_id: str
    component: str
    #: The schema signal that justified this section — the review step's chip.
    signal: str
    #: Rule-hidden: the type cannot bind what this section wants. Ships inert.
    hidden: bool = False
    hidden_reason: str | None = None
    #: Answer-excluded: the author said no. Never written to the definition.
    excluded_by_answer: bool = False
    excluded_reason: str | None = None
    #: Whether the include toggle starts on.
    included_by_default: bool = True
    #: Whether this component counts as CONTENT for the publish gate's rule 025. The review
    #: step warns when the included set is all chrome, because that draft can never publish.
    is_content: bool = True
    #: A reference removed so the section could ship publishable.
    dropped_binding: str | None = None
    #: A binding re-pointed at this type's own fields.
    rebound_binding: str | None = None


class WizardCannotBindResponse(BaseResponse):
    """One honest can't-bind row: what this type cannot support, and the consequence."""

    section_id: str
    component: str
    reason: str | None = None
    #: ``hidden`` (ships inert) or ``reference-removed`` (ships, minus a reference).
    outcome: str
    dropped_binding: str | None = None


class WizardRecommendationResponse(BaseResponse):
    """What the RULES concluded — never what the author chose instead."""

    archetype: str
    base_template: str
    deciding_signals: list[str] = Field(default_factory=list)
    #: ``[{archetype, reason}]`` — the ladder rungs that did not apply, in order.
    rejected: list[dict[str, Any]] = Field(default_factory=list)


class WizardChosenBaseResponse(BaseResponse):
    """The base actually planned against, and whether it overrides the recommendation.

    Separate from {@link WizardRecommendationResponse} deliberately. Folding the two
    would leave one ``baseTemplate`` on the wire that is sometimes the engine's answer
    and sometimes the author's, and the recommendation card exists precisely to say
    which — "you chose media; the rules read this as an event" is the sentence the wizard's
    explainability is for.
    """

    archetype: str
    base_template: str
    entry_id: str
    version: str
    override: bool = False


class WizardPlanResponse(BaseResponse):
    """``POST /entity-views/wizard/plan`` — the whole explainable recommendation."""

    entity_type_id: str
    recommendation: WizardRecommendationResponse
    chosen: WizardChosenBaseResponse
    #: Every signal the type exhibits, not just the deciding ones (the chips).
    detected_signals: list[str] = Field(default_factory=list)
    sections: list[WizardPlanSectionResponse] = Field(default_factory=list)
    relationship_profiles: dict[str, str] = Field(default_factory=dict)
    graph_default: dict[str, Any] = Field(default_factory=dict)
    header_default: dict[str, Any] = Field(default_factory=dict)
    #: Non-empty means NOT instantiable — the CTA cannot create a draft yet.
    unresolved_placeholders: list[str] = Field(default_factory=list)
    #: Ordering answers this base has no section for (the author changed base).
    stale_priorities: list[str] = Field(default_factory=list)
    #: The archetype header's title binding when this type does not declare that field.
    #: Publish rule 026 refuses it later, so the review step says it now.
    header_unbindable: str | None = None
    cannot_bind: list[WizardCannotBindResponse] = Field(default_factory=list)
    explanation: str = ""
    #: Whether the CTA can create a draft from this plan at all.
    instantiable: bool = False
    #: What the CTA counts. The VISIBLE, INCLUDED sections — not plan rows: a hidden
    #: row is in the plan and not on the page, and the mockup's "8 sections" counts
    #: rows (confessed mock artifact; the spine's visible-section count wins).
    included_section_count: int = 0
    #: A draft already exists for this type — the CTA would collide. The surface offers
    #: open-existing / discard-and-recreate instead of a create that 409s.
    has_draft: bool = False
    #: Whether the AI starting point has a model seam to reach.
    #:
    #: A DEPLOYMENT posture, not a permission and not a health check: it is true when the
    #: models endpoint and the model alias are both configured. The surface offers the AI
    #: path only when it is true, which is the A4-5 rule applied to a capability — an author
    #: shown a path that is guaranteed to fall back to the rules draft has been told
    #: something false about what this platform can do. A configured seam that is DOWN still
    #: reads true here and falls back honestly at generate time; distinguishing them would
    #: mean probing another service on every step change.
    ai_generation_available: bool = False

    @classmethod
    def from_plan(
        cls,
        plan: Any,
        *,
        chosen: WizardChosenBaseResponse,
        has_draft: bool,
        ai_generation_available: bool = False,
    ) -> WizardPlanResponse:
        """Map a ``wizard_rules.WizardPlan`` plus the chosen base onto the wire.

        Reads the plan's OBJECT fields rather than ``plan.to_dict()``: ``to_dict``
        flattens the recommendation into the top level, which is exactly the conflation
        {@link WizardChosenBaseResponse} exists to prevent.
        """
        return cls(
            entity_type_id=plan.entity_type_id,
            recommendation=WizardRecommendationResponse(
                archetype=plan.recommendation.archetype,
                base_template=plan.recommendation.base_template,
                deciding_signals=list(plan.recommendation.deciding_signals),
                rejected=[
                    {"archetype": archetype, "reason": reason}
                    for archetype, reason in plan.recommendation.rejected
                ],
            ),
            chosen=chosen,
            detected_signals=list(plan.detected_signals),
            sections=[
                WizardPlanSectionResponse(
                    section_id=section.section_id,
                    component=section.component,
                    signal=section.signal,
                    hidden=section.hidden,
                    hidden_reason=section.hidden_reason,
                    excluded_by_answer=section.excluded_by_answer,
                    excluded_reason=section.excluded_reason,
                    included_by_default=section.included_by_default,
                    is_content=section.is_content,
                    dropped_binding=section.dropped_binding,
                    rebound_binding=section.rebound_binding,
                )
                for section in plan.sections
            ],
            relationship_profiles=dict(plan.relationship_profiles),
            graph_default=dict(plan.graph_default),
            header_default=dict(plan.header_default),
            unresolved_placeholders=sorted(plan.unresolved_placeholders),
            stale_priorities=list(plan.stale_priorities),
            header_unbindable=plan.header_unbindable,
            cannot_bind=[
                WizardCannotBindResponse(
                    section_id=str(row.get("section_id") or ""),
                    component=str(row.get("component") or ""),
                    reason=row.get("reason"),
                    outcome=str(row.get("outcome") or ""),
                    dropped_binding=row.get("dropped_binding"),
                )
                for row in plan.cannot_bind()
            ],
            explanation=plan.explanation(),
            instantiable=plan.definition is not None,
            included_section_count=len(plan.included_sections),
            has_draft=has_draft,
            ai_generation_available=ai_generation_available,
        )


class WizardGenerateRequest(BaseRequest):
    """``POST /entity-views/wizard/generate`` body — the AI path.

    Same inputs as the deterministic create, and for the same reason: **the client sends
    ANSWERS, never a definition.** A route that accepted a composed document would let a
    client post something no model produced and no validator saw, and "AI-generated" would
    be a claim about the caller.

    ``exclude_sections`` is deliberately ABSENT. It is the include-toggle state of a plan
    the author reviewed, and there is no plan to toggle here — the model composes the
    document. An author who wants to remove a section removes it in the editor, where the
    draft has already landed.
    """

    entity_type_id: str = Field(..., min_length=1, description="The type to generate for")
    answers: WizardAnswersModel = Field(
        default_factory=WizardAnswersModel, description="The author's answers"
    )
    replace_existing_draft: bool = Field(
        default=False,
        description="Replace an existing draft in ONE server write (requires :delete)",
    )


class WizardGenerateResponse(BaseResponse):
    """The generated (or fallen-back) draft, plus what happened.

    ``draft`` is ALWAYS present. "The fallback is always valid" means there is no
    branch of the loop that returns nothing, so there is no "generation failed" state for a
    client to render — only a draft and an honest outcome beside it.
    """

    draft: ViewDraftDetailResponse
    generation: GenerationProvenanceResponse


class RebuildAcceptRequest(BaseRequest):
    """``POST /entity-views/{id}/rebuild/accept`` body.

    ``revision`` is the DRAFT's occ token, not the candidate's: the candidate has none (it is
    generated, read, and then accepted or discarded — never edited), and the row at risk is the
    draft this promotion overwrites.

    Required when a draft exists and refused when one does not, so a client cannot accept into a
    draft it has not read. That is the whole hazard here: a candidate generated before an editor
    save would otherwise silently discard the save.
    """

    revision: int | None = Field(
        default=None,
        ge=1,
        description="The draft's revision, as read. Required when a draft exists.",
    )


class RebuildResponse(BaseResponse):
    """A rebuild candidate, what it differs from, and what produced it.

    ``diff`` is ABSENT rather than empty when there is nothing to compare against — an empty
    diff means IDENTICAL, which is a real and useful answer ("the schema moved and your page
    does not need to"), and reporting it for a missing comparand would tell the author their
    draft already matches a document that does not exist. ``identical`` is the boolean form, so
    a surface does not have to know that an empty entry list and an absent diff differ.
    """

    entity_type_id: str
    #: The candidate document, verbatim (camelCase, exactly as validated).
    definition: dict[str, Any] = Field(default_factory=dict)
    #: What produced it — ``ai`` or ``wizard``. The other provenances are refused, not rebuilt.
    source: str | None = None
    #: ``draft`` or ``active`` — which document the diff is against.
    compared_against: str = "draft"
    created_at: str | None = None
    created_by: str | None = None
    #: ``{entries, counts}`` from ``view_diff.diff_definitions``, or absent.
    diff: dict[str, Any] | None = None
    identical: bool = False
    #: Present only on an AI rebuild. A deterministic re-plan has no model run to report, and an
    #: empty provenance block beside it would read as a run that recorded nothing.
    generation: GenerationProvenanceResponse | None = None
