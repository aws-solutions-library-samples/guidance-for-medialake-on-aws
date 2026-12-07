"""Unit tests for the Identity Resolution Pass 3 resolver.

Validates score-threshold routing in
``workers.identity_resolution.resolver.evaluate_resolution``:

- Combined score >= ``HIGH_CONFIDENCE_THRESHOLD`` (0.85) → :class:`MergeProposal`
  enqueued on the review queue. It does NOT publish ``EntityMerged``
.
- ``REVIEW_THRESHOLD`` (0.60) <= score < 0.85 → :class:`ReviewQueue` with
  an SQS message sent to ``REVIEW_QUEUE_URL``.
- Score < ``REVIEW_THRESHOLD`` → :class:`NoMatch` with no side effect
.
- Empty ``scores`` list → :class:`NoMatch`.

The resolver is exercised directly (no SQS / Lambda envelope), with the
EventBridge client and the SQS client patched so we can assert the
serialized payload structure without performing real AWS calls.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from domain.graph_models import MatchScore
from workers.identity_resolution import resolver
from workers.identity_resolution.resolver import (
    HIGH_CONFIDENCE_THRESHOLD,
    NAME_SIMILARITY_REVIEW_THRESHOLD,
    REVIEW_THRESHOLD,
    MergeProposal,
    NoMatch,
    ReviewQueue,
    evaluate_resolution,
)

_TENANT_ID = "tenant-abc"
_NEW_ENTITY_ID = "ent-new"
_CANDIDATE_ID = "ent-candidate"


def _score(
    candidate_id: str = _CANDIDATE_ID,
    combined: float = 0.5,
    *,
    shared_external_ids: int = 0,
    shared_edges: int = 0,
    graph_proximity: float = 0.0,
    name_similarity: float = 0.0,
) -> MatchScore:
    return MatchScore(
        candidate_id=candidate_id,
        combined_score=combined,
        shared_external_ids=shared_external_ids,
        shared_edges=shared_edges,
        graph_proximity=graph_proximity,
        name_similarity=name_similarity,
    )


@pytest.fixture(autouse=True)
def _reset_sqs_singleton():
    """Reset the resolver's lazy SQS client between tests."""
    resolver._sqs_client = None
    yield
    resolver._sqs_client = None


# ---------------------------------------------------------------------------
# Threshold sanity
# ---------------------------------------------------------------------------


class TestThresholdConstants:
    """Threshold constants keep their documented values."""

    def test_high_confidence_threshold_is_0_85(self):
        assert HIGH_CONFIDENCE_THRESHOLD == 0.85

    def test_review_threshold_is_0_60(self):
        assert REVIEW_THRESHOLD == 0.60

    def test_thresholds_ordered(self):
        assert REVIEW_THRESHOLD < HIGH_CONFIDENCE_THRESHOLD


# ---------------------------------------------------------------------------
# Auto-merge branch (score >= 0.85)
# ---------------------------------------------------------------------------


