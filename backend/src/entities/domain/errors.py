"""ENTITYVIEW-NNN error code catalog — the entities domain's first (pure Python).

Each error subclasses a ``shared_utilities.exceptions`` base class so the API's
``register_exception_handlers`` maps it to the standard ``{error, meta}``
envelope, and stamps its stable machine-readable ``error_code`` (pattern:
the schema/templates domain catalogs).

**Code allocation.** ``001``..``007`` is the original catalog;
``008``/``009`` and the ``010``..``028`` semantic block extend it. Net-new
*operations* and net-new *rules* get new codes rather than reusing one — a reused
code means a client cannot tell two refusals apart:

===============  ============================================================
``001``          structural schema validation failed (carries field-level
                 ``{field, rule, message}`` errors in ``details``)
``002``          unknown entity type (no active type-catalog projection row)
``003``          draft save revision conflict — the occ token is stale; the
                 remedy is refresh-and-reapply, never a silent merge
``004``          a draft already exists for this entity type (names the
                 draft's author + last update — distinct from ``003``: this
                 is create-over-existing, that is stale-save)
``005``          platform-scope write forbidden (the ``TENANT#SYSTEM``
                 partition is service-write-only; the installer path lands
                 with hydration)
``006``          view / draft not found
``007``          invalid scope value (not ``platform`` | ``tenant``)
``008``          publish lost the version race twice: the
                 ``VERSION#{n}`` conditional put collided, the one fresh
                 max+1 recompute collided again — concurrent publishers;
                 retry the publish
``009``          the caller does not hold the required ``entity-views``
                 action. DISTINCT from ``005``: that one refuses
                 a partition to an otherwise-authorized caller, this one
                 refuses the ACTION. Names the missing capability and states
                 that nothing was written, because the case it exists for is
                 mid-session revocation — an author who just lost ``publish``
                 needs to know their saved draft survived
``010``          SEMANTIC validation failed — the envelope. Carries
                 every finding in ``details.errors``, each with its OWN
                 ``011``..``028`` code, the dotted section/binding path, the
                 rule name and a severity. One envelope because HTTP carries one
                 status; per-finding codes because the AC requires a distinct
                 code per rule and the editor marks every failing control at once
``011``          binding shape wrong for the component's binding mode
``012``          inert configuration — a section carries a block its component
                 ignores (an inert ``relationshipProfile`` on a ``timeline``
                 renders nothing; two shipped seeds did exactly this)
``013``          grouping — a placement names a group that does not exist, or the
                 view mixes grouped and groupless content sections
``014``          ``graph.defaultDepth`` is not in ``graph.allowedDepths``
``015``          the graph is enabled with no reachable launch point
``016``          orphaned action slot (``sectionId`` does not resolve)
``017``          a ``selection`` action slot on a section that offers no selection
``018``          ``previewSize`` exceeds ``pageSize``
``019``          relationship type unknown or deprecated (profile or allow-list)
``020``          relationship type does not touch this entity type — the section
                 could never have rows
``021``          a bound field does not exist on the entity type
``022``          a bound field's TYPE is illegal for the component (a map wants a
                 ``geoPoint``, a timeline wants a date)
``023``          a saved-filter predicate names a non-queryable field
``024``          publish: visible-section budget exceeded
``025``          publish: no visible CONTENT section — a page of only chrome
``026``          publish: the title binding names a field the type lacks
``027``          workflow reference unresolved. **Advisory until the projection worker**
                 builds the workflow-existence projection: with nothing to
                 resolve against a reference cannot be refuted, and refusing on
                 an unperformable lookup would block every definition carrying
                 an action slot
``028``          an ``edgeFields`` entry is not edge metadata the relationship
                 carries — the relationship table renders one column per entry, so
                 the column would always be empty under a confident header
``029``          allocated by the SEMANTIC block, NOT here: it is
                 ``view_semantics``' ``unknown-binding-key`` warning, which the
                 editor's findings panel renders. Named in this table because
                 it was first claimed for the wizard conflict below and had
                 to be renumbered — ``011``..``029`` all live over there, and a
                 code with two meanings is one no client can branch on
``033``          the saved WIZARD answers row moved under a write.
                 ONE code for both create-collision and stale-save because the
                 remedy is identical — adopt ``details.currentRevision`` and
                 write again. See the class docstring for why that is not the
                 ``003``/``004`` situation
``034``          the archetype base could not be read from the Templates catalog
                 (503) — a DEPENDENCY report, not a judgement about the input
``035``          the plan declares values only a person can supply (422): the
                 substituted archetype body still carries placeholders, so
                 ``plan_view`` produced no instantiable definition
``036``          an excluded section id is not part of the plan (400) — the
                 client is planning against a different body than the one it is
                 instantiating
``037``          no saved wizard progress for this entity type (404). DISTINCT
                 from ``006``: that one means the VIEW or its draft is absent, and
                 a resume surface has to tell "you have nothing saved" from "this
                 type has no view"
``038``          the entity-type catalog could not be CONFIRMED (503) — the local
                 projection missed and the authoritative Schema service could not
                 be reached, so this service does not know whether the type
                 exists. DISTINCT from ``002`` on purpose: "unknown entity type"
                 is a verdict, and a seam that did not answer has not delivered
                 one. Conflating them tells an author their type does not exist
                 at exactly the moment an operator needs to tell a typo from an
                 outage
``039``          allocated by the SEMANTIC block, NOT here: it is
                 ``view_semantics``' ``row-on-row-section`` rule — a ``row``
                 action slot on a section whose component renders no rows. The
                 sibling of ``017``, which does the same for ``selection``; both
                 exist because the alternative is a slot that publishes cleanly
                 and is then drawn by nothing at all
``040``          the generated document names an entity type other than the one
                 the request asked for. A CONFORMANCE finding rather
                 than an HTTP outcome: it is fed back on the model's one repair
                 turn, and it exists because the write gate cannot ask whether a
                 document is the document that was REQUESTED
``041``          the generated document chose a ``scope``. Also a
                 conformance finding, and it is one so that a model-chosen
                 ``platform`` scope becomes a repair rather than the 403 an
                 author who did nothing wrong would otherwise read
``042``          this view has no recipe a rebuild could re-run (409)
``043``          no rebuild candidate exists for this entity type (404)
``044``          allocated by the SEMANTIC block, NOT here: it is
                 ``view_semantics``' ``section-id-unique`` rule. The design requires
                 section subtrees to stay ADDRESSABLE by stable ids, and
                 addressable means uniquely so — the JSON Schema cannot express
                 it and every rule that resolves a ``sectionId`` silently takes
                 the first match
``045``+         **unallocated** — later lifecycle stories extend from here.
===============  ============================================================

Codes ``011``..``029``, ``039``, ``040``, ``041`` and ``044`` are carried INSIDE
``010``'s findings list
rather than raised individually — they name rules, not HTTP outcomes.
``view_semantics`` owns their allocation; keep the two lists in step. The
semantic block is no longer a contiguous range: ``030``..``038`` are HTTP
outcomes allocated here, so a new RULE code takes the next free number overall
rather than extending ``029``.
"""

