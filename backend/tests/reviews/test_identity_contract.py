"""Domain tests for the typed identity-review contract.

The contract's whole value is that an under-specified or mis-shaped decision is a 400
rather than a downstream surprise, so most of these tests assert a REFUSAL. Each one
closes a way the review would otherwise render or resolve wrongly against real data:

* a payload that does not match the purpose (the wrong workspace, on real people);
* a decision carrying another variant's fields (a caller believing something untrue
  about what will happen);
* ``name`` with both an existing entity and a new name (how a reviewer who thought they
  were linking creates a duplicate);
* ``defer`` with no clock (a review that quietly never comes back);
* a merge review in single mode (nowhere to put the second side);
* a negative constraint with no expiry (a permanent suppression of future CORRECT
  matches after an appearance change).

"""

from __future__ import annotations

import pytest
from domain.identity import (
    NEGATIVE_CONSTRAINT_DEFAULT_TTL_DAYS,
    Actor,
    CandidateRef,
    CelebrityVote,
    DeferDetail,
    IdentityDecision,
    IdentityDecisionKind,
    IdentityMergePayload,
    IdentityNamingPayload,
    NamedTarget,
    NegativeConstraint,
    NegativeConstraintScope,
    PrefillSuggestion,
    RankedMatch,
    ReviewPurpose,
    SubjectOccurrence,
    default_constraint_expiry,
    is_identity_purpose,
)
from domain.models import ReviewMode, ReviewSubject
from pydantic import ValidationError


def _naming_payload(**overrides) -> IdentityNamingPayload:
    data = {
        "candidate_ref": CandidateRef(run_id="nr-1", cluster_id="cl-0000"),
        "asset_id": "asset-1",
        "subject_occurrences": [
            SubjectOccurrence(track_id="t1", time_start_ms=0, time_end_ms=4000)
        ],
    }
    data.update(overrides)
    return IdentityNamingPayload(**data)


def _merge_payload(**overrides) -> IdentityMergePayload:
    data = {"left_entity_id": "e-left", "right_entity_id": "e-right"}
    data.update(overrides)
    return IdentityMergePayload(**data)


# ---------------------------------------------------------------------------
# Purpose
# ---------------------------------------------------------------------------


class TestPurpose:
    def test_generic_is_the_default_so_existing_reviews_keep_hydrating(self):
        """GENERIC means "no typed payload", not "unknown" — every review written before
        this contract has to keep loading."""
        assert ReviewPurpose("generic") is ReviewPurpose.GENERIC
        assert not is_identity_purpose(ReviewPurpose.GENERIC)

    @pytest.mark.parametrize("purpose", ["identity.naming", "identity.merge"])
    def test_identity_purposes_require_the_extra_capability(self, purpose):
        assert is_identity_purpose(purpose)

    def test_an_unknown_purpose_is_not_an_identity_purpose(self):
        """A corrupt or future value must not lock a reviewer out of a generic review,
        and it must not silently admit itself to the identity capability either."""
        assert not is_identity_purpose("identity.something-new")
        assert not is_identity_purpose("")


# ---------------------------------------------------------------------------
# Payloads
# ---------------------------------------------------------------------------


class TestNamingPayload:
    def test_it_carries_the_candidate_reference_for_provenance(self):
        """Nothing dereferences artifactUri: the payload beside it is a COPY, so the
        review survives the run's artifact expiring."""
        payload = _naming_payload()
        assert payload.candidate_ref.run_id == "nr-1"
        assert payload.candidate_ref.cluster_id == "cl-0000"
        assert payload.schema_version == 1

    def test_occurrences_are_capped(self):
        """The payload has to fit a DynamoDB item; a review that cannot be written is
        worse than one showing a subset of occurrences."""
        many = [
            SubjectOccurrence(track_id=f"t{i}", time_start_ms=i, time_end_ms=i + 1)
            for i in range(200)
        ]
        with pytest.raises(ValidationError, match="occurrences per identity review"):
            _naming_payload(subject_occurrences=many)

    def test_ranked_matches_are_capped(self):
        matches = [RankedMatch(entity_id=f"e{i}", similarity=90.0) for i in range(20)]
        with pytest.raises(ValidationError, match="ranked matches"):
            _naming_payload(ranked_matches=matches)

    def test_a_match_records_the_model_and_the_vector_it_hit(self):
        """A similarity score is meaningless without the model that produced it, and an
        audit needs the specific vector."""
        match = RankedMatch(
            entity_id="e-1",
            similarity=91.4,
            face_model_version="7.0",
            matched_face_id="face-abc",
        )
        assert match.face_model_version == "7.0"
        assert match.matched_face_id == "face-abc"

    def test_a_suppressed_match_is_marked_not_omitted(self):
        """So a reviewer can see that a constraint fired instead of wondering why an
        obvious match is missing."""
        match = RankedMatch(
            entity_id="e-1", similarity=99.0, suppressed=True, suppression_reason="keep_distinct"
        )
        assert match.suppressed is True
        assert match.suppression_reason

    def test_an_occurrence_with_an_inverted_range_is_refused(self):
        with pytest.raises(ValidationError, match="time_end_ms"):
            SubjectOccurrence(track_id="t1", time_start_ms=5000, time_end_ms=1000)

    def test_a_prefill_is_a_suggestion_not_a_decision(self):
        payload = _naming_payload(
            prefill=PrefillSuggestion(source="celebrity_vote", name="Jane Doe", confidence=96.2),
            celebrity_vote=CelebrityVote(name="Jane Doe", score=96.2, datapoints=14),
        )
        assert payload.prefill.name == "Jane Doe"
        assert payload.celebrity_vote.datapoints == 14