class TestMergeProposalBranch:
    """Score >= 0.85 PROPOSES a merge.

    It used to publish ``EntityMerged`` on its own authority. That is the behaviour
    these tests now assert is gone: the synchronous
    ``POST /entities/{id}/merge`` route is the only writer and the only emitter, so
    a worker that decided independently could not record ``mergedInto``, could not
    be reviewed, and left ``index_entities`` deleting a document the design needs to
    keep.
    """

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    def test_score_at_threshold_proposes_a_merge(self, mock_get_sqs, monkeypatch):
        monkeypatch.setenv("REVIEW_QUEUE_URL", "https://sqs.test/review-queue")
        sqs = MagicMock()
        sqs.send_message.return_value = {"MessageId": "msg-merge-1"}
        mock_get_sqs.return_value = sqs

        decision = evaluate_resolution(
            [_score(combined=HIGH_CONFIDENCE_THRESHOLD)],
            new_entity_id=_NEW_ENTITY_ID,
            tenant_id=_TENANT_ID,
        )

        assert isinstance(decision, MergeProposal)
        assert decision.canonical_entity_id == _CANDIDATE_ID
        assert decision.merged_entity_id == _NEW_ENTITY_ID
        assert decision.score == HIGH_CONFIDENCE_THRESHOLD
        assert decision.tenant_id == _TENANT_ID
        assert decision.message_id == "msg-merge-1"

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    def test_high_score_still_only_proposes(self, mock_get_sqs, monkeypatch):
        monkeypatch.setenv("REVIEW_QUEUE_URL", "https://sqs.test/review-queue")
        sqs = MagicMock()
        sqs.send_message.return_value = {"MessageId": "msg-2"}
        mock_get_sqs.return_value = sqs

        decision = evaluate_resolution(
            [_score(combined=0.97)],
            new_entity_id=_NEW_ENTITY_ID,
            tenant_id=_TENANT_ID,
        )

        assert isinstance(decision, MergeProposal)
        assert decision.score == 0.97

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    def test_proposal_payload_marks_the_action(self, mock_get_sqs, monkeypatch):
        """A proposal rides the review queue, distinguished by ``proposed_action``.

        Same queue as the mid band on purpose: both mean "a governed writer should
        look at this pair", and the only difference is how sure the worker is.
        """
        monkeypatch.setenv("REVIEW_QUEUE_URL", "https://sqs.test/review-queue")
        sqs = MagicMock()
        sqs.send_message.return_value = {"MessageId": "msg-3"}
        mock_get_sqs.return_value = sqs

        evaluate_resolution(
            [_score(candidate_id="canonical-1", combined=0.92)],
            new_entity_id="merged-1",
            tenant_id="tenant-xyz",
        )

        payload = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])
        assert payload["proposed_action"] == "merge"
        assert payload["candidate_entity_id"] == "canonical-1"
        assert payload["new_entity_id"] == "merged-1"
        assert payload["score"] == 0.92
        assert payload["tenant_id"] == "tenant-xyz"

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    def test_picks_highest_score_for_the_proposal(self, mock_get_sqs, monkeypatch):
        """Top-scoring candidate is selected even if not first in list."""
        monkeypatch.setenv("REVIEW_QUEUE_URL", "https://sqs.test/review-queue")
        sqs = MagicMock()
        sqs.send_message.return_value = {"MessageId": "msg-4"}
        mock_get_sqs.return_value = sqs

        decision = evaluate_resolution(
            [
                _score(candidate_id="ent-low", combined=0.55),
                _score(candidate_id="ent-high", combined=0.91),
                _score(candidate_id="ent-mid", combined=0.70),
            ],
            new_entity_id=_NEW_ENTITY_ID,
            tenant_id=_TENANT_ID,
        )

        assert isinstance(decision, MergeProposal)
        assert decision.canonical_entity_id == "ent-high"
        assert decision.score == 0.91

    def test_the_worker_cannot_publish_at_all(self):
        """The demotion, asserted structurally rather than by mocking.

        ``resolver`` no longer imports ``publish_event`` or ``EntityMerged``, so it
        is not merely choosing not to emit — it has no way to. A future edit that
        re-adds the import fails here, which is the point: the id-handling bug that
        currently makes this worker inert will be fixed one day, and that fix must
        not re-arm an unreviewed merge.
        """
        from workers.identity_resolution import resolver

        assert not hasattr(resolver, "publish_event")
        assert not hasattr(resolver, "EntityMerged")
        assert not hasattr(resolver, "_publish_entity_merged")


# ---------------------------------------------------------------------------
# Review-queue branch (0.60 <= score < 0.85)
# ---------------------------------------------------------------------------


