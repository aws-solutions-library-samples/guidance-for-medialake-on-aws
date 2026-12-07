"""Identity proposals worker: name-variant proposals from the resolution review queue.

(defect D-2). The identity resolution worker has sent every
name-similarity and high-score pair to ``EntitiesIdentityResolutionReview`` since it shipped,
and nothing consumed that queue: the proposals were never seen. This worker is the queue's
only consumer. Each message (``resolver._send_to_review_queue``'s body) becomes a
``NAMEPROPOSAL#{pairKey}`` row (``name.variant``), unless

* either person no longer exists or was merged away (dropped, INFO),
* the pair is not two persons (dropped, INFO: the resolution worker also sends
  interview, story and organization pairs),
* a live match exclusion already keeps the pair apart (dropped, INFO), or
* the pair was proposed before (the conditional put is a no-op).

The row's outbox hook publishes ``IdentityProposalOpened``, which opens the review item.
Nothing here merges: a merge is a reviewer's decision, applied by
``workers/identity_review_apply``.

SQS event source, batch 10, partial batch failures.
"""

from __future__ import annotations

import json
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from infra.identity_proposals_repository import IdentityProposalsRepository
from infra.identity_repository import IdentityRepository
from infra.repositories import EntityRepository

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_entities = EntityRepository()
_identity = IdentityRepository()
_proposals = IdentityProposalsRepository()

#: The only entity type a name-variant proposal is opened for.
PERSON_TYPE = "person"


def _live(tenant_id: str, entity_id: str) -> dict[str, Any] | None:
    item = _entities.get(tenant_id, entity_id, with_metadata=False)
    if item is None or str(item.get("status") or "") in {"deleted", "purging"}:
        return None
    if str(item.get("lifecycle_state") or "") == "merged":
        return None
    return item


def _excluded(tenant_id: str, a: str, b: str) -> bool:
    for row in _identity.list_match_exclusions(tenant_id, [a]):
        pair = {str(row.get("entity_id") or ""), str(row.get("other_entity_id") or "")}
        if pair == {a, b}:
            return True
    return False


def process_message(body: dict[str, Any]) -> str:
    """Turn one review-queue message into a ``name.variant`` proposal. Returns the outcome."""
    tenant_id = str(body.get("tenant_id") or "")
    a = str(body.get("candidate_entity_id") or "")
    b = str(body.get("new_entity_id") or "")
    if not (tenant_id and a and b):
        raise ValueError("review message needs tenant_id, candidate_entity_id and new_entity_id")
    if a == b:
        return "same_entity"
    first, second = _live(tenant_id, a), _live(tenant_id, b)
    if first is None or second is None:
        logger.info(
            "Dropped a name proposal for a person that no longer exists",
            extra={"tenant_id": tenant_id, "a": a, "b": b},
        )
        return "gone"
    # The resolution worker sends pairs of every entity type (interviews, stories,
    # organizations), but a name.variant item is a person-identity question: the queue
    # is the person review queue and the merge it offers is a person merge.
    types = {str(first.get("entity_type_id") or ""), str(second.get("entity_type_id") or "")}
    if types != {PERSON_TYPE}:
        logger.info(
            "Dropped a name proposal that is not between two persons",
            extra={"tenant_id": tenant_id, "a": a, "b": b, "types": sorted(types)},
        )
        return "not_person"
    if _excluded(tenant_id, a, b):
        logger.info(
            "Dropped a name proposal for a pair kept distinct",
            extra={"tenant_id": tenant_id, "a": a, "b": b},
        )
        return "excluded"
    pair = _proposals.put_name_proposal(
        tenant_id,
        a=a,
        b=b,
        name_similarity=float(body.get("name_similarity") or 0.0),
        structural_score=float(body["score"]) if body.get("score") is not None else None,
        a_name=str(first.get("name") or ""),
        b_name=str(second.get("name") or ""),
        a_aliases=[str(x) for x in first.get("aliases") or []],
        b_aliases=[str(x) for x in second.get("aliases") or []],
        a_asset_count=int(first.get("asset_count") or 0),
        b_asset_count=int(second.get("asset_count") or 0),
    )
    return "proposed" if pair else "exists"


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """SQS batch: one name-variant proposal per message; partial batch failures."""
    failures: list[dict[str, str]] = []
    outcomes: dict[str, int] = {}
    for record in event.get("Records", []):
        message_id = str(record.get("messageId") or "")
        try:
            outcome = process_message(json.loads(record.get("body") or "{}"))
            outcomes[outcome] = outcomes.get(outcome, 0) + 1
        except Exception:  # noqa: BLE001 - one message must not fail the batch
            logger.exception("Identity proposal message failed", extra={"message_id": message_id})
            failures.append({"itemIdentifier": message_id})
    for outcome, count in outcomes.items():
        metrics.add_metric(name=f"NameProposals_{outcome}", unit=MetricUnit.Count, value=count)
    logger.info("Identity proposals batch complete", extra={"outcomes": outcomes})
    return {"batchItemFailures": failures}