class TestMergePayload:
    def test_two_sides_are_required_to_differ(self):
        """Merging an identity into itself is a no-op that would still consume a
        reviewer's time."""
        with pytest.raises(ValidationError, match="two DIFFERENT identities"):
            _merge_payload(right_entity_id="e-left")

    def test_it_holds_per_side_evidence(self):
        payload = _merge_payload()
        assert payload.evidence.left_occurrences == []
        assert payload.schema_version == 1


# ---------------------------------------------------------------------------
# Anchors
# ---------------------------------------------------------------------------


class TestRegionFrameTime:
    """A region subject carries the moment it belongs to through the shared Extent."""

    _BOX = {"x": 0.1, "y": 0.1, "width": 0.2, "height": 0.2}

    def _subject(self, extent):
        return ReviewSubject.model_validate(
            {"ref": {"kind": "asset_segment", "assetId": "a1", "extent": extent}}
        )

    def test_a_region_subject_can_carry_the_moment_it_belongs_to(self):
        """ "This box at this time" — a face-evidence frame says which second it is."""
        subject = self._subject(
            {"kind": "region", "box": self._BOX, "frameTime": {"value": 41200, "rate": 1000}}
        )
        assert subject.extent.frame_time is not None
        assert subject.subject_key.endswith("#0000000041200000")

    def test_a_region_subject_without_a_frame_time_still_validates(self):
        """An image region has no moment to stamp."""
        subject = self._subject({"kind": "region", "box": self._BOX})
        assert subject.extent.frame_time is None
        assert subject.subject_key.endswith("#-")

    def test_a_frame_time_on_a_time_range_is_refused(self):
        """Refused rather than ignored: it confuses the track with one of its frames."""
        with pytest.raises(ValidationError):
            self._subject(
                {
                    "kind": "time_range",
                    "timeRange": {
                        "start_time": {"value": 0, "rate": 1},
                        "duration": {"value": 1, "rate": 1},
                    },
                    "frameTime": {"value": 500, "rate": 1000},
                }
            )

    def test_a_negative_frame_time_is_refused(self):
        with pytest.raises((ValidationError, ValueError)):
            self._subject(
                {"kind": "region", "box": self._BOX, "frameTime": {"value": -1, "rate": 1000}}
            )


# ---------------------------------------------------------------------------
# Review pairing
# ---------------------------------------------------------------------------