class TestReviewQueueBranch:
    """REVIEW_THRESHOLD <= score < HIGH_CONFIDENCE_THRESHOLD."""

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    def test_score_at_review_threshold_queues_for_review(self, mock_get_sqs, monkeypatch):
        monkeypatch.setenv("REVIEW_QUEUE_URL", "https://sqs.test/review-queue")
        sqs = MagicMock()
        sqs.send_message.return_value = {"MessageId": "msg-1"}
        mock_get_sqs.return_value = sqs

        decision = evaluate_resolution(
            [_score(combined=REVIEW_THRESHOLD)],
            new_entity_id=_NEW_ENTITY_ID,
            tenant_id=_TENANT_ID,
        )

        assert isinstance(decision, ReviewQueue)
        assert decision.candidate_id == _CANDIDATE_ID
        assert decision.new_entity_id == _NEW_ENTITY_ID
        assert decision.score == REVIEW_THRESHOLD
        assert decision.message_id == "msg-1"
        sqs.send_message.assert_called_once()

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    def test_score_just_below_high_confidence_queues_for_review(self, mock_get_sqs, monkeypatch):
        monkeypatch.setenv("REVIEW_QUEUE_URL", "https://sqs.test/review-queue")
        sqs = MagicMock()
        sqs.send_message.return_value = {"MessageId": "msg-2"}
        mock_get_sqs.return_value = sqs

        decision = evaluate_resolution(
            [_score(combined=0.84)],
            new_entity_id=_NEW_ENTITY_ID,
            tenant_id=_TENANT_ID,
        )

        assert isinstance(decision, ReviewQueue)
        assert decision.score == 0.84

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    def test_review_queue_message_payload(self, mock_get_sqs, monkeypatch):
        monkeypatch.setenv("REVIEW_QUEUE_URL", "https://sqs.test/review-queue")
        sqs = MagicMock()
        sqs.send_message.return_value = {"MessageId": "msg-3"}
        mock_get_sqs.return_value = sqs

        evaluate_resolution(
            [_score(candidate_id="cand-1", combined=0.75)],
            new_entity_id="new-1",
            tenant_id="tenant-1",
        )

        kwargs = sqs.send_message.call_args.kwargs
        assert kwargs["QueueUrl"] == "https://sqs.test/review-queue"
        body = json.loads(kwargs["MessageBody"])
        assert body == {
            "tenant_id": "tenant-1",
            "candidate_entity_id": "cand-1",
            "new_entity_id": "new-1",
            "score": 0.75,
            "name_similarity": 0.0,
            # The mid band asks for a review; the high band asks for a merge. Both
            # ride this queue, and this is what tells them apart.
            "proposed_action": "review",
        }

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    def test_review_queue_does_not_merge(self, mock_get_sqs, monkeypatch):
        monkeypatch.setenv("REVIEW_QUEUE_URL", "https://sqs.test/review-queue")
        sqs = MagicMock()
        sqs.send_message.return_value = {"MessageId": "msg-4"}
        mock_get_sqs.return_value = sqs

        evaluate_resolution(
            [_score(combined=0.7)],
            new_entity_id=_NEW_ENTITY_ID,
            tenant_id=_TENANT_ID,
        )

        # A review-band candidate asks for a review, not a merge. Asserted on the
        # payload rather than on a publish mock, because the module can no longer
        # publish anything at all.
        payload = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])
        assert payload["proposed_action"] == "review"

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    def test_missing_review_queue_url_does_not_raise(self, mock_get_sqs, monkeypatch):
        """Without REVIEW_QUEUE_URL, the resolver returns ReviewQueue with
        ``message_id=None`` rather than crashing — useful in unit tests
        and during local development where the queue may not be wired up.
        """
        monkeypatch.delenv("REVIEW_QUEUE_URL", raising=False)

        decision = evaluate_resolution(
            [_score(combined=0.7)],
            new_entity_id=_NEW_ENTITY_ID,
            tenant_id=_TENANT_ID,
        )

        assert isinstance(decision, ReviewQueue)
        assert decision.message_id is None
        # SQS client must not be invoked when no queue URL is configured.
        mock_get_sqs.assert_not_called()


# ---------------------------------------------------------------------------
# No-match branch (score < 0.60)
# ---------------------------------------------------------------------------


class TestNoMatchBranch:
    """Combined score < REVIEW_THRESHOLD takes no action."""

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    def test_score_just_below_review_threshold_no_match(self, mock_get_sqs):
        decision = evaluate_resolution(
            [_score(combined=0.59)],
            new_entity_id=_NEW_ENTITY_ID,
            tenant_id=_TENANT_ID,
        )

        assert isinstance(decision, NoMatch)
        assert decision.new_entity_id == _NEW_ENTITY_ID
        assert decision.tenant_id == _TENANT_ID
        mock_get_sqs.assert_not_called()

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    def test_zero_score_no_match(self, mock_get_sqs):
        decision = evaluate_resolution(
            [_score(combined=0.0)],
            new_entity_id=_NEW_ENTITY_ID,
            tenant_id=_TENANT_ID,
        )

        assert isinstance(decision, NoMatch)
        mock_get_sqs.assert_not_called()

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    def test_empty_scores_list_no_match(self, mock_get_sqs):
        decision = evaluate_resolution(
            [],
            new_entity_id=_NEW_ENTITY_ID,
            tenant_id=_TENANT_ID,
        )

        assert isinstance(decision, NoMatch)
        mock_get_sqs.assert_not_called()


# ---------------------------------------------------------------------------
# Threshold boundary semantics — exactly at thresholds use >= rules
# ---------------------------------------------------------------------------


