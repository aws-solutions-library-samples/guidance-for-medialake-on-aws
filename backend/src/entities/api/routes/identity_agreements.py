"""Card and biometric evidence agreeing on two persons (person-faces, decision U9b).

``POST /entities/identity/evidence-agreements``  (pipeline service, ``entities.faces:resolve``)

A live hour's decision point sends, per hour, each speaker whose own name card names person
P1 while the speaker's voice cluster or on-screen face names P2. When P1 and P2 are name
variants of one person, the pair's ``name.variant`` proposal records the hour; once
``domain.auto_merge`` finds every condition met, the smaller identity is merged into the
larger one here, with no reviewer: its name and aliases become the survivor's aliases, the
Activity record names the evidence (``identity.auto_merged``) and the proposal closes with
outcome ``auto_merged``. Otherwise the agreement stays as evidence on the review item.

Nothing is merged for a pair that is not a name variant (that is an ``evidence.conflict``,
which the decision point raises itself), and a refused merge (a face index mismatch, a
survivor merged elsewhere) leaves the proposal open for a reviewer. The merge's intent
(survivor and loser) is written on the open proposal before the merge runs, so a retry after
a merge that committed and a close that did not finishes the close rather than answering
``person_gone``.
"""

from __future__ import annotations

import logging
from typing import Any

from domain import auto_merge as am
from domain.activity import ActivityContext
from domain.face_settings import FACES_PERSISTENT
from domain.identity import MERGED
from domain.voice_evidence import VOICEPRINTS_PERSISTENT
from handler import app, tracer
from infra import identity_keys as keys
from infra import identity_merge
from infra.identity_proposals_repository import IdentityProposalsRepository
from infra.identity_repository import IdentityRepository
from infra.proposal_outbox import OUTCOME_AUTO_MERGED
from infra.repositories import EntityRepository
from infra.search_gateway import link_totals_many
from routes.face_settings import effective_mode_for
from routes.voices import _effective as voice_mode_for

from models import (
    EvidenceAgreement,
    EvidenceAgreementResult,
    EvidenceAgreementsRequest,
    EvidenceAgreementsResponse,
)
from shared_utilities import get_current_context, json_response, parse_request_body
from shared_utilities.exceptions import ForbiddenError

logger = logging.getLogger(__name__)

_proposals = IdentityProposalsRepository()
_entities = EntityRepository()
_identity = IdentityRepository()

#: The actor of every automatic merge (Activity, ``decided_by`` on the proposal).
ACTOR = "system:identity-fusion"


@app.post("/entities/identity/evidence-agreements")
@tracer.capture_method
def record_evidence_agreements():
    """Record each agreement on its pair's proposal; merge the pairs that qualify."""
    ctx = get_current_context()
    req = parse_request_body(app, EvidenceAgreementsRequest)
    if getattr(ctx, "principal_type", "user") != "service":
        raise ForbiddenError("evidence agreements are reported by pipeline services only")
    if not (req.authorization.policy_ref and req.authorization.run_id):
        raise ForbiddenError("an evidence agreement requires a policyRef + runId authorization")
    if not (
        ctx.has_permission("entities.faces:resolve")
        or ctx.has_permission("entities.voices:resolve")
    ):
        raise ForbiddenError("entities.faces:resolve or entities.voices:resolve is required")
    return json_response(agree(ctx.tenant_id, req))


def _person(row: dict[str, Any] | None, entity_id: str, asset_count: int) -> am.Person:
    """``asset_count`` is the person's asset links (:func:`link_totals_many`): an entity row
    stores no count, and the survivor rule keeps the person with more assets."""
    row = row or {}
    return am.Person(
        entity_id=entity_id,
        name=str(row.get("name") or ""),
        aliases=tuple(str(a) for a in row.get("aliases") or [] if a)[:20],
        asset_count=int(asset_count or 0),
        created_at=str(row.get("created_at") or ""),
        verification_state=str(row.get("verification_state") or ""),
        active=bool(row)
        and str(row.get("status") or "active") == "active"
        and str(row.get("lifecycle_state") or "") != MERGED,
    )


def _excluded(tenant_id: str, a: str, b: str) -> bool:
    return any(
        str(row.get("other_entity_id") or "") == b
        for row in _identity.list_match_exclusions(tenant_id, [a])
    )