class TestReviewPurposePairing:
    def _review(self, **overrides):
        from domain.models import Review

        data = {
            "review_id": "rv-1",
            "tenant_id": "t-1",
            "title": "Who is this?",
            "type_id": "identity",
            "queue_id": "identity",
        }
        data.update(overrides)
        return Review(**data)

    def test_a_generic_review_needs_no_payload(self):
        review = self._review()
        assert review.purpose is ReviewPurpose.GENERIC
        assert review.identity_payload is None
        assert review.is_identity_review is False

    def test_an_identity_purpose_requires_its_payload(self):
        """A naming review with no payload is a workspace with nothing to show and no
        way to say why."""
        with pytest.raises(ValidationError, match="requires its typed payload"):
            self._review(purpose=ReviewPurpose.IDENTITY_NAMING)

    def test_the_wrong_payload_for_the_purpose_is_refused(self):
        """A mismatched payload would render the wrong workspace against real data."""
        with pytest.raises(ValidationError, match="does not carry"):
            self._review(
                purpose=ReviewPurpose.IDENTITY_NAMING,
                identity_naming=_naming_payload(),
                identity_merge=_merge_payload(),
            )

    def test_a_payload_on_a_generic_review_is_refused(self):
        with pytest.raises(ValidationError, match="does not carry"):
            self._review(identity_naming=_naming_payload())

    def test_a_naming_review_resolves_its_payload(self):
        review = self._review(
            purpose=ReviewPurpose.IDENTITY_NAMING, identity_naming=_naming_payload()
        )
        assert review.identity_payload is review.identity_naming
        assert review.is_identity_review is True

    def test_a_merge_review_requires_comparison_mode(self):
        """It is the first real consumer of the reserved mode; single mode has nowhere to
        put the second side."""
        with pytest.raises(ValidationError, match="requires mode 'comparison'"):
            self._review(purpose=ReviewPurpose.IDENTITY_MERGE, identity_merge=_merge_payload())

    def test_a_merge_review_in_comparison_mode_validates(self):
        review = self._review(
            purpose=ReviewPurpose.IDENTITY_MERGE,
            identity_merge=_merge_payload(),
            mode=ReviewMode.COMPARISON,
        )
        assert review.identity_payload is review.identity_merge


# ---------------------------------------------------------------------------
# Decisions
# ---------------------------------------------------------------------------


class TestNamedTarget:
    def test_an_existing_identity_is_a_valid_target(self):
        target = NamedTarget(entity_id="e-1")
        assert target.is_new_identity is False

    def test_a_new_identity_needs_a_name_and_a_kind(self):
        target = NamedTarget(name="Jane Doe", identity_kind="human_person")
        assert target.is_new_identity is True

    def test_a_new_identity_without_a_kind_is_refused(self):
        """The kind is what the relationship contracts constrain, and it cannot be
        inferred from a name."""
        with pytest.raises(ValidationError, match="requires identityKind"):
            NamedTarget(name="Jane Doe")

    def test_a_kind_outside_the_closed_vocabulary_is_refused(self):
        """`person` looks obviously right and is not a kind. The Entity Service was the
        only thing checking, so the decision was accepted with HTTP 201 and the pipeline
        failed minutes later on `could not mint an identity (HTTP 400)` — with the
        reviewer gone and their work recoverable only by deciding all of it again."""
        with pytest.raises(ValidationError, match="is not one of"):
            NamedTarget(name="Jane Doe", identity_kind="person")

    def test_every_kind_the_entity_service_accepts_is_accepted_here(self):
        """The mirrored vocabulary must not be a SUBSET, or this check becomes the thing
        that rejects a legitimate decision."""
        from domain.identity import IDENTITY_KINDS

        for kind in IDENTITY_KINDS:
            assert NamedTarget(name="Jane Doe", identity_kind=kind).identity_kind == kind

    def test_the_kind_is_only_required_of_a_new_identity(self):
        """Linking to an existing identity does not restate its kind, and demanding one
        would reject the commonest naming decision there is."""
        assert NamedTarget(entity_id="e-1").identity_kind == ""

    def test_the_mirrored_vocabulary_still_matches_the_entity_services(self):
        """A mirror that drifts is worse than no mirror: it either rejects a decision the
        Entity Service would accept, or lets through one it will refuse — which is the bug
        this check exists to close, reintroduced silently.

        Read from source rather than imported because a service does not import another
        service's domain, and `domain.identity` resolves to reviews' own module here.
        """
        import ast
        from pathlib import Path

        from domain.identity import IDENTITY_KINDS

        source = Path(__file__).resolve().parents[2] / "src" / "entities" / "domain" / "identity.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        found: set[str] | None = None
        for node in ast.walk(tree):
            targets = (
                [node.target] if isinstance(node, ast.AnnAssign) else getattr(node, "targets", [])
            )
            if not any(isinstance(t, ast.Name) and t.id == "IDENTITY_KINDS" for t in targets):
                continue
            # `frozenset({...})` — the literal is the call's single argument.
            call = node.value
            assert isinstance(call, ast.Call), "expected IDENTITY_KINDS = frozenset({...})"
            found = set(ast.literal_eval(call.args[0]))
            break

        assert found is not None, f"IDENTITY_KINDS not found in {source}"
        assert set(IDENTITY_KINDS) == found

    def test_both_forms_together_are_refused(self):
        """A silent winner between "link to Jane" and "create a Jane" is how a duplicate
        identity gets created by a reviewer who thought they were linking."""
        with pytest.raises(ValidationError, match="never both"):
            NamedTarget(entity_id="e-1", name="Jane Doe", identity_kind="human_person")

    def test_neither_form_is_refused(self):
        with pytest.raises(ValidationError, match="needs a target"):
            NamedTarget()


