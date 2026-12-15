"""The ONE composer-and-generator behind every entity-view creation path.

Pure-ish orchestration: it reads (Templates, the type catalog, the resolver) and it
validates, but it writes nothing. Every route that produces a view definition without being
handed one goes through here.

## Why this is a module and not two route files' worth of helpers

The wizard first shipped two composers and the divergence between them produced a definition the
publish gate refuses on every event and media run (see ``compose_definition``'s docstring).
AI generation added a third producer — the model — and rebuild adds a FOURTH caller in the
rebuild route, which re-runs whichever producer made the draft against today's facts.

Four callers and one answer to "what would this type's page contain" is the only arrangement
that keeps the wizard's determinism promise checkable. So the planning path (`plan_for_answers`),
the generation bundle, the publish-gate verdict, the deterministic fallback and the write-gate
recovery all live here, and the route files hold routes.

"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

from aws_lambda_powertools import Logger
from domain.errors import (
    ArchetypeUnavailableError,
    UnknownPlanSectionError,
    ViewSemanticValidationError,
    WizardPlanNotInstantiableError,
)
from domain.view_definitions import (
    scope_for_partition,
    validate_definition,
    view_definition_schema,
)
from domain.view_generation import (
    MAX_EXEMPLARS,
    OUTCOME_FELL_BACK_INVALID,
    GenerationBundle,
    generation_provenance_record,
    request_conformance_findings,
    run_generation,
)
from domain.view_semantics import COMPONENT_CONTRACTS, SemanticFinding, publish_gate_findings
from domain.wizard_rules import (
    ARCHETYPE_TEMPLATES,
    WizardAnswers,
    WizardPlan,
    apply_answers,
    base_for_answers,
    compose_definition,
    detect_signals,
    plan_view,
    recommend_archetype,
)
from infra.model_gateway import ModelGateway
from infra.repositories import EntityRepository
from infra.templates_gateway import TemplatesGateway
from routes.definition_gate import validate_and_gate
from routes.semantic_gate import build_resolution_inputs

from models import WizardChosenBaseResponse
from shared_utilities.exceptions import ValidationError

logger = Logger(child=True)

_templates = TemplatesGateway()
_models = ModelGateway()
_entities = EntityRepository()

#: The catalog plane every archetype lives on. Named once so the two gateway calls
#: below cannot disagree about it.
_ARCHETYPE_PLANE = "resource"

#: The code the write gate raises for a structurally invalid document (ENTITYVIEW-001).
#: Restated on the generation loop's own findings so the repair turn tells the model the same
#: thing the 400 would have told the author, and an operator reading a residual finding sees
#: the same code either path produced.
CODE_STRUCTURAL = "ENTITYVIEW-001"

#: Container-scoped memo of archetype bodies, keyed by ``(entry_id, version)``.
#:
#: A published release is IMMUTABLE, so the key is the whole cache-invalidation story: a
#: re-release changes the version, and the version comes from a live read every time. The
#: memo saves the second HTTP call, not the first — the wizard re-plans on every answer
#: change, and paying for the body again on each one made the surface's own responsiveness
#: a function of the Templates service's latency.
_BODY_MEMO: dict[tuple[str, str], dict[str, Any]] = {}


def plan_for_answers(
    entity_type_id: str,
    answers: WizardAnswers,
    *,
    partition_tenant_id: str,
    tenant_id: str,
    ai_falls_back: bool = False,
) -> tuple[WizardPlan, WizardChosenBaseResponse]:
    """Plan once, the same way, for both the review step and the create.

    ONE function, deliberately: two planning paths would be two answers to "what will
    the draft contain", and the review step's promise is that they are the same answer.

    ``ai_falls_back`` is the AI generation seam and it is passed STRAIGHT through to
    ``base_for_answers`` — the generation route's fallback needs exactly the archetype the
    rules would have chosen, planned by exactly this function, so that a fallback draft and
    a ``POST wizard/draft`` for the same answers are the same document. Default ``False``
    keeps the deterministic routes refusing an AI starting point, which is still correct:
    they have no model behind them.
    """
    scope = scope_for_partition(partition_tenant_id)

    # ── Two resolves, and the second one is not optional ───────────────────────────
    #
    # `build_resolution_inputs` reads the DEFINITION to decide which relationship types
    # need their edge metadata resolved — it resolves edge fields for the types a document
    # actually binds and no others. The wizard has no document until it has chosen a base,
    # and it cannot choose a base without signals. So:
    #
    #   1. resolve from `{}` → signals → recommendation → chosen base → fetch the body;
    #   2. resolve again FROM THAT BODY → signals that carry edge fields → plan.
    #
    # The first pass is enough to pick the archetype (`detect_signals` reads endpoints,
    # hierarchy and deprecation, never edge columns, so the ladder's answer is identical
    # either way). It is NOT enough to PLAN: `_prune_references` exists to strip an
    # `edgeFields` entry the relationship does not carry — the shipped event archetype binds
    # `role` while the shipped `hasParticipant` carries `participantRole` — and with
    # `edge_fields=None` it skips, so the reference reached the create gate intact and
    # ENTITYVIEW-028 refused the draft the review step had just promised.
    discovery = build_resolution_inputs({}, partition_tenant_id, entity_type_id, scope=scope)
    recommendation = recommend_archetype(signals_from(entity_type_id, discovery))
    try:
        archetype, override = base_for_answers(answers, recommendation, ai_falls_back=ai_falls_back)
    except ValueError as exc:
        # The AI starting point is a legal ANSWER with no deterministic plan of its own.
        # `POST wizard/generate` is the route that has a model behind it and it
        # calls in here with `ai_falls_back=True` for its fallback; the deterministic routes
        # refuse, because handing back a rules draft to a client that asked for AI would
        # label one path as the other.
        raise ValidationError(str(exc), field="startingPoint") from exc
    entry_id = ARCHETYPE_TEMPLATES[archetype]
    body, version = archetype_body(entry_id, tenant_id=tenant_id)

    inputs = build_resolution_inputs(body, partition_tenant_id, entity_type_id, scope=scope)
    signals = signals_from(entity_type_id, inputs)
    # Recomputed from the SAME signals the plan uses, so the card and the sections cannot
    # be describing two different resolutions of the registry.
    # `plan.recommendation` is recomputed by `plan_view` from the SECOND pass's signals and
    # equals `recommendation` above by construction: `_with_edge_fields` only fills
    # `edge_fields`, which the archetype ladder never reads (it asks about endpoints,
    # hierarchy and deprecation). Pinned by a test rather than asserted here — an assert in a
    # request path is a crash where a refusal belongs.
    plan = apply_answers(plan_view(body, signals), answers)
    chosen = WizardChosenBaseResponse(
        archetype=archetype,
        base_template=entry_id,
        entry_id=entry_id,
        version=version,
        override=override,
    )
    return plan, chosen


def signals_from(entity_type_id: str, inputs: Any) -> Any:
    """Registry facts → rule input. One call site's worth of plumbing, named once.

    The keyword names match ``ResolutionInputs``' fields deliberately, so this
    is a pass-through rather than a translation — and having ONE of them means the two
    resolves above cannot drift into asking different questions.
    """
    return detect_signals(
        entity_type_id,
        field_sets=inputs.field_sets,
        relationship_types=inputs.relationship_types,
        relationship_catalog_authoritative=inputs.relationship_catalog_authoritative,
        asset_predicate_fields=inputs.asset_predicate_fields,
        geo_types=getattr(inputs, "geo_types", None),
    )


def archetype_body(entry_id: str, *, tenant_id: str) -> tuple[object, str]:
    """The archetype's CURRENT published body, and the version it came from.

    Two calls because the catalog has no "latest body" route and this service must not
    pin a version (see ``TemplatesGateway.latest_release_version``). Both are
    non-raising by contract, so the refusal is built here — and it is a refusal rather
    than a degraded plan: there is no half a recommendation, and offering the author a
    draft composed from nothing would be worse than telling them to retry.
    """
    version = _templates.latest_release_version(
        plane=_ARCHETYPE_PLANE, entry_id=entry_id, tenant_id=tenant_id
    )
    if not version:
        logger.warning(
            "archetype has no readable current release",
            extra={"entry_id": entry_id},
        )
        raise ArchetypeUnavailableError(entry_id=entry_id)

    memoized = _BODY_MEMO.get((entry_id, version))
    if memoized is not None:
        return dict(memoized), version

    body = _templates.release_body(
        plane=_ARCHETYPE_PLANE, entry_id=entry_id, version=version, tenant_id=tenant_id
    )
    if not isinstance(body, dict) or not body:
        logger.warning(
            "archetype release body was unreadable",
            extra={"entry_id": entry_id, "version": version},
        )
        raise ArchetypeUnavailableError(entry_id=entry_id, version=version)
    _BODY_MEMO[(entry_id, version)] = body
    return dict(body), version


def definition_without(plan: WizardPlan, exclude_section_ids: list[str]) -> dict:
    """The plan's definition minus the sections the author turned off.

    Rule-hidden sections STAY (they ship inert and turn themselves on when the type grows
    what they bind); answer-excluded and author-excluded ones go. An id that is not in the
    plan is refused rather than ignored: it means the client planned against a different
    body than the one it is instantiating, so the draft it would produce is not the draft
    the author approved.

    The assembly itself is ``wizard_rules.compose_definition`` — the ONE composer — rather
    than a second section filter here. This function used to do its own filtering and
    dropped the graph launcher without disabling the graph block, producing a definition
    rule 015 refuses on every event and media run. A route is not allowed to be a second
    author of the document.
    """
    if plan.definition is None:  # pragma: no cover — the caller refuses first
        raise WizardPlanNotInstantiableError(placeholders=sorted(plan.unresolved_placeholders))
    known = {section.section_id for section in plan.sections}
    unknown = sorted({section_id for section_id in exclude_section_ids if section_id not in known})
    if unknown:
        raise UnknownPlanSectionError(section_ids=unknown)

    return compose_definition(plan.definition, plan.sections, excluded=exclude_section_ids)


def generate_definition(
    entity_type_id: str,
    answers: WizardAnswers,
    *,
    partition_tenant_id: str,
    tenant_id: str,
    now: str,
) -> tuple[Any, dict[str, Any]]:
    """Run one generation for a type and return ``(result, provenance_record)``.

    The ONE entry point for "ask the model for a page". Both callers use it — the wizard's
    ``POST wizard/generate`` and the ``POST {id}/rebuild`` — and they get the same
    bundle, the same three-stage validation, the same single repair and the same deterministic
    fallback, because a rebuild whose generation differed from the original's would make
    "rebuilt from the current schema" a comparison between two different generators.

    Writes NOTHING and gates NOTHING. The caller owns the pre-flight refusals (they differ:
    a create refuses over an existing draft, a rebuild expects one), the write, and the
    write-gate recovery via {@link gated_or_fallen_back} — which the caller runs because only
    it knows what to do with the row.

    ``now`` is passed in rather than read here so the record's ``generatedAt`` and the row's
    ``created_at`` are the same instant. Two clock reads across one write is how a surface ends
    up showing a draft created before the run that produced it.
    """
    # The bundle the run was PINNED to comes back ON the result (`GenerationResult.bundle`),
    # not from a second call here. The loop builds extra bundles for its staleness checks, so
    # "the last bundle built" is not "the bundle the model was shown" — and the provenance
    # record's archetype / signals / exemplar count are claims about the latter.
    last_bundle: list[GenerationBundle] = []

    def build_bundle() -> GenerationBundle:
        # Called once per attempt round plus once per staleness probe, so a restart re-reads
        # the facts rather than re-using the ones that went stale (the restart rule).
        bundle = generation_bundle(
            entity_type_id,
            answers,
            partition_tenant_id=partition_tenant_id,
            tenant_id=tenant_id,
        )
        last_bundle.append(bundle)
        return bundle

    def validate(candidate: dict[str, Any]) -> list[Any]:
        return generation_findings(
            candidate, entity_type_id, partition_tenant_id=partition_tenant_id
        )

    def fallback() -> dict[str, Any]:
        return fallback_definition(
            entity_type_id,
            answers,
            partition_tenant_id=partition_tenant_id,
            tenant_id=tenant_id,
        )

    result = run_generation(
        build_bundle=build_bundle,
        invoke=lambda messages: _models.invoke(messages, tenant_id=tenant_id),
        validate=validate,
        fallback=fallback,
    )
    record = generation_provenance_record(
        result,
        # `result.bundle` is never None on a run that returned — every branch of the loop sets
        # it. The `or` is the defensive floor rather than a real branch: the loop is domain code
        # and a caller must not 500 on a domain field it does not own.
        bundle=result.bundle or last_bundle[-1],
        now=now,
    )
    return result, record


def provenance_for(result: Any, *, now: str) -> dict[str, Any]:
    """The provenance record for a finished run, re-derivable after the gate recovery.

    Exists because {@link gated_or_fallen_back} can CHANGE the result — a document the loop
    accepted and the write gate refused is replaced by the fallback and the outcome downgraded.
    A record built before that ran would say ``generated`` beside a document the rules composed,
    which is the one thing the record exists to get right. So the caller builds it AFTER.
    """
    bundle = result.bundle
    if bundle is None:  # pragma: no cover — every loop branch sets it
        raise ValueError("a finished generation always carries the bundle it was pinned to")
    return generation_provenance_record(result, bundle=bundle, now=now)


def deterministic_fallback_for(
    entity_type_id: str,
    answers: WizardAnswers,
    *,
    partition_tenant_id: str,
    tenant_id: str,
) -> Callable[[], dict[str, Any]]:
    """The fallback closure, for a caller that needs it AFTER the run (the gate recovery).

    Named rather than re-spelled at two call sites: ``gated_or_fallen_back`` needs the same
    fallback the loop was given, and two closures over the same four arguments is two places
    for the argument order to be got wrong.
    """

    def fallback() -> dict[str, Any]:
        return fallback_definition(
            entity_type_id,
            answers,
            partition_tenant_id=partition_tenant_id,
            tenant_id=tenant_id,
        )

    return fallback


def gated_or_fallen_back(
    result: Any,
    tenant_id: str,
    fallback: Callable[[], dict[str, Any]],
) -> tuple[Any, str, str]:
    """Run the write gate on the run's document; on a refusal, store the fallback instead.

    The narrow race the loop cannot close. Its last staleness probe happens before the repair
    turn returns, so a republish landing in the window between that probe and this call leaves
    a document that the loop validated and the gate refuses. Every other outcome of that
    refusal has been considered:

    * **Return the 422.** Rejected: the author asked for a page, a valid fallback was one
      function call away, and the reason they cannot have one is a race they did not cause.
    * **Re-run the loop.** Rejected: that is a second invocation the AC does not allocate, and
      the facts could move again — the recovery has to terminate.
    * **Store it anyway.** Not available, and would not be wanted: the gate is the publish
      authority and a document it refuses is a page that will not render.

    So the model's document is dropped, the deterministic fallback is gated INSTEAD, and the
    outcome is downgraded to ``fell-back-invalid`` with the gate's own findings as the residual
    — because that is exactly what happened, and a record still saying ``generated`` beside a
    document the rules composed would be the provenance lying about which branch ran.

    A fallback the gate ALSO refuses is not caught: that would be a defect in the shipped
    archetype rather than a race, and the archetype test matrix exists to keep it impossible.
    Swallowing it would hide the one failure worth paging someone about.
    """
    try:
        entity_type_id, scope = validate_and_gate(result.definition, tenant_id)
    except ViewSemanticValidationError as exc:
        if not result.used_model:
            # The fallback itself was refused. Not a race — see above.
            raise
        logger.warning(
            "Generated draft was refused by the write gate after passing the loop; "
            "storing the deterministic fallback",
            extra={"outcome": result.outcome},
        )
        recovered = replace(
            result,
            definition=fallback(),
            outcome=OUTCOME_FELL_BACK_INVALID,
            residual_findings=tuple(gate_findings(exc)),
        )
        entity_type_id, scope = validate_and_gate(recovered.definition, tenant_id)
        return recovered, entity_type_id, scope
    return result, entity_type_id, scope


def gate_findings(error: ViewSemanticValidationError) -> list[Any]:
    """The gate's refusal as findings the provenance record can carry.

    Read off the raised error's ``details.errors`` rather than re-validating: re-running the
    validator would be a third resolution pass and could disagree with the one that refused.
    """
    details = getattr(error, "details", None)
    rows = details.get("errors") if isinstance(details, dict) else None
    return [
        SemanticFinding(
            code=str(row.get("code") or CODE_STRUCTURAL),
            field=str(row.get("field") or "definition"),
            rule=str(row.get("rule") or "write-gate"),
            message=str(row.get("message") or ""),
        )
        for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, dict)
    ]


def generation_bundle(
    entity_type_id: str,
    answers: WizardAnswers,
    *,
    partition_tenant_id: str,
    tenant_id: str,
) -> GenerationBundle:
    """Assemble the pinned input bundle from facts this service can resolve.

    The archetype the rules would have chosen supplies BOTH the recommendation the prompt
    reports and the first exemplar — so "clone and adapt" has the same starting point the
    deterministic path would have used, which is what makes the fallback comparable to the
    generated document rather than a different idea.
    """
    scope = scope_for_partition(partition_tenant_id)
    discovery = build_resolution_inputs({}, partition_tenant_id, entity_type_id, scope=scope)
    recommendation = recommend_archetype(signals_from(entity_type_id, discovery))
    archetype, _override = base_for_answers(answers, recommendation, ai_falls_back=True)

    exemplars: list[dict[str, Any]] = []
    # The recommended archetype first, then its neighbours in declaration order. Whole
    # documents: an exemplar with its sections elided teaches that eliding sections is fine.
    for candidate in [archetype] + [a for a in ARCHETYPE_TEMPLATES if a != archetype]:
        if len(exemplars) >= MAX_EXEMPLARS:
            break
        try:
            body, _version = archetype_body(ARCHETYPE_TEMPLATES[candidate], tenant_id=tenant_id)
        except ArchetypeUnavailableError:
            # An unreadable exemplar is not a reason to refuse the run — the prompt says so
            # when the list is short, and the fallback needs only the RECOMMENDED body,
            # which `fallback_definition` fetches on its own path.
            logger.warning(
                "Archetype body unavailable as an exemplar; generating with fewer",
                extra={"archetype": candidate},
            )
            continue
        if isinstance(body, dict):
            exemplars.append(body)

    field_set = (discovery.field_sets or {}).get(entity_type_id)
    return GenerationBundle(
        entity_type_id=entity_type_id,
        definition_schema=view_definition_schema(),
        field_types=dict(field_set.types) if field_set is not None else {},
        relationship_contracts=relationship_facts(discovery),
        presentation=presentation_for(entity_type_id, partition_tenant_id),
        component_catalog={
            name: {
                "fieldBindings": list(contract.field_bindings),
                "namespaceBindings": list(contract.namespace_bindings),
                "consumesRelationshipProfile": contract.consumes_relationship_profile,
                "consumesSavedFilters": contract.consumes_saved_filters,
                "isContent": contract.is_content,
                "isAsset": contract.is_asset,
                "offersRows": contract.offers_rows,
            }
            for name, contract in COMPONENT_CONTRACTS.items()
        },
        answers=answers.to_dict(),
        exemplars=tuple(exemplars),
        recommended_archetype=recommendation.archetype,
        # The signals that DECIDED the archetype, not every signal the type has — the same
        # tuple the review step's recommendation card reports, so the prompt and
        # the surface cannot describe two different reasons for one choice.
        detected_signals=tuple(sorted(recommendation.deciding_signals)),
        queryable_predicates=tuple(sorted(discovery.asset_predicate_fields or ())),
    )


def relationship_facts(inputs: Any) -> dict[str, dict[str, Any]]:
    """The relationship catalog as the prompt sees it — endpoints, hierarchy, liveness.

    ``edgeFields`` is present ONLY when the edge shape was actually resolved, and absent
    means UNKNOWN rather than empty — the same distinction ``RelationshipContract`` documents
    and rule 9 of the prompt restates. It is absent for every relationship here in practice:
    ``build_resolution_inputs`` resolves edge metadata for the types a DEFINITION binds, and
    the bundle is assembled before any document exists. Enumerating an empty set instead
    would tell the model these relationships carry no edge metadata, which is a claim about
    the registry this service has not made and cannot make from a ``{}`` probe.

    ``deprecated`` IS carried, because it is on the projection row with no second resolve
    needed, and a model that binds a withdrawn relationship burns the one repair turn on a
    finding it could have avoided being told about.
    """
    facts: dict[str, dict[str, Any]] = {}
    for rel_id, contract in (inputs.relationship_types or {}).items():
        entry: dict[str, Any] = {
            "sourceTypes": sorted(contract.source_types),
            "targetTypes": sorted(contract.target_types),
            "hierarchy": contract.hierarchy,
            "deprecated": contract.deprecated,
        }
        if contract.edge_fields is not None:
            entry["edgeFields"] = sorted(contract.edge_fields)
        facts[rel_id] = entry
    return facts


def generation_findings(
    candidate: dict[str, Any],
    entity_type_id: str,
    *,
    partition_tenant_id: str,
) -> list[Any]:
    """Everything the write gate will judge, run BEFORE the write. Three stages, in order.

    The order is ``validate_and_gate``'s own order, and that is the point: whatever this
    function accepts, the write must also accept. A stage the loop skipped would surface as a
    4xx on a route whose whole contract is "there is always a draft" — the author would be
    handed an error instead of the fallback that was sitting right there.

    1. **Structural** (``validate_definition``, ENTITYVIEW-001). A model that omits
       ``schemaVersion`` writes a document the semantic rules mostly SKIP — they have nothing
       to resolve — so without this stage it would score zero findings, be returned as
       ``generated``, and then be refused by the gate with a 400.
    2. **Request conformance** (ENTITYVIEW-040/041). The two questions the gate cannot ask —
       see ``request_conformance_findings``.
    3. **Semantic, at PUBLISH strictness.** Deliberately the publish gate rather than the
       create gate: a generated draft that could not be published is a draft the author has
       to repair by hand, and the whole point of spending a repair attempt is to hand over
       something shippable. The stricter judgement also makes the fallback comparison honest —
       the deterministic archetypes pass the publish gate (the archetype test matrix), so
       holding the model to a lower bar would make a fallback look worse than a generated
       document that is in fact weaker.

    Each stage SHORT-CIRCUITS. A document that is not well-formed cannot be resolved against
    a catalog, and a document about the wrong entity type would be resolved against the wrong
    field set — in both cases the later findings are consequences, and burying the one finding
    that matters under a page of them is how a repair turn gets wasted.
    """
    structural = validate_definition(candidate)
    if structural:
        return [
            SemanticFinding(
                code=CODE_STRUCTURAL,
                field=error.field,
                rule=error.rule,
                message=error.message,
            )
            for error in structural
        ]

    scope = scope_for_partition(partition_tenant_id)
    conformance = request_conformance_findings(
        candidate, entity_type_id=entity_type_id, scope=scope
    )
    if conformance:
        return conformance

    inputs = build_resolution_inputs(candidate, partition_tenant_id, entity_type_id, scope=scope)
    return publish_gate_findings(candidate, inputs)


def fallback_definition(
    entity_type_id: str,
    answers: WizardAnswers,
    *,
    partition_tenant_id: str,
    tenant_id: str,
) -> dict[str, Any]:
    """The deterministic archetype draft — "the fallback is always valid".

    Planned through ``plan_for_answers``, the same one function the deterministic routes use, so the
    fallback and a ``POST wizard/draft`` for the same answers are the same document. A second
    planning path here would be a second answer to "what does the fallback contain".
    """
    plan, _chosen = plan_for_answers(
        entity_type_id,
        answers,
        partition_tenant_id=partition_tenant_id,
        tenant_id=tenant_id,
        ai_falls_back=True,
    )
    if plan.definition is None:
        # The archetype could not be instantiated for this type. Not a generation failure —
        # it is the same 422 the deterministic path would have raised, and saying so names
        # the placeholders instead of blaming the model.
        raise WizardPlanNotInstantiableError(placeholders=sorted(plan.unresolved_placeholders))
    return definition_without(plan, [])


def presentation_for(entity_type_id: str, partition_tenant_id: str) -> dict[str, Any]:
    """The type's Presentation Block as the catalog holds it, or ``{}``.

    Never raises and never claims: an unreadable projection means the prompt carries no
    presentation hints, which costs the model some context and costs the author nothing —
    the title binding is validated by the gate either way (ENTITYVIEW-026).
    """
    try:
        row = _entities.get_entity_type_by_slug(partition_tenant_id, entity_type_id)
    except Exception:  # noqa: BLE001 — a context hint must never fail the generation
        logger.warning(
            "Entity-type projection read failed; generating without presentation hints",
            extra={"entity_type_id": entity_type_id},
        )
        return {}
    presentation = (row or {}).get("presentation")
    return presentation if isinstance(presentation, dict) else {}