def agree(tenant_id: str, req: EvidenceAgreementsRequest) -> EvidenceAgreementsResponse:
    """Every agreement, grouped by pair; one read of the two switches for the request.

    Each report of a pair is recorded (its basis and, when it is name evidence, its hour)
    before the pair is evaluated once, so the order of a pair's reports never decides
    which basis reaches the proposal. Every report gets a result: its pair's outcome.
    """
    faces_persistent = effective_mode_for(tenant_id) == FACES_PERSISTENT
    voices_persistent = voice_mode_for(tenant_id) == VOICEPRINTS_PERSISTENT
    carded = set(req.carded_person_ids)
    by_pair: dict[str, list[EvidenceAgreement]] = {}
    for item in req.agreements:
        if item.card_person_id != item.biometric_person_id:
            pair = keys.name_pair_key(item.card_person_id, item.biometric_person_id)
            by_pair.setdefault(pair, []).append(item)
    outcomes: dict[str, EvidenceAgreementResult] = {}
    for pair, items in by_pair.items():
        first = items[0]
        outcomes[pair] = _one(
            tenant_id,
            req,
            items,
            pair,
            two_cards=first.card_person_id in carded and first.biometric_person_id in carded,
            faces_persistent=faces_persistent,
            voices_persistent=voices_persistent,
        )
    results: list[EvidenceAgreementResult] = []
    for item in req.agreements:
        if item.card_person_id == item.biometric_person_id:
            results.append(_result(item, "same_person"))
            continue
        pair_result = outcomes[keys.name_pair_key(item.card_person_id, item.biometric_person_id)]
        results.append(
            pair_result.model_copy(
                update={
                    "card_person_id": item.card_person_id,
                    "biometric_person_id": item.biometric_person_id,
                }
            )
        )
    return EvidenceAgreementsResponse(results=results)


def _result(item: EvidenceAgreement, outcome: str, **fields: Any) -> EvidenceAgreementResult:
    return EvidenceAgreementResult(
        card_person_id=item.card_person_id,
        biometric_person_id=item.biometric_person_id,
        outcome=outcome,
        **fields,
    )


def _finish_interrupted_merge(
    tenant_id: str, pair: str, rows: dict[str, dict[str, Any]]
) -> str | None:
    """Close a proposal whose automatic merge committed but whose close did not.

    The merge writes ``auto_merge_intent`` on the open proposal before it runs. When the
    intent's loser is now merged into its survivor, the merge is done and only the close
    is missing; it is written now and the survivor returned. Anything else is ``None``.
    """
    proposal = _proposals.get_name_proposal(tenant_id, pair)
    if proposal is None or proposal.get("status") != "open":
        return None
    intent = proposal.get("auto_merge_intent")
    if not isinstance(intent, dict):
        return None
    keep, loser = str(intent.get("survivor") or ""), str(intent.get("loser") or "")
    lost = rows.get(loser) or {}
    if not (keep and lost.get("lifecycle_state") == MERGED and lost.get("merged_into") == keep):
        return None
    _proposals.decide(tenant_id, proposal, status=OUTCOME_AUTO_MERGED, decided_by=ACTOR)
    logger.info(
        "Closed a name.variant proposal whose automatic merge had committed",
        extra={"tenant_id": tenant_id, "proposal_id": pair, "survivor": keep},
    )
    return keep