class TestNameSimilarityReviewRouting:
    """Name similarity routes doubtful pairs to review — never to auto-merge.

    This is the cross-asset case: the same person recorded in two different
    assets shares no external id, no edge, no proximity, so ``combined_score``
    is zero. Only the name can flag the pair, and only ever to review.
    """

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    def test_high_name_similarity_zero_structural_routes_to_review(self, mock_get_sqs, monkeypatch):
        monkeypatch.setenv("REVIEW_QUEUE_URL", "https://sqs.test/review-queue")
        sqs = MagicMock()
        sqs.send_message.return_value = {"MessageId": "rev-name-1"}
        mock_get_sqs.return_value = sqs

        decision = evaluate_resolution(
            [_score(combined=0.0, name_similarity=0.95)],
            new_entity_id=_NEW_ENTITY_ID,
            tenant_id=_TENANT_ID,
        )

        assert isinstance(decision, ReviewQueue)
        # The effective score reported is the name similarity, not the zero
        # structural score.
        assert decision.score == 0.95
        assert decision.name_similarity == 0.95
        # A name resemblance asks for a review, never a merge — the queue message
        # carries proposed_action="review", not "merge".
        payload = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])
        assert payload["proposed_action"] == "review"

    def test_name_similarity_never_auto_merges(self):
        """Even a perfect name match with zero structural stays in review.

        Asserted on the decision type: a name resemblance can only ever produce a
        ReviewQueue, never a MergeProposal. The module cannot publish at all
        (see TestMergeProposalBranch.test_the_worker_cannot_publish_at_all).
        """
        decision = evaluate_resolution(
            [_score(combined=0.10, name_similarity=1.0)],
            new_entity_id=_NEW_ENTITY_ID,
            tenant_id=_TENANT_ID,
        )

        assert isinstance(decision, ReviewQueue)
        assert not isinstance(decision, MergeProposal)

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    def test_low_name_similarity_and_low_structural_is_no_match(self, mock_get_sqs):
        decision = evaluate_resolution(
            [_score(combined=0.30, name_similarity=0.40)],
            new_entity_id=_NEW_ENTITY_ID,
            tenant_id=_TENANT_ID,
        )

        assert isinstance(decision, NoMatch)
        mock_get_sqs.assert_not_called()

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    def test_strong_structural_still_proposes_regardless_of_name(self, mock_get_sqs, monkeypatch):
        """Name similarity is additive for review; it never blocks a genuine
        structural merge proposal."""
        monkeypatch.setenv("REVIEW_QUEUE_URL", "https://sqs.test/review-queue")
        sqs = MagicMock()
        sqs.send_message.return_value = {"MessageId": "merge-name-1"}
        mock_get_sqs.return_value = sqs

        decision = evaluate_resolution(
            [_score(combined=0.90, name_similarity=0.0)],
            new_entity_id=_NEW_ENTITY_ID,
            tenant_id=_TENANT_ID,
        )

        assert isinstance(decision, MergeProposal)
        sqs.send_message.assert_called_once()
        payload = json.loads(sqs.send_message.call_args.kwargs["MessageBody"])
        assert payload["proposed_action"] == "merge"

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    def test_review_selects_candidate_with_highest_effective_score(self, mock_get_sqs, monkeypatch):
        """When one candidate is structurally mid and another is name-similar,
        the higher effective score wins the review slot."""
        monkeypatch.setenv("REVIEW_QUEUE_URL", "https://sqs.test/review-queue")
        sqs = MagicMock()
        sqs.send_message.return_value = {"MessageId": "m"}
        mock_get_sqs.return_value = sqs

        decision = evaluate_resolution(
            [
                _score(candidate_id="ent-structural", combined=0.65),
                _score(candidate_id="ent-name", combined=0.0, name_similarity=0.92),
            ],
            new_entity_id=_NEW_ENTITY_ID,
            tenant_id=_TENANT_ID,
        )

        assert isinstance(decision, ReviewQueue)
        assert decision.candidate_id == "ent-name"
        assert decision.score == 0.92

    def test_name_review_threshold_matches_review_threshold(self):
        # Documented as tunable but currently aligned with the structural bar.
        assert NAME_SIMILARITY_REVIEW_THRESHOLD == REVIEW_THRESHOLD


class TestThresholdBoundaries:
    """Boundary conditions per spec wording: >= uses ge for both thresholds."""

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    def test_exactly_high_confidence_is_a_merge_proposal(self, mock_get_sqs, monkeypatch):
        monkeypatch.setenv("REVIEW_QUEUE_URL", "https://sqs.test/q")
        sqs = MagicMock()
        sqs.send_message.return_value = {"MessageId": "m"}
        mock_get_sqs.return_value = sqs

        decision = evaluate_resolution(
            [_score(combined=0.85)],
            new_entity_id=_NEW_ENTITY_ID,
            tenant_id=_TENANT_ID,
        )

        assert isinstance(decision, MergeProposal)

    @patch("workers.identity_resolution.resolver._get_sqs_client")
    def test_exactly_review_threshold_is_review_queue(self, mock_get_sqs, monkeypatch):
        monkeypatch.setenv("REVIEW_QUEUE_URL", "https://sqs.test/q")
        sqs = MagicMock()
        sqs.send_message.return_value = {"MessageId": "m"}
        mock_get_sqs.return_value = sqs

        decision = evaluate_resolution(
            [_score(combined=0.60)],
            new_entity_id=_NEW_ENTITY_ID,
            tenant_id=_TENANT_ID,
        )

        assert isinstance(decision, ReviewQueue)