from __future__ import annotations

from typing import Any

from shared_utilities.exceptions import (
    ConflictError,
    ForbiddenError,
    MediaLakeError,
    NotFoundError,
    UnprocessableEntityError,
    ValidationError,
)


class ViewDefinitionValidationError(ValidationError):
    """ENTITYVIEW-001 — structural schema validation failed (400).

    Carries the full field-level error list in ``details`` (forwarded verbatim
    by the shared exception handler) so the editor can mark every failing
    section/binding, not just the first.
    """

    def __init__(
        self,
        message: str = "View definition failed structural validation",
        *,
        errors: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = "ENTITYVIEW-001"
        self.details = {"errors": errors or []}


class UnknownEntityTypeError(UnprocessableEntityError):
    """ENTITYVIEW-002 — the definition references an unknown entity type (422).

    "Unknown" means the local type-catalog projection has no active row (SYSTEM +
    tenant partitions) **and** the authoritative Schema catalog agreed. The
    cold-path fallback arrived later: a projection miss alone is not a
    verdict, because the requests that miss are the ones where the type was just
    created. An owner that could not be reached is
    :class:`TypeCatalogUnavailableError` (``038``), never this.
    """

    def __init__(self, message: str = "Unknown entity type") -> None:
        super().__init__(message)
        self.error_code = "ENTITYVIEW-002"


class DraftRevisionConflictError(ConflictError):
    """ENTITYVIEW-003 — draft save rejected: stale ``revision`` (409).

    Conflicting saves are never merged; the refresh path is to re-read the
    draft (current ``revision`` rides in ``details``) and reapply.
    """

    def __init__(
        self,
        message: str = "Draft was modified by someone else; refresh and reapply your changes",
        *,
        current_revision: int | None = None,
        updated_by: str | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = "ENTITYVIEW-003"
        details: dict[str, Any] = {}
        if current_revision is not None:
            details["currentRevision"] = current_revision
        if updated_by:
            details["updatedBy"] = updated_by
        self.details = details


class DraftAlreadyExistsError(ConflictError):
    """ENTITYVIEW-004 — a draft already exists for this entity type (409).

    Distinct from ``003`` (stale save): this is create-over-existing-draft.
    Names the existing draft's author + last update so the caller can offer
    open-existing / discard-and-recreate.
    """

    def __init__(
        self,
        message: str = "A draft already exists for this entity type",
        *,
        draft_author: str | None = None,
        draft_updated_at: str | None = None,
    ) -> None:
        if draft_author:
            message = f"{message} (last edited by {draft_author})"
        super().__init__(message)
        self.error_code = "ENTITYVIEW-004"
        details: dict[str, Any] = {}
        if draft_author:
            details["draftAuthor"] = draft_author
        if draft_updated_at:
            details["draftUpdatedAt"] = draft_updated_at
        self.details = details


class PlatformScopeWriteForbiddenError(ForbiddenError):
    """ENTITYVIEW-005 — platform-scope writes are service-write-only (403).

    ``scope=platform`` maps to the ``TENANT#SYSTEM`` partition:
    only the SigV4 service principal carrying the system installer actor may
    write it. This code rejects ALL platform-scope writes; the installer
    acceptance path lands with hydration.
    """

    def __init__(
        self,
        message: str = "Platform-scope view definitions are service-write-only",
    ) -> None:
        super().__init__(message)
        self.error_code = "ENTITYVIEW-005"


class ViewSemanticValidationError(UnprocessableEntityError):
    """ENTITYVIEW-010 — semantic validation failed (422).

    The **envelope**: `details.errors` carries every
    blocking finding, each with its own ``011``..``028`` code, the dotted
    section/binding path, the rule name and a severity.

    ## Why 422 and not 400

    ``001`` is 400: the document is malformed — it does not match its own schema.
    A semantically invalid definition is *well-formed* and refers to things that
    do not exist or cannot work together, which is precisely what 422 means. The
    distinction is load-bearing for the editor: a 400 means "your JSON is wrong",
    a 422 means "your bindings are wrong", and they anchor to different controls.

    ## Warnings ride along, and never cause this error

    ``details.warnings`` carries the non-blocking findings from the SAME run, so an
    author who is being refused for one reason also sees the typo'd binding key or
    the unresolvable workflow reference next to it. A run whose findings are ALL
    warnings does not raise.

    **That is the only surface warnings currently have.** A write that succeeds
    returns 201/200 with no findings attached, so a definition whose only problem
    is advisory is accepted silently — which means ``ENTITYVIEW-027``'s advisory
    status buys a author nothing yet. Carrying warnings on the success response
    needs a field on the draft/lifecycle response models and an editor surface to
    show them; that is separate work, and it is filed rather than half-built
    here. Stated plainly because the alternative is a docstring that promises an
    author something the API does not deliver.

    ``details.fieldSetResolved`` states whether the type's authoritative field set
    was available. ``false`` means every field-level rule was SKIPPED, so an empty
    error list is "not checked", not "checked and clean" — the difference the
    never-false-flag rule turns on.
    """

    def __init__(
        self,
        message: str = "View definition failed semantic validation",
        *,
        errors: list[dict[str, Any]] | None = None,
        warnings: list[dict[str, Any]] | None = None,
        field_set_resolved: bool = True,
    ) -> None:
        super().__init__(message)
        self.error_code = "ENTITYVIEW-010"
        self.details: dict[str, Any] = {
            "errors": errors or [],
            "warnings": warnings or [],
            "fieldSetResolved": field_set_resolved,
        }


class ViewPermissionDeniedError(ForbiddenError):
    """ENTITYVIEW-009 — the caller lacks the required ``entity-views`` action (403).

    Distinct from :class:`PlatformScopeWriteForbiddenError`
    (``005``), which refuses a *partition* to a caller who does hold the action —
    this refuses the *action itself*, so a client can tell "you may not do this"
    from "you may not do this HERE".

    ## Why it says the draft survived

    The AC this exists for is **mid-session revocation**: an author is editing,
    an admin removes their ``publish`` grant, and the next request fails. A bare
    403 leaves them unable to tell whether their work was lost — and the honest
    answer is that it was not, because permission is checked before anything is
    written and every write is a single conditional put or transaction. So the
    refusal states it, and ``details.draftPreserved`` carries it machine-readably
    for the editor's rejection banner.

    That claim is only true while the check stays *ahead* of the write. Any route
    that starts writing before calling ``rbac`` breaks it, which is why the
    ``require_*`` helpers are the first statement in every handler.
    """

    def __init__(
        self,
        *required: str,
        message: str | None = None,
    ) -> None:
        missing = ", ".join(required)
        super().__init__(
            message
            or (
                f"You no longer hold the permission this action needs ({missing}). "
                "Nothing was changed — your last saved draft is intact."
            )
        )
        self.error_code = "ENTITYVIEW-009"
        # ``requiredPermissions`` is a LIST even for the single-permission case:
        # the any-of reads need to report all four, and a client that special-cased
        # a string would break on the first any-of refusal it met.
        self.details: dict[str, Any] = {
            "requiredPermissions": list(required),
            "draftPreserved": True,
        }


class ViewNotFoundError(NotFoundError):
    """ENTITYVIEW-006 — view / draft not found (404)."""

    def __init__(self, message: str = "View not found") -> None:
        super().__init__(message)
        self.error_code = "ENTITYVIEW-006"


class PublishVersionConflictError(ConflictError):
    """ENTITYVIEW-008 — publish lost the version race twice (409).

    The ``VERSION#{n}`` conditional put failed, the repository recomputed a
    fresh ``max+1`` ONCE and that collided too — concurrent publishers are
    racing this entity type. Safe to retry: no row was written (the
    transaction is all-or-nothing).
    """

    def __init__(self, message: str = "Publish version conflict; retry the publish") -> None:
        super().__init__(message)
        self.error_code = "ENTITYVIEW-008"


class InvalidScopeError(ValidationError):
    """ENTITYVIEW-007 — scope is not ``platform`` | ``tenant`` (400).

    Raised by the domain scope→partition mapper as defense in depth; the wire
    enum in the definition schema catches it first on document writes.
    """

    def __init__(self, message: str = "Invalid scope") -> None:
        super().__init__(message, field="scope")
        self.error_code = "ENTITYVIEW-007"


# ---------------------------------------------------------------------------
# The guided-creation (wizard) path
# ---------------------------------------------------------------------------


class WizardProgressConflictError(ConflictError):
    """ENTITYVIEW-033 — the saved wizard answers moved under this write (409).

    ## Why ONE code covers both create-collision and stale-save

    The draft plane needs two codes for this shape (``003`` stale save vs ``004``
    create-over-existing) because the REMEDIES differ: a stale save is
    refresh-and-reapply, a create-over-existing is a choice between opening the
    existing draft and discarding it. The wizard-answers row has exactly one
    remedy for both — adopt ``details.currentRevision`` and write again — because
    the row is one author's own scratch space, not a document two people
    co-author, and "the answers I already had" is not a thing anyone opens
    separately. A second code whose remedy is identical would be a distinction a
    client could not act on.

    Named ``progress`` rather than ``revision`` for the same reason: the fact
    being reported is that saved progress moved, not that a token is stale.
    """

    def __init__(
        self,
        message: str = "Your saved wizard progress was changed elsewhere; reload it and retry",
        *,
        current_revision: int | None = None,
        updated_by: str | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = "ENTITYVIEW-033"
        details: dict[str, Any] = {}
        if current_revision is not None:
            details["currentRevision"] = current_revision
        if updated_by:
            details["updatedBy"] = updated_by
        self.details = details


class ArchetypeUnavailableError(MediaLakeError):
    """ENTITYVIEW-034 — the archetype base could not be read (503).

    The wizard's recommendation is a claim about a document that lives in the
    Templates catalog, and the plan cannot be composed without it. A 503 rather
    than a 500: the archetype is published platform content, so a body this
    service cannot read right now is an upstream availability fact, and the
    remedy is to retry rather than to change the request.

    DISTINCT from every other code here in that it reports a **dependency**, not
    a judgement about the caller's input. Names the entry id and the version it
    tried, because the two failures behind it — "the catalog has no release of
    this archetype" and "the seam did not answer" — are diagnosed differently and
    a caller-visible message that conflates them sends the reader to the wrong
    place.
    """

    def __init__(
        self,
        message: str = "The archetype this recommendation is based on could not be read",
        *,
        entry_id: str | None = None,
        version: str | None = None,
    ) -> None:
        super().__init__(message, error_code="ENTITYVIEW-034", status_code=503)
        details: dict[str, Any] = {}
        if entry_id:
            details["entryId"] = entry_id
        if version:
            details["version"] = version
        self.details = details


class WizardPlanNotInstantiableError(UnprocessableEntityError):
    """ENTITYVIEW-035 — the plan declares values only a person can supply (422).

    ``wizard_rules.plan_view`` returns ``definition=None`` when the substituted
    archetype body still carries placeholders, and refusing HERE rather than
    letting the create route reject the document is the difference between "the
    wizard cannot finish, and these are the values it needs" and a structural
    validation failure naming ``${...}`` inside a section body.

    422 because the request is well-formed and the *plan* is what cannot be
    turned into a document — the same reason ``010`` is 422.
    """

    def __init__(
        self,
        message: str = "This recommendation needs values the wizard cannot supply on its own",
        *,
        placeholders: list[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = "ENTITYVIEW-035"
        self.details = {"placeholders": sorted(placeholders or [])}


class UnknownPlanSectionError(ValidationError):
    """ENTITYVIEW-036 — an excluded section id is not in the plan (400).

    The author approved a specific list of sections; a create request naming a
    section that list does not contain means the client is planning against a
    different body than the one it is about to instantiate, and the draft it
    would produce is not the draft anyone approved. Silently ignoring the id
    would ship exactly that draft.

    Deliberately NOT symmetric with the ORDERING answer, which tolerates stale
    ids (see ``wizard_rules.apply_answers``): ordering is cosmetic and
    self-correcting, exclusion changes what the page contains.
    """

    def __init__(
        self,
        message: str = "Excluded sections are not part of this plan",
        *,
        section_ids: list[str] | None = None,
    ) -> None:
        if section_ids:
            message = f"{message}: {', '.join(sorted(section_ids))}"
        super().__init__(message, field="excludeSections")
        self.error_code = "ENTITYVIEW-036"
        self.details = {"sectionIds": sorted(section_ids or [])}


class WizardProgressNotFoundError(NotFoundError):
    """ENTITYVIEW-037 — no saved wizard progress for this entity type (404).

    DISTINCT from ``006``. That one says the VIEW or its draft is absent; this one says
    the author has nothing saved to resume. The resume surface branches on exactly this
    difference — "start fresh" versus "this type has no view to edit" — and a shared code
    would make the two indistinguishable to a client that only has the envelope.
    """

    def __init__(self, message: str = "No saved wizard progress for this entity type") -> None:
        super().__init__(message)
        self.error_code = "ENTITYVIEW-037"


class RebuildNotAvailableError(ConflictError):
    """ENTITYVIEW-042 — this view has no recipe a rebuild could re-run (409).

    A rebuild is "run my recipe again against today's facts", so it needs a
    recipe. FIVE provenances (``GENERATION_PROVENANCES``), and only two of them have one:

    * ``ai`` / ``wizard`` — rebuildable; this error is not raised.
    * ``template`` — the upstream is a RELEASE, not a rule set. Template re-adopt already
      owns comparing against it, and rebuilding from rules would silently sever the lineage the
      Source column reports. ``details.remedy`` says so.
    * ``clone``, ``blank`` or absent — a hand-authored document, or one cloned from another view.
      Composing one from the archetype rules would not be a rebuild OF it; it would be a different
      view wearing its id. ``clone`` gets no ``remedy``, deliberately: there is no door that helps
      — the clone's source is another tenant view whose own recipe is not this view's.

    ``reason: answers-unavailable`` is the fifth case and it is not the same refusal: the
    provenance says a recipe existed and the answers are gone — a draft written before 6.2, or
    one whose answers an editor save dropped. The remedy there is a fresh wizard run, which an
    author told "this view cannot be rebuilt" would have no way to guess.

    409 rather than 422: nothing about the request is malformed. The view is in a STATE that has
    no rebuild, and the state is what the author would have to change.
    """

    def __init__(
        self,
        message: str = "This view cannot be rebuilt",
        *,
        entity_type_id: str | None = None,
        generation_provenance: str | None = None,
        reason: str | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = "ENTITYVIEW-042"
        details: dict[str, Any] = {}
        if entity_type_id:
            details["entityTypeId"] = entity_type_id
        # `blank` spelled out rather than imported: `view_definitions` imports this
        # module, so reaching back for its constant would be a cycle.
        details["generationProvenance"] = generation_provenance or "blank"
        details["reason"] = reason or "no-recipe"
        if generation_provenance == "template":
            details["remedy"] = "re-adopt"
        elif reason == "answers-unavailable":
            details["remedy"] = "run-wizard"
        self.details = details


class RebuildNotFoundError(NotFoundError):
    """ENTITYVIEW-043 — no rebuild candidate exists for this entity type (404).

    DISTINCT from ``006`` (no view/draft) and from ``037`` (no saved wizard answers), for the
    same reason those two are distinct from each other: the three absences have three different
    remedies — create a view, start a wizard, run a rebuild — and a client that only has the
    envelope would offer the wrong one.
    """

    def __init__(self, message: str = "No rebuild candidate for this entity type") -> None:
        super().__init__(message)
        self.error_code = "ENTITYVIEW-043"


class TypeCatalogUnavailableError(MediaLakeError):
    """ENTITYVIEW-038 — this service could not confirm whether the type exists (503).

    The entity-type gate answers "is this a real entity type" from the local ``ENTITYTYPE#``
    projection. That projection is event-maintained, so a MISS has two possible
    meanings: the type does not exist, or it does and this service has not seen it yet
    (:mod:`infra.entity_type_authority` explains the window and why the cases that
    reach it are exactly the just-created ones). On a miss the owner is asked. When the
    owner cannot be reached, the honest answer is neither ``002`` nor a silent admit.

    **Why not just say ``002``.** "Unknown entity type 'episode'" is a verdict about the
    caller's input, and it sends the reader to check their spelling. If the truth is
    that the Schema service timed out, that reader will re-type a correct slug, get the
    same sentence, and conclude the platform lost their type. A 503 naming the seam
    sends them — and the operator reading the log — to the right place, and it is
    retryable, which ``002`` is not.

    **Why not admit the write.** The gate is the reason a view can never bind a type
    that does not exist. Failing open on an unreachable authority would mean a seam
    outage is also the window in which unvalidated documents land, and the drift plane
    would inherit them.
    """

    def __init__(
        self,
        message: str = (
            "Could not confirm this entity type: the type catalog did not answer. "
            "Nothing was changed — retry shortly."
        ),
        *,
        entity_type_id: str | None = None,
    ) -> None:
        super().__init__(message, error_code="ENTITYVIEW-038", status_code=503)
        self.details = {"entityTypeId": entity_type_id} if entity_type_id else {}