def _one(  # noqa: PLR0913
    tenant_id: str,
    req: EvidenceAgreementsRequest,
    items: list[EvidenceAgreement],
    pair: str,
    *,
    two_cards: bool,
    faces_persistent: bool,
    voices_persistent: bool,
) -> EvidenceAgreementResult:
    item = items[0]
    a, b = item.card_person_id, item.biometric_person_id
    rows = _entities.batch_get(tenant_id, [a, b])
    totals = link_totals_many(tenant_id, [a, b])
    card = _person(rows.get(a), a, totals.get(a, (0, 0))[1])
    bio = _person(rows.get(b), b, totals.get(b, (0, 0))[1])
    if not (card.active and bio.active):
        finished = _finish_interrupted_merge(tenant_id, pair, rows)
        if finished:
            return _result(item, "auto_merged", proposal_id=pair, survivor_id=finished)
        return _result(item, "person_gone", reasons=[am.PERSON_NOT_ACTIVE])
    proposal = _proposals.get_name_proposal(tenant_id, pair)
    if proposal is None:
        if not am.is_variant(card, bio, proposal_exists=False):
            # Two different names: not a variant question. The decision point raised the
            # disagreement as an evidence.conflict already.
            return _result(item, "not_variant", reasons=[am.NOT_VARIANT])
        _proposals.put_name_proposal(
            tenant_id,
            a=a,
            b=b,
            name_similarity=am.similarity(card, bio),
            structural_score=None,
            a_name=card.name,
            b_name=bio.name,
            a_aliases=list(card.aliases),
            b_aliases=list(bio.aliases),
            a_asset_count=card.asset_count,
            b_asset_count=bio.asset_count,
            source=f"evidence_agreement:{req.scope_asset_id}",
            # The review item opens with the agreement that raised it.
            first_agreement={
                "hour": req.scope_asset_id,
                "basis": item.basis,
                "subject": item.subject,
                "two_cards": two_cards,
                "name_evidence": item.basis in am.NAME_EVIDENCE_BASES,
            },
        )
    row: dict[str, Any] | None = None
    for report in items:
        row = _proposals.record_agreement(
            tenant_id,
            pair,
            hour=req.scope_asset_id,
            basis=report.basis,
            subject=report.subject,
            two_cards=two_cards,
            name_evidence=report.basis in am.NAME_EVIDENCE_BASES,
        )
        if row is None:
            break
    if row is None:
        # Closed (a reviewer kept them distinct, or merged them) or purged meanwhile.
        return _result(item, "closed", proposal_id=pair)
    hours = frozenset(str(h) for h in row.get("agreements") or [])
    agreement = am.Agreement(
        card=card,
        biometric=bio,
        proposal_exists=True,
        bases=frozenset(str(x) for x in row.get("agreement_bases") or [item.basis]),
        hours=hours,
        name_hours=frozenset(str(h) for h in row.get("agreement_name_hours") or []),
        excluded=_excluded(tenant_id, a, b),
        two_cards=two_cards or row.get("auto_blocked") == "two_cards",
        faces_persistent=faces_persistent,
        voices_persistent=voices_persistent,
    )
    # Condition 1 is met by the proposal's existence; the score still decides whether a
    # pair the scan never proposed may be merged without one.
    reasons = [r for r in am.refusals(agreement) if r != am.NOT_VARIANT]
    if reasons:
        return _result(item, "recorded", proposal_id=pair, reasons=reasons, hours=len(hours))
    keep = am.survivor(card, bio)
    loser = b if keep == a else a
    side = "b" if loser == str(row.get("b") or "") else "a"
    names = [
        str(row.get(f"{side}_name") or ""),
        *[str(x) for x in row.get(f"{side}_aliases") or []],
    ]
    # Recorded before the merge, so a retry after a merge whose close failed finishes the
    # close instead of finding the loser gone (_finish_interrupted_merge).
    if not _proposals.mark_auto_merge_intent(tenant_id, pair, survivor=keep, loser=loser):
        return _result(item, "closed", proposal_id=pair)
    try:
        identity_merge.merge_entities(
            identity_merge.MergeActor(
                tenant_id=tenant_id, principal_type="system", principal_id=ACTOR
            ),
            loser,
            keep,
            authorization=identity_merge.MergeAuthorization(
                policy_ref=req.authorization.policy_ref, run_id=req.authorization.run_id
            ),
            activity=ActivityContext.system("identity-fusion"),
            extra_aliases=[n for n in names if n],
            entities=_entities,
            identity=_identity,
            audit_kind="identity.auto_merged",
            audit_detail={
                "proposal_id": pair,
                "agreement_hours": sorted(hours),
                "bases": sorted(agreement.bases),
                "name_similarity": am.similarity(card, bio),
            },
        )
    except Exception as exc:
        status = int(getattr(exc, "status_code", 0) or 0)
        if not status or status >= 500:
            raise
        code = getattr(exc, "error_code", "") or type(exc).__name__
        logger.warning(
            "Automatic merge refused; the name.variant item stays open for a reviewer",
            extra={"tenant_id": tenant_id, "proposal_id": pair, "code": code},
        )
        _proposals.clear_auto_merge_intent(tenant_id, pair)
        return _result(item, "refused", proposal_id=pair, reasons=[str(code)], hours=len(hours))
    _proposals.decide(tenant_id, row, status=OUTCOME_AUTO_MERGED, decided_by=ACTOR)
    logger.info(
        "Merged a name variant on agreeing card and biometric evidence",
        extra={"tenant_id": tenant_id, "proposal_id": pair, "survivor": keep, "loser": loser},
    )
    return _result(item, "auto_merged", proposal_id=pair, survivor_id=keep, hours=len(hours))
