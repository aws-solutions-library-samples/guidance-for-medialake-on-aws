"""Pass 3 — score evaluation and merge/review/no-op decision.

This module owns the threshold-evaluation step of the 3-pass identity
resolution algorithm. It consumes the
list of structural :class:`MatchScore` results produced by Pass 2 and
returns a :class:`ResolutionDecision` indicating whether to:

- :class:`MergeProposal` — combined score ≥ :data:`HIGH_CONFIDENCE_THRESHOLD`:
  enqueue a merge PROPOSAL. It does not merge.
- :class:`ReviewQueue` — the effective score (the greater of the structural
  ``combined_score`` and the ``name_similarity``) falls in
  ``[REVIEW_THRESHOLD, HIGH_CONFIDENCE_THRESHOLD)``, or the names are similar
  enough on their own: enqueue the candidate pair on the human-review SQS
  queue. Name similarity can reach review but never a merge proposal — the
  cross-asset lever (same person in two assets shares no structural evidence,
  only a name), kept to review-only for exactly that reason.
- :class:`NoMatch` — combined score < :data:`REVIEW_THRESHOLD`: take no
  action; the new entity stands alone.

**This worker is a proposer, not a writer**. It used to
publish ``EntityMerged`` itself at ≥ 0.85, unreviewed and without writing a row;
see :class:`MergeProposal` for what was wrong with that and why it went unnoticed.
The general rule it now follows: a synchronous, governed route performs the write,
and asynchronous machinery either reacts to what that route did or proposes work
for it — never decides. So the only side effect left here is an SQS send.

The function :func:`evaluate_resolution` is pure with respect to
threshold logic but performs that send. It is intentionally
side-effecting here rather than splitting into a "decide" and "act"
pair because this is the single integration point the worker handler
needs to call after Pass 2 completes.

"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

import boto3
from aws_lambda_powertools import Logger

# ``MatchScore`` lives in the entities domain layer — pure Python, no AWS.
from domain.graph_models import MatchScore

logger = Logger()


# ---------------------------------------------------------------------------
# Thresholds for the three-pass identity resolution algorithm
# ---------------------------------------------------------------------------

#: Combined score at or above which two entities are auto-merged
HIGH_CONFIDENCE_THRESHOLD: float = 0.85

#: Combined score at or above which a candidate pair is queued for human
#: review, but below the auto-merge threshold.
REVIEW_THRESHOLD: float = 0.60

#: Name-similarity at or above which a candidate pair is queued for human review
#: regardless of structural score. This is the cross-asset lever: the same
#: person recorded in two different assets shares no external id, no edge and no
#: proximity, so ``combined_score`` is zero — only the name can flag the pair,
#: and only ever *to review*, never to auto-merge. Kept as its own constant so
#: the name bar can be tuned independently of the structural review bar.
NAME_SIMILARITY_REVIEW_THRESHOLD: float = 0.60


# ---------------------------------------------------------------------------
# Decision types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MergeProposal:
    """Decision: PROPOSE a merge for a governed writer to perform.

    Formerly ``AutoMerge``, and the rename is the substance of the change. This
    worker used to publish ``EntityMerged`` on its own authority at
    ``score >= 0.85`` — unreviewed, with no type or origin filter, and writing
    NOTHING to DynamoDB. Three things were wrong with that, each fatal alone:

    - it merged with no human involved, on a path no pipeline ever called;
    - it never set ``mergedInto`` or ``lifecycleState``, so "any id ever handed out
      still resolves" was false and there was nothing for a merge redirect to
      follow;
    - ``index_entities`` deleted the loser's OpenSearch doc in response, so the
      merge was unqueryable afterwards.

    It survived because the worker is inert today: Pass 1 harvests candidate ids
    from the OpenSearch ``_id`` (``{tenant}:{entity}``) while Pass 2 matches a bare
    ``c.id``, so nothing ever matched and every decision collapsed to ``NoMatch``.
    Whoever corrects that id handling ARMS this worker in the same commit — which is
    why the demotion lands first.

    A proposal is now enqueued for the same queue a review-band candidate goes to,
    and ``POST /entities/{id}/merge`` is the sole writer and the sole emitter of
    ``EntityMerged``. This also makes re-proposing free: the route converges, so a
    duplicate proposal is a no-op rather than a second merge.
    """

    canonical_entity_id: str
    merged_entity_id: str
    score: float
    tenant_id: str
    #: SQS MessageId of the enqueued proposal. Named ``message_id`` and not
    #: ``event_id`` because nothing is published any more.
    message_id: str | None = None


@dataclass(frozen=True)
class ReviewQueue:
    """Decision: queue the candidate pair for human review.

    ``score`` is the effective score that cleared the review bar — the greater
    of the structural ``combined_score`` and the ``name_similarity`` — so a pair
    flagged purely on a name resemblance reports the resemblance rather than a
    misleading structural zero. ``name_similarity`` is carried alongside so the
    reviewer can see the basis of the suggestion.
    """

    candidate_id: str
    new_entity_id: str
    score: float
    tenant_id: str
    name_similarity: float = 0.0
    message_id: str | None = None


@dataclass(frozen=True)
class NoMatch:
    """Decision: no candidate met the review threshold; entity stands alone."""

    new_entity_id: str
    tenant_id: str


ResolutionDecision = MergeProposal | ReviewQueue | NoMatch


# ---------------------------------------------------------------------------
# Lazy SQS client (review queue)
# ---------------------------------------------------------------------------

_sqs_client: Any = None


def _get_sqs_client() -> Any:
    """Lazy-init the SQS client used to enqueue review-queue messages."""
    global _sqs_client  # noqa: PLW0603
    if _sqs_client is None:
        _sqs_client = boto3.client("sqs")
    return _sqs_client


# ---------------------------------------------------------------------------
# Side-effect helpers
# ---------------------------------------------------------------------------


def _select_top_score(scores: list[MatchScore]) -> MatchScore | None:
    """Return the candidate with the highest combined (structural) score.

    Used for the auto-merge decision, which rests on structural evidence alone.
    The structural-match gateway (Pass 2) does not guarantee ordering, so we
    sort defensively here. Ties are broken by candidate_id for deterministic
    behavior in tests.
    """
    if not scores:
        return None
    return max(scores, key=lambda s: (s.combined_score, s.candidate_id))


def _effective_review_score(score: MatchScore) -> float:
    """The score that decides review: the greater of structural and name.

    A candidate is review-worthy if it is either structurally close *or*
    name-similar. Taking the maximum means a cross-asset pair with zero
    structural evidence but a strong name match is still surfaced, while a
    structurally close pair is unaffected.
    """
    return max(score.combined_score, score.name_similarity)


def _select_top_review(scores: list[MatchScore]) -> MatchScore | None:
    """Return the best candidate for the review decision, or ``None``.

    Ranked by effective review score (structural or name), ties broken by
    candidate_id for determinism.
    """
    if not scores:
        return None
    return max(scores, key=lambda s: (_effective_review_score(s), s.candidate_id))


def _propose_merge(
    *,
    canonical_entity_id: str,
    merged_entity_id: str,
    score: float,
    tenant_id: str,
) -> str | None:
    """Enqueue a merge PROPOSAL. Emits no event and writes no row.

    Deliberately the same queue as a review-band candidate, distinguished by
    ``proposed_action``: both are "a governed writer should look at this pair", and
    the only difference is how strongly this worker believes it. Whoever consumes
    the queue opens an ``identity.merge`` review or — under an unattended policy —
    calls ``POST /entities/{id}/merge``, which is the one path that writes.
    """
    return _send_to_review_queue(
        candidate_id=canonical_entity_id,
        new_entity_id=merged_entity_id,
        score=score,
        tenant_id=tenant_id,
        proposed_action="merge",
    )


def _send_to_review_queue(
    *,
    candidate_id: str,
    new_entity_id: str,
    score: float,
    tenant_id: str,
    name_similarity: float = 0.0,
    proposed_action: str = "review",
) -> str | None:
    """Send a review-queue message to the SQS queue at ``REVIEW_QUEUE_URL``.

    Returns the SQS ``MessageId`` on success, or ``None`` if the queue
    URL is not configured (e.g., during unit tests). Failures are logged
    and re-raised so the worker can mark the message as a batch item
    failure for SQS retry.
    """
    queue_url = os.environ.get("REVIEW_QUEUE_URL", "")
    if not queue_url:
        # In tests the review queue may not be wired up. We still want
        # the decision to be returned so the caller can observe it.
        logger.warning(
            "REVIEW_QUEUE_URL is not set — review-queue decision is not enqueued",
            extra={
                "candidate_id": candidate_id,
                "new_entity_id": new_entity_id,
                "tenant_id": tenant_id,
            },
        )
        return None

    payload = {
        "tenant_id": tenant_id,
        "candidate_entity_id": candidate_id,
        "new_entity_id": new_entity_id,
        "score": score,
        "name_similarity": name_similarity,
        # "review" (the mid band) or "merge" (a high-confidence proposal). The
        # consumer decides what to do; this worker only says how sure it is.
        "proposed_action": proposed_action,
    }

    response = _get_sqs_client().send_message(
        QueueUrl=queue_url,
        MessageBody=json.dumps(payload),
    )
    return response.get("MessageId")


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def evaluate_resolution(
    scores: list[MatchScore],
    *,
    new_entity_id: str,
    tenant_id: str,
) -> ResolutionDecision:
    """Run Pass 3 — score evaluation and merge/review/no-op routing.

    Selects the top-scoring candidate from ``scores`` and returns a
    :class:`ResolutionDecision`:

    - ``combined_score >= HIGH_CONFIDENCE_THRESHOLD`` (0.85): enqueues a merge
      PROPOSAL and returns a :class:`MergeProposal`. It does not merge, and it
      publishes nothing.
    - ``REVIEW_THRESHOLD <= combined_score < HIGH_CONFIDENCE_THRESHOLD``:
      sends a message to the review SQS queue and returns a
      :class:`ReviewQueue`.
    - Otherwise (including empty ``scores``): returns a :class:`NoMatch`
      and performs no side effect.

    Args:
        scores: Structural-match results from Pass 2.
        new_entity_id: ID of the newly created entity being resolved.
        tenant_id: Tenant identifier for multi-tenant isolation.

    Returns:
        A :class:`ResolutionDecision` describing the outcome. The
        decision contains the published event ID (auto-merge) or the
        SQS MessageId (review-queue) when the side effect succeeded.

    Raises:
        Any exception raised by SQS — the caller
        (worker handler) is expected to catch it and report the SQS
        record as a batch item failure for retry.
    """
    # Auto-merge is decided on STRUCTURAL evidence alone. Name similarity never
    # participates here: a mere resemblance must not be able to collapse two
    # entities on its own — that is what the review path is for.
    structural_top = _select_top_score(scores)
    if structural_top is None:
        logger.info(
            "No candidates — entity stands alone",
            extra={"tenant_id": tenant_id, "entity_id": new_entity_id},
        )
        return NoMatch(new_entity_id=new_entity_id, tenant_id=tenant_id)

    if structural_top.combined_score >= HIGH_CONFIDENCE_THRESHOLD:
        candidate_id = structural_top.candidate_id
        score = structural_top.combined_score
        logger.info(
            "Proposing a merge (score >= HIGH_CONFIDENCE_THRESHOLD)",
            extra={
                "tenant_id": tenant_id,
                "merged_entity_id": new_entity_id,
                "canonical_entity_id": candidate_id,
                "score": score,
                "threshold": HIGH_CONFIDENCE_THRESHOLD,
            },
        )
        message_id = _propose_merge(
            canonical_entity_id=candidate_id,
            merged_entity_id=new_entity_id,
            score=score,
            tenant_id=tenant_id,
        )
        return MergeProposal(
            canonical_entity_id=candidate_id,
            merged_entity_id=new_entity_id,
            score=score,
            tenant_id=tenant_id,
            message_id=message_id,
        )

    # Review is decided on the effective score — structural OR name — so a
    # cross-asset pair with zero structural evidence but a similar name is still
    # surfaced to a human. The candidate chosen is the one with the highest
    # effective score, which may differ from the top structural candidate.
    review_top = _select_top_review(scores)
    assert review_top is not None  # scores is non-empty (structural_top set)
    effective = _effective_review_score(review_top)

    if (
        effective >= REVIEW_THRESHOLD
        or review_top.name_similarity >= NAME_SIMILARITY_REVIEW_THRESHOLD
    ):
        logger.info(
            "Queueing candidate pair for human review",
            extra={
                "tenant_id": tenant_id,
                "new_entity_id": new_entity_id,
                "candidate_id": review_top.candidate_id,
                "score": effective,
                "name_similarity": review_top.name_similarity,
                "review_threshold": REVIEW_THRESHOLD,
                "name_similarity_review_threshold": NAME_SIMILARITY_REVIEW_THRESHOLD,
                "high_confidence_threshold": HIGH_CONFIDENCE_THRESHOLD,
            },
        )
        message_id = _send_to_review_queue(
            candidate_id=review_top.candidate_id,
            new_entity_id=new_entity_id,
            score=effective,
            tenant_id=tenant_id,
            name_similarity=review_top.name_similarity,
        )
        return ReviewQueue(
            candidate_id=review_top.candidate_id,
            new_entity_id=new_entity_id,
            score=effective,
            tenant_id=tenant_id,
            name_similarity=review_top.name_similarity,
            message_id=message_id,
        )

    logger.info(
        "Top candidate below review threshold — no action",
        extra={
            "tenant_id": tenant_id,
            "new_entity_id": new_entity_id,
            "top_candidate_id": review_top.candidate_id,
            "top_score": effective,
            "review_threshold": REVIEW_THRESHOLD,
        },
    )
    return NoMatch(new_entity_id=new_entity_id, tenant_id=tenant_id)