class TestIdentityDecision:
    def test_a_name_decision_needs_a_target(self):
        with pytest.raises(ValidationError, match="requires 'target'"):
            IdentityDecision(kind=IdentityDecisionKind.NAME)

    def test_a_valid_name_decision(self):
        decision = IdentityDecision(
            kind=IdentityDecisionKind.NAME,
            target=NamedTarget(entity_id="e-1"),
            decided_by=Actor(id="user-1"),
        )
        assert decision.is_terminal is True
        assert decision.schema_version == 1

    def test_a_merge_decision_needs_the_surviving_identity(self):
        with pytest.raises(ValidationError, match="mergeTargetEntityId"):
            IdentityDecision(kind=IdentityDecisionKind.MERGE_INTO)

    def test_a_rejection_needs_nothing(self):
        """ "This is not a person" (a poster, a reflection) carries no keep-distinct
        implication, so the constraint is optional."""
        decision = IdentityDecision(kind=IdentityDecisionKind.REJECT_NOT_PERSON)
        assert decision.is_terminal is True

    def test_a_rejection_may_carry_a_keep_distinct_constraint(self):
        decision = IdentityDecision(
            kind=IdentityDecisionKind.REJECT_NOT_PERSON,
            negative_constraint=NegativeConstraint(entity_a="e-1", entity_b="e-2"),
        )
        assert decision.negative_constraint.scope is NegativeConstraintScope.TENANT

    def test_a_deferral_needs_a_reason_and_a_clock(self):
        with pytest.raises(ValidationError, match="requires 'defer'"):
            IdentityDecision(kind=IdentityDecisionKind.DEFER)

    def test_a_deferral_is_not_terminal(self):
        """It re-queues with a revisit clock; treating it as terminal would close a
        review nobody decided."""
        decision = IdentityDecision(
            kind=IdentityDecisionKind.DEFER,
            defer=DeferDetail(
                reason="need the producer's confirmation", revisit_after="2026-09-01"
            ),
        )
        assert decision.is_terminal is False

    @pytest.mark.parametrize(
        ("kind", "extra", "field"),
        [
            (
                IdentityDecisionKind.MERGE_INTO,
                {"merge_target_entity_id": "e-2", "target": NamedTarget(entity_id="e-1")},
                "target",
            ),
            (
                IdentityDecisionKind.NAME,
                {"target": NamedTarget(entity_id="e-1"), "merge_target_entity_id": "e-2"},
                "mergeTargetEntityId",
            ),
            (
                IdentityDecisionKind.REJECT_NOT_PERSON,
                {"defer": DeferDetail(reason="r", revisit_after="2026-09-01")},
                "defer",
            ),
            (
                IdentityDecisionKind.MERGE_INTO,
                {
                    "merge_target_entity_id": "e-2",
                    "negative_constraint": NegativeConstraint(entity_a="a", entity_b="b"),
                },
                "negativeConstraint",
            ),
        ],
    )
    def test_another_variants_fields_are_refused(self, kind, extra, field):
        """A decision carrying another variant's fields believes something untrue about
        what will happen — so it is a 400, not a silently ignored key."""
        with pytest.raises(ValidationError, match=field):
            IdentityDecision(kind=kind, **extra)


class TestDeferDetail:
    def test_a_deferral_without_a_clock_is_refused(self):
        """A review that quietly never comes back is indistinguishable from one nobody
        looked at."""
        with pytest.raises(ValidationError, match="revisitAfter"):
            DeferDetail(reason="later", revisit_after="")

    def test_a_deferral_without_a_reason_is_refused(self):
        with pytest.raises(ValidationError, match="requires a reason"):
            DeferDetail(reason="   ", revisit_after="2026-09-01")


class TestNegativeConstraint:
    def test_the_expiry_defaults_rather_than_being_refused(self):
        """The default IS the policy; making every caller compute +180d invites one of
        them to write "never"."""
        constraint = NegativeConstraint(entity_a="e-1", entity_b="e-2")
        assert constraint.expires_at
        assert constraint.scope is NegativeConstraintScope.TENANT

    def test_the_default_window_is_bounded(self):
        """A permanent tenant-wide "never match these two" suppresses future CORRECT
        matches after an appearance change — a silent recall loss nobody would attribute
        to a review taken months earlier."""
        assert NEGATIVE_CONSTRAINT_DEFAULT_TTL_DAYS == 180
        assert default_constraint_expiry() > ""

    def test_a_self_constraint_is_refused(self):
        with pytest.raises(ValidationError, match="itself"):
            NegativeConstraint(entity_a="e-1", entity_b="e-1")

    def test_a_missing_side_is_refused(self):
        with pytest.raises(ValidationError, match="two entity ids"):
            NegativeConstraint(entity_a="e-1", entity_b="  ")

    def test_a_caller_may_narrow_the_scope(self):
        constraint = NegativeConstraint(
            entity_a="e-1", entity_b="e-2", scope=NegativeConstraintScope.ASSET
        )
        assert constraint.scope is NegativeConstraintScope.ASSET


# ---------------------------------------------------------------------------
# Response projection
# ---------------------------------------------------------------------------


class TestTheResponseProjectsTheTypedPayload:
    """``GET /reviews/{id}`` must return ``purpose`` and the typed payload.

    The create route stored both and the domain model carried both, but ``ReviewResponse``
    declared neither — so the API returned a review whose ``purpose`` read as generic and
    whose ``identityNaming`` was absent, and the identity workspace had nothing to render.

    ``frontend/src/features/review/types/review.ts`` declares ``purpose`` and documents
    ``identityNaming`` as "present iff purpose === 'identity.naming'". That is the contract
    under test, camelCase inner keys included: the payload rides as an untyped dict, which
    the response model's alias generator does not reach inside.
    """

    def _response(self, **overrides):
        from domain.models import Review
        from service import review_to_response

        data = {
            "review_id": "rv-1",
            "tenant_id": "t-1",
            "title": "Who is this?",
            "type_id": "identity",
            "queue_id": "identity",
        }
        data.update(overrides)
        return review_to_response(Review(**data))

    def test_a_naming_review_reports_its_purpose(self):
        response = self._response(
            purpose=ReviewPurpose.IDENTITY_NAMING, identity_naming=_naming_payload()
        )
        assert response.purpose == "identity.naming"

    def test_the_naming_payload_is_present(self):
        response = self._response(
            purpose=ReviewPurpose.IDENTITY_NAMING, identity_naming=_naming_payload()
        )
        assert response.identity_naming

    def test_the_payloads_inner_keys_are_camel_case(self):
        """The UI reads `candidateRef` / `subjectOccurrences`; snake_case keys read as
        undefined and the workspace renders empty."""
        response = self._response(
            purpose=ReviewPurpose.IDENTITY_NAMING, identity_naming=_naming_payload()
        )
        keys = set(response.identity_naming)
        assert "candidateRef" in keys
        assert "subjectOccurrences" in keys
        assert not any("_" in key for key in keys), sorted(keys)

    def test_nested_keys_are_camel_case_too(self):
        """`candidateRef.clusterId` is what identifies the cluster being named."""
        response = self._response(
            purpose=ReviewPurpose.IDENTITY_NAMING, identity_naming=_naming_payload()
        )
        assert "clusterId" in response.identity_naming["candidateRef"]

    def test_keys_inside_a_list_are_camel_case_too(self):
        """`subjectOccurrences` is a LIST of dicts — the crop gallery itself. Converting
        only mappings would leave every occurrence's `track_id` / `time_start_ms` unread."""
        response = self._response(
            purpose=ReviewPurpose.IDENTITY_NAMING, identity_naming=_naming_payload()
        )
        occurrences = response.identity_naming["subjectOccurrences"]
        assert occurrences, response.identity_naming
        keys = set(occurrences[0])
        assert "trackId" in keys
        assert "timeStartMs" in keys
        assert not any("_" in key for key in keys), sorted(keys)

    def test_a_generic_review_carries_no_payload(self):
        response = self._response()
        assert response.purpose == "generic"
        assert response.identity_naming is None
        assert response.identity_merge is None

    def test_a_merge_review_reports_its_own_payload(self):
        response = self._response(
            purpose=ReviewPurpose.IDENTITY_MERGE,
            identity_merge=_merge_payload(),
            mode="comparison",
        )
        assert response.purpose == "identity.merge"
        assert response.identity_merge
        assert response.identity_naming is None

    def test_the_step_token_is_still_stripped(self):
        """The workflow's resume handle is not a reviewer's business. Projecting the
        payload must not have widened what else escapes."""
        response = self._response(
            purpose=ReviewPurpose.IDENTITY_NAMING,
            identity_naming=_naming_payload(),
            step_token="token-abc",
        )
        assert not hasattr(response, "step_token")
        assert "token-abc" not in response.model_dump_json()
