"""Typed identity-review contract.

The Review Service is a generic, media-aware review service and it is the right home
for identity review — but only most of it was already there. Verified against the code
before this module existed: decisions were generic (``approved / rejected /
partially_approved / changes_requested``) and there was nowhere to put candidate
identities, a selected target, a merge destination, or a negative constraint. So this
is genuinely new surface area, designed as first-class rather than bolted onto the
approve/reject vocabulary.

What is reused unchanged: queues, assignments, checklists, timeout policy,
``CreatedByType.WORKFLOW``, review-type configuration and the audit/history plane. That
is most of the service, which is why this is an extension and not a second one.

**The payload is self-contained, and that is the load-bearing decision.** It is
populated by COPYING from the ``candidate`` run artifact at review-creation time, and
the crops it references are published to the derived bucket first rather than
pointed at the execution prefix. A review can sit in a queue for weeks; the run that
produced it cannot be a dependency, and the 90-day runtime-data lifecycle would
otherwise silently empty the crop gallery of an unresolved review.
:class:`CandidateRef` is kept for provenance and audit — "this decision came from that
cluster in that run" — not as a pointer anything dereferences.

**Decisions are validated per kind.** Each variant's required fields ARE the contract,
so an under-specified decision is a 400 rather than a downstream surprise. There is
deliberately **no enrol-or-not choice**: an earlier draft had a ``name_and_enroll``
kind beside ``name``, and both it and its face-selection instruction are dropped. A
reviewer's decision is *who this is*; whether the platform stores a face vector for
them is a deployment property (``faces.enrollment_enabled``) and which crops it
uses is already answered by quality rank. Offering it per decision made a
governance question look like a checkbox on a triage screen.

"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import Field, field_validator, model_validator

from shared_utilities.models import InternalModel

__all__ = [
    "IDENTITY_KINDS",
    "PROPOSAL_DECISION_VERBS",
    "IdentityProposalDecision",
    "IdentityProposalEvidence",
    "IdentityProposalPayload",
    "IdentityProposalSubject",
    "ProposalDecision",
    "ProposalKind",
    "allowed_proposal_decisions",
    "MAX_OCCURRENCES_PER_REVIEW",
    "MAX_RANKED_MATCHES",
    "NEGATIVE_CONSTRAINT_DEFAULT_SCOPE",
    "NEGATIVE_CONSTRAINT_DEFAULT_TTL_DAYS",
    "Actor",
    "CandidateRef",
    "CelebrityVote",
    "DeferDetail",
    "IdentityDecision",
    "IdentityDecisionKind",
    "IdentityMergePayload",
    "IdentityNamingPayload",
    "MergeEvidence",
    "NamedTarget",
    "NegativeConstraint",
    "NegativeConstraintScope",
    "PrefillSuggestion",
    "ProposedBy",
    "RankedMatch",
    "ReviewPurpose",
    "SubjectOccurrence",
    "default_constraint_expiry",
    "is_identity_purpose",
]

#: Occurrences shown per review. A broadcast cluster can have dozens of tracks; a
#: reviewer looks at a handful. Capping the PAYLOAD rather than the display keeps the
#: review item inside DynamoDB's 400 KB limit, which a 200-occurrence cluster with
#: crops would otherwise breach — and a review that cannot be written is worse than one
#: showing twelve of forty occurrences.
MAX_OCCURRENCES_PER_REVIEW = 24

#: Ranked matches carried per naming review. The tail is evidence, not a proposal: a
#: reviewer benefits from seeing the runner-up and why it lost.
MAX_RANKED_MATCHES = 5

#: Defaults a keep-distinct outcome writes. Scoped and expiring BY DESIGN — a permanent
#: tenant-wide "never match these two" suppresses future *correct* matches after an
#: appearance change, which is a silent recall loss nobody would ever attribute to a
#: review decision taken months earlier.
NEGATIVE_CONSTRAINT_DEFAULT_TTL_DAYS = 180

#: The closed identity-kind vocabulary a naming decision may claim. MIRRORED from
#: ``entities.domain.identity.IDENTITY_KINDS`` rather than imported, because a service
#: does not import another service's domain — and enforced HERE as well so an invalid
#: kind is refused while the reviewer is still on the screen, not discovered by the
#: pipeline step that tries to mint with it.
#:
#: Both values are real identities: a face review names a PERSON. A character is a
#: separate entity type now, linked to the person who plays it with ``depicts``, so
#: there is no "this face is a character" decision to record.
IDENTITY_KINDS: frozenset[str] = frozenset(
    {
        "unknown_recurring_identity",
        "human_person",
    }
)


class ReviewPurpose(StrEnum):
    """What a review is FOR — the payload discriminator.

    ``GENERIC`` is the default so every review that existed before this contract keeps
    hydrating: it means "no typed payload", not "unknown".
    """

    GENERIC = "generic"
    IDENTITY_NAMING = "identity.naming"
    IDENTITY_MERGE = "identity.merge"
    #: One entities-domain identity proposal (person-faces): a voice, face, name or
    #: evidence question, applied by the entities domain after the decision.
    IDENTITY_PROPOSAL = "identity.proposal"


#: The purposes that require ``reviews.identity:decide`` on top of ``reviews:decide``.
#: A frozenset rather than a prefix test: a purpose is a closed vocabulary, and a
#: startswith("identity.") check would silently admit a future purpose nobody reviewed
#: for the extra capability.
IDENTITY_PURPOSES: frozenset[ReviewPurpose] = frozenset(
    {ReviewPurpose.IDENTITY_NAMING, ReviewPurpose.IDENTITY_MERGE, ReviewPurpose.IDENTITY_PROPOSAL}
)


def is_identity_purpose(purpose: str | ReviewPurpose) -> bool:
    """Whether *purpose* names an identity review.

    Tolerant of an unrecognised string — an unknown purpose is NOT an identity purpose,
    so the extra capability is required only where it is known to be needed and a
    corrupt row cannot lock a reviewer out of a generic review.
    """
    try:
        return ReviewPurpose(str(purpose)) in IDENTITY_PURPOSES
    except ValueError:
        return False


class NegativeConstraintScope(StrEnum):
    """How widely a keep-distinct decision applies."""

    ASSET = "asset"
    PRODUCTION = "production"
    TENANT = "tenant"


#: Default scope for a keep-distinct outcome. Tenant-wide because a reviewer saying
#: "these are different people" is a fact about the people, not about the asset they
#: happened to be looking at — but paired with an expiry, above, for the same reason.
NEGATIVE_CONSTRAINT_DEFAULT_SCOPE = NegativeConstraintScope.TENANT


def default_constraint_expiry(*, now: datetime | None = None) -> str:
    """ISO timestamp a keep-distinct constraint lapses at by default."""
    reference = now or datetime.now(UTC)
    return (reference + timedelta(days=NEGATIVE_CONSTRAINT_DEFAULT_TTL_DAYS)).isoformat()


# ---------------------------------------------------------------------------
# Payload parts
# ---------------------------------------------------------------------------


class CandidateRef(InternalModel):
    """Where this review came from — provenance, NOT a live dependency.

    Nothing dereferences ``artifact_uri``. The payload beside it is a copy, made at
    review-creation time, precisely so the review survives the run's artifact expiring.
    This exists to answer "which cluster in which run produced this decision"
    months later.
    """

    run_id: str
    cluster_id: str
    artifact_uri: str = ""


class SubjectOccurrence(InternalModel):
    """One appearance of the candidate: a time range plus its evidence frames.

    Flat rather than a composite extent: the track's time range plus its evidence
    frames. As review subjects these are a ``time_range`` extent for
    the track and ``region`` extents carrying ``frameTime`` for the frames — the shared
    ``Extent`` already says "this box at this time", so no composite machinery.
    """

    track_id: str
    time_start_ms: int = Field(ge=0)
    time_end_ms: int = Field(ge=0)
    #: Derived-bucket keys, NOT execution-prefix keys. A review outliving its run must
    #: still have its gallery.
    crop_keys: list[str] = Field(default_factory=list)
    frame_time_ms: int | None = None
    region: dict[str, float] | None = None
    quality_rank: int | None = None

    @model_validator(mode="after")
    def _validate_range(self) -> SubjectOccurrence:
        if self.time_end_ms < self.time_start_ms:
            raise ValueError("time_end_ms must be >= time_start_ms")
        return self


class CelebrityVote(InternalModel):
    """What public-figure naming proposed, and how strongly."""

    name: str
    score: float = Field(ge=0.0, le=100.0)
    datapoints: int = Field(default=0, ge=0)
    instant: bool = False


class RankedMatch(InternalModel):
    """One tenant-collection match, with the evidence needed to judge it.

    ``face_model_version`` and ``matched_face_id`` are required-in-spirit and carried
    always, because a similarity score is meaningless without the model that produced
    it and an audit needs the specific vector that matched.

    ``suppressed`` marks a pair under a live negative constraint. Suppressed matches
    come back **marked rather than omitted**, so a reviewer can see that a constraint
    fired instead of wondering why an obvious match is missing.
    """

    entity_id: str
    entity_name: str = ""
    similarity: float = Field(ge=0.0, le=100.0)
    face_model_version: str = ""
    matched_face_id: str = ""
    thumbnail_crop_key: str = ""
    suppressed: bool = False
    suppression_reason: str = ""


class PrefillSuggestion(InternalModel):
    """What auto-naming proposes, pre-filled into the review.

    A prefill is a suggestion the reviewer confirms or overrides — it never decides.
    In review-gated modes auto-naming above the vote threshold PRE-FILLS; it does not
    skip. ``verificationState`` records the difference either way, and
    ``human_confirmed`` is unreachable without a human.
    """

    #: ``celebrity_vote`` | ``collection_match``
    source: str
    name: str = ""
    entity_id: str = ""
    identity_kind: str = ""
    confidence: float | None = Field(default=None, ge=0.0, le=100.0)


class IdentityNamingPayload(InternalModel):
    """One candidate cluster, everything a reviewer needs to name it."""

    schema_version: int = 1
    candidate_ref: CandidateRef
    asset_id: str
    subject_occurrences: list[SubjectOccurrence] = Field(default_factory=list)
    celebrity_vote: CelebrityVote | None = None
    ranked_matches: list[RankedMatch] = Field(default_factory=list)
    prefill: PrefillSuggestion | None = None

    @model_validator(mode="after")
    def _validate_bounds(self) -> IdentityNamingPayload:
        if len(self.subject_occurrences) > MAX_OCCURRENCES_PER_REVIEW:
            raise ValueError(
                f"at most {MAX_OCCURRENCES_PER_REVIEW} occurrences per identity review "
                "— the payload has to fit a DynamoDB item, and a review that cannot be "
                "written is worse than one showing a subset"
            )
        if len(self.ranked_matches) > MAX_RANKED_MATCHES:
            raise ValueError(f"at most {MAX_RANKED_MATCHES} ranked matches per review")
        return self


class MergeEvidence(InternalModel):
    """Per-side occurrences and attached crops for a merge comparison."""

    left_occurrences: list[SubjectOccurrence] = Field(default_factory=list)
    right_occurrences: list[SubjectOccurrence] = Field(default_factory=list)
    left_face_crop_keys: list[str] = Field(default_factory=list)
    right_face_crop_keys: list[str] = Field(default_factory=list)
    similarity: float | None = Field(default=None, ge=0.0, le=100.0)
    face_model_version: str = ""


class ProposedBy(InternalModel):
    """Who or what proposed the merge.

    ``kind`` is ``suggestion_pipeline`` or ``user``. The async identity-resolution
    worker PROPOSES merges and does not perform them, so every merge a
    consumer sees downstream reacts to a completed, attributed write rather than to a
    worker's opinion — and this field is where that attribution starts.
    """

    kind: str
    actor_id: str = ""
    run_id: str = ""
    rationale: str = ""


class IdentityMergePayload(InternalModel):
    """Two identities, side by side. The first real consumer of comparison mode."""

    schema_version: int = 1
    left_entity_id: str
    right_entity_id: str
    evidence: MergeEvidence = Field(default_factory=MergeEvidence)
    proposed_by: ProposedBy | None = None

    @model_validator(mode="after")
    def _validate_distinct(self) -> IdentityMergePayload:
        if self.left_entity_id == self.right_entity_id:
            raise ValueError(
                "a merge review needs two DIFFERENT identities; merging an identity "
                "into itself is a no-op that would still consume a reviewer's time"
            )
        return self


# ---------------------------------------------------------------------------
# Decisions
# ---------------------------------------------------------------------------


class IdentityDecisionKind(StrEnum):
    """The four things a reviewer can conclude.

    Note what is absent: there is no ``name_and_enroll``. Whether a face vector is
    stored is a deployment property, not a per-decision one (see the module docstring).
    """

    NAME = "name"
    MERGE_INTO = "merge_into"
    REJECT_NOT_PERSON = "reject_not_person"
    DEFER = "defer"


class NamedTarget(InternalModel):
    """Who this is — EITHER an existing identity OR a new one, never both.

    Exactly-one-of rather than a precedence rule: "link to Jane Doe" and "create a
    person called Jane Doe" are different decisions with different consequences, and a
    silent winner between them is how a duplicate identity gets created by a reviewer
    who thought they were linking.
    """

    entity_id: str = ""
    name: str = ""
    identity_kind: str = ""

    @model_validator(mode="after")
    def _exactly_one_form(self) -> NamedTarget:
        existing = bool(self.entity_id.strip())
        fresh = bool(self.name.strip())
        if existing and fresh:
            raise ValueError(
                "provide either entityId (link to an existing identity) or name + "
                "identityKind (create a new one), never both"
            )
        if not existing and not fresh:
            raise ValueError(
                "a name decision needs a target: entityId for an existing identity, or "
                "name + identityKind for a new one"
            )
        if fresh and not self.identity_kind.strip():
            raise ValueError(
                "creating a new identity requires identityKind — the kind is what the "
                "relationship contracts constrain, and it cannot be inferred from a name"
            )
        # Checked here, when the decision is recorded, because the Entity Service is the
        # only other thing that checks the kind and by then the reviewer is gone: an
        # invalid kind would be accepted with HTTP 201 and the run would fail later on
        # `could not mint an identity (HTTP 400)`, leaving the reviewer's work
        # unrecoverable except by re-deciding. Decision and effect must not drift, and
        # that includes a decision that cannot become an effect.
        if fresh and self.identity_kind.strip() not in IDENTITY_KINDS:
            raise ValueError(
                f"identityKind {self.identity_kind!r} is not one of {sorted(IDENTITY_KINDS)}"
            )
        return self

    @property
    def is_new_identity(self) -> bool:
        return not self.entity_id.strip()


class NegativeConstraint(InternalModel):
    """A keep-distinct decision, scoped and expiring.

    Written by the review OUTCOME as a Review Service → Entity Service call, never as a
    node write: a node cannot write a row, and the constraint is durable state
    the Entity Service owns.
    """

    entity_a: str
    entity_b: str
    scope: NegativeConstraintScope = NEGATIVE_CONSTRAINT_DEFAULT_SCOPE
    expires_at: str = ""

    @model_validator(mode="after")
    def _validate(self) -> NegativeConstraint:
        if not self.entity_a.strip() or not self.entity_b.strip():
            raise ValueError("a negative constraint needs two entity ids")
        if self.entity_a == self.entity_b:
            raise ValueError(
                "a negative constraint between an identity and itself would suppress "
                "every future match to it"
            )
        if not self.expires_at:
            # Filled rather than refused: the default IS the policy, and making every
            # caller compute +180d invites one of them to write "never".
            self.expires_at = default_constraint_expiry()
        return self


class DeferDetail(InternalModel):
    """Put it back in the queue, with a reason and a clock.

    ``revisit_after`` is required. A deferral with no clock is a review that quietly
    never comes back, which is indistinguishable from one nobody looked at.
    """

    reason: str
    revisit_after: str

    @model_validator(mode="after")
    def _validate(self) -> DeferDetail:
        if not self.reason.strip():
            raise ValueError("a deferral requires a reason — it is the next reviewer's context")
        if not self.revisit_after.strip():
            raise ValueError(
                "a deferral requires revisitAfter; without a clock the review quietly "
                "never comes back, which looks exactly like one nobody looked at"
            )
        return self


class Actor(InternalModel):
    """Who decided. ``kind`` is ``user`` for every identity decision by construction."""

    kind: str = "user"
    id: str
    display_name: str = ""


class IdentityDecision(InternalModel):
    """A structured identity outcome, validated per kind.

    Each variant's required fields are the contract. An under-specified decision is a
    400 here rather than a surprise in the pipeline's post-review step — which is the
    same reasoning as the typed identity callback: decision and effect are never
    allowed to drift.
    """

    schema_version: int = 1
    kind: IdentityDecisionKind
    target: NamedTarget | None = None
    merge_target_entity_id: str | None = None
    negative_constraint: NegativeConstraint | None = None
    defer: DeferDetail | None = None
    decided_by: Actor | None = None
    rationale: str | None = None

    @model_validator(mode="after")
    def _validate_per_kind(self) -> IdentityDecision:
        # Required fields per variant. `reject_not_person` is deliberately absent: it
        # requires nothing. "This is not a person" (a poster, a reflection) carries no
        # keep-distinct implication, while "these two are different people" does — and
        # that is when a negative constraint is supplied, optionally.
        required = {
            IdentityDecisionKind.NAME: (
                self.target is not None,
                "kind=name requires 'target' (an existing entityId or a new name)",
            ),
            IdentityDecisionKind.MERGE_INTO: (
                bool((self.merge_target_entity_id or "").strip()),
                "kind=merge_into requires 'mergeTargetEntityId' — the surviving identity",
            ),
            IdentityDecisionKind.DEFER: (
                self.defer is not None,
                "kind=defer requires 'defer' with a reason and revisitAfter",
            ),
        }
        satisfied, message = required.get(self.kind, (True, ""))
        if not satisfied:
            raise ValueError(message)

        # Fields belonging to another variant are refused rather than ignored: a
        # decision carrying a mergeTargetEntityId under kind=name is a caller that
        # believes something untrue about what will happen.
        misplaced = []
        if self.kind != IdentityDecisionKind.NAME and self.target is not None:
            misplaced.append("target")
        if (
            self.kind != IdentityDecisionKind.MERGE_INTO
            and (self.merge_target_entity_id or "").strip()
        ):
            misplaced.append("mergeTargetEntityId")
        if self.kind != IdentityDecisionKind.DEFER and self.defer is not None:
            misplaced.append("defer")
        if (
            self.kind not in (IdentityDecisionKind.REJECT_NOT_PERSON, IdentityDecisionKind.NAME)
            and self.negative_constraint is not None
        ):
            misplaced.append("negativeConstraint")
        if misplaced:
            raise ValueError(
                f"kind={self.kind.value} does not take {', '.join(sorted(misplaced))}; "
                "a decision carrying another variant's fields believes something untrue "
                "about what will happen"
            )
        return self

    @property
    def is_terminal(self) -> bool:
        """Whether this decision resolves the review.

        A deferral does not: it re-queues with a revisit clock, and treating it as
        terminal would close a review nobody decided.
        """
        return self.kind != IdentityDecisionKind.DEFER


# ---------------------------------------------------------------------------
# identity.proposal (person-faces)
# ---------------------------------------------------------------------------


class ProposalKind(StrEnum):
    """The closed set of identity proposal kinds (requirements)."""

    VOICE_SAME_VOICE = "voice.same_voice"
    VOICE_NAME_CONFLICT = "voice.name_conflict"
    VOICE_MERGE_REFUSED = "voice.merge_refused"
    VOICE_BIND_CONFLICT = "voice.bind_conflict"
    VOICE_TAG_CONFLICT = "voice.voice_tag_conflict"
    FACE_MATCH = "face.match"
    FACE_SAME_FACE = "face.same_face"
    FACE_BIND_CONFLICT = "face.bind_conflict"
    FACE_NAME_CONFLICT = "face.name_conflict"
    FACE_VOICE_BIND = "face.voice_bind"
    NAME_VARIANT = "name.variant"
    EVIDENCE_CONFLICT = "evidence.conflict"


def proposal_group(kind: ProposalKind | str) -> str:
    """The family a kind belongs to: the part before the dot (``voice.same_voice`` -> ``voice``)."""
    value = kind.value if isinstance(kind, ProposalKind) else str(kind)
    return value.split(".", 1)[0]


#: The proposal families, in the order the kinds declare them (``voice``, ``face``,
#: ``name``, ``evidence``). A closed set, like the kinds it is derived from.
PROPOSAL_GROUPS: tuple[str, ...] = tuple(dict.fromkeys(proposal_group(k) for k in ProposalKind))


def proposal_kinds_in_group(group: str) -> list[str]:
    """Every kind of one family, in declaration order; empty for an unknown family."""
    return [k.value for k in ProposalKind if proposal_group(k) == group]


class ProposalDecision(StrEnum):
    """What a reviewer may conclude about a proposal; which ones apply depends on its kind."""

    MERGE = "merge"
    KEEP_DISTINCT = "keep_distinct"
    DISMISS = "dismiss"
    BIND_TO = "bind_to"
    CONFIRM = "confirm"
    REJECT = "reject"
    CHOOSE = "choose"


#: The generic verb each proposal decision travels with (the decision route checks they
#: agree, RV-048): an effect is an approval, a refusal or a dismissal is a rejection.
PROPOSAL_DECISION_VERBS: dict[ProposalDecision, str] = {
    ProposalDecision.MERGE: "approve",
    ProposalDecision.BIND_TO: "approve",
    ProposalDecision.CONFIRM: "approve",
    ProposalDecision.CHOOSE: "approve",
    ProposalDecision.KEEP_DISTINCT: "reject",
    ProposalDecision.REJECT: "reject",
    ProposalDecision.DISMISS: "reject",
}

#: Subjects and evidence entries an item carries.
MAX_PROPOSAL_SUBJECTS = 4
MAX_PROPOSAL_EVIDENCE = 24


class IdentityProposalSubject(InternalModel):
    """One side of a proposal: a person, a voice cluster or a face cluster."""

    role: str = Field(min_length=1, max_length=32)
    entity_id: str | None = None
    cluster_id: str | None = None
    name: str | None = None
    hour_asset_id: str | None = None
    hour_speaker_id: str | None = None
    hour_face_id: str | None = None

    @property
    def is_cluster(self) -> bool:
        return bool(self.cluster_id)


class IdentityProposalEvidence(InternalModel):
    """Where the evidence is: an asset, a time, a crop (Derived bucket), a short text."""

    asset_id: str | None = None
    time_ms: int | None = Field(default=None, ge=0)
    crop_key: str | None = None
    text: str | None = None


def _side(subjects: list[IdentityProposalSubject], role: str) -> IdentityProposalSubject | None:
    return next((s for s in subjects if s.role == role), None)


def allowed_proposal_decisions(
    kind: ProposalKind | str, subjects: list[IdentityProposalSubject]
) -> list[ProposalDecision]:
    """The decisions a proposal's row shape allows.

    Computed from the same rule at item creation (``allowed_decisions``) and at decision
    time (:class:`IdentityProposalDecision` validation), so the screen never offers a
    decision the route refuses. For example a ``voice.bind_conflict`` offers no ``merge``
    (the two clusters are bound to different people), and ``keep_distinct`` only when its
    second side is a cluster.
    """
    kind = ProposalKind(str(kind))
    a, b = _side(subjects, "a"), _side(subjects, "b")
    both_clusters = bool(a and b and a.is_cluster and b.is_cluster)
    second_cluster = bool(b and b.is_cluster)
    pd = ProposalDecision
    if kind in (ProposalKind.VOICE_SAME_VOICE, ProposalKind.VOICE_MERGE_REFUSED):
        return [pd.MERGE, pd.KEEP_DISTINCT, pd.DISMISS] if both_clusters else [pd.DISMISS]
    if kind == ProposalKind.VOICE_NAME_CONFLICT:
        return [pd.BIND_TO, pd.DISMISS]
    if kind in (
        ProposalKind.VOICE_BIND_CONFLICT,
        ProposalKind.FACE_BIND_CONFLICT,
        ProposalKind.FACE_NAME_CONFLICT,
    ):
        decisions = [pd.BIND_TO]
        if second_cluster:
            decisions.append(pd.KEEP_DISTINCT)
        return [*decisions, pd.DISMISS]
    if kind == ProposalKind.VOICE_TAG_CONFLICT:
        return [pd.CHOOSE, pd.KEEP_DISTINCT, pd.DISMISS]
    if kind == ProposalKind.FACE_MATCH:
        return [pd.CONFIRM, pd.BIND_TO, pd.REJECT, pd.DISMISS]
    if kind == ProposalKind.FACE_SAME_FACE:
        return [pd.MERGE, pd.KEEP_DISTINCT, pd.DISMISS] if both_clusters else [pd.DISMISS]
    if kind == ProposalKind.FACE_VOICE_BIND:
        return [pd.CONFIRM, pd.REJECT, pd.DISMISS]
    if kind == ProposalKind.NAME_VARIANT:
        return [pd.MERGE, pd.KEEP_DISTINCT, pd.DISMISS]
    return [pd.CHOOSE, pd.DISMISS]  # evidence.conflict


def _plain_numbers(value: Any) -> Any:
    """``value`` with every ``Decimal`` turned into an ``int`` (integral) or ``float``."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _plain_numbers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain_numbers(v) for v in value]
    return value


class IdentityProposalPayload(InternalModel):
    """The review item of one identity proposal (person-faces).

    Copied from ``IdentityProposalOpened`` at creation; the entities proposal row stays
    the domain record. ``outcome`` is filled when the proposal closes elsewhere, and
    ``apply_error`` when the entities domain could not apply the decision.
    """

    schema_version: int = 1
    proposal_id: str = Field(min_length=1, max_length=200)
    proposal_kind: ProposalKind
    subjects: list[IdentityProposalSubject] = Field(default_factory=list)
    score: float | None = Field(default=None, ge=0.0, le=100.0)
    evidence: list[IdentityProposalEvidence] = Field(default_factory=list)
    context: dict = Field(default_factory=dict)
    allowed_decisions: list[ProposalDecision] = Field(default_factory=list)
    outcome: str | None = None
    apply_error: str | None = None
    #: The review this one replaced after an apply failure, when it is a retry item.
    retry_of: str | None = None

    @field_validator("context", mode="before")
    @classmethod
    def _numbers_not_decimals(cls, value: Any) -> Any:
        """A stored item reads back with ``Decimal`` numbers, and ``context`` is untyped,
        so they would survive validation and be dumped as STRINGS in JSON mode. A retry
        item copied from a stored review then held ``agreement_rev`` as ``"1"``, and the
        refresh's ``agreement_rev < :rev`` condition compared a string with a number."""
        return _plain_numbers(value)

    @model_validator(mode="after")
    def _validate_bounds(self) -> IdentityProposalPayload:
        if len(self.subjects) > MAX_PROPOSAL_SUBJECTS:
            raise ValueError(f"at most {MAX_PROPOSAL_SUBJECTS} subjects per proposal")
        if len(self.evidence) > MAX_PROPOSAL_EVIDENCE:
            raise ValueError(f"at most {MAX_PROPOSAL_EVIDENCE} evidence entries per proposal")
        # Always derived, never taken from a stored or supplied list, so the offered
        # decisions are exactly the ones check_against accepts.
        self.allowed_decisions = allowed_proposal_decisions(self.proposal_kind, self.subjects)
        return self

    def entity_ids(self) -> set[str]:
        return {s.entity_id for s in self.subjects if s.entity_id}


class IdentityProposalDecision(InternalModel):
    """A reviewer's decision on an ``identity.proposal`` item, validated per kind.

    ``survivor_id`` names the surviving person of a ``name.variant`` merge (one of the two);
    ``target_entity_id`` the person of a ``bind_to``; ``chosen_entity_id`` the listed person a
    ``choose`` picks. Anything else is refused, so the entities domain never has to guess.

    Carries the attribute names the decision route reads off every identity decision
    (``defer``, ``negative_constraint``, ``is_terminal``) so the shared path needs no
    special case beyond the verb check.
    """

    schema_version: int = 1
    decision: ProposalDecision
    survivor_id: str | None = None
    target_entity_id: str | None = None
    chosen_entity_id: str | None = None
    rationale: str | None = Field(default=None, max_length=2000)

    #: Shared-path attributes (never set on a proposal decision).
    defer: None = None
    negative_constraint: None = None

    @property
    def is_terminal(self) -> bool:
        return True

    @property
    def verb(self) -> str:
        return PROPOSAL_DECISION_VERBS[self.decision]

    def check_against(self, payload: IdentityProposalPayload) -> None:
        """Raise ``ValueError`` when the item's row shape does not allow this decision."""
        allowed = allowed_proposal_decisions(payload.proposal_kind, payload.subjects)
        if self.decision not in allowed:
            raise ValueError(
                f"decision {self.decision.value!r} is not allowed on a "
                f"{payload.proposal_kind.value!r} proposal of this shape (allowed: "
                f"{', '.join(d.value for d in allowed)})"
            )
        persons = payload.entity_ids()
        pd = ProposalDecision
        if self.decision == pd.MERGE and payload.proposal_kind == ProposalKind.NAME_VARIANT:
            if not self.survivor_id or self.survivor_id not in persons:
                raise ValueError("a name.variant merge needs survivorId, one of the two persons")
        elif self.survivor_id:
            raise ValueError("survivorId is only taken by a name.variant merge")
        if self.decision == pd.BIND_TO:
            if not (self.target_entity_id or "").strip():
                raise ValueError("bind_to needs targetEntityId, the person to bind to")
        elif self.target_entity_id:
            raise ValueError("targetEntityId is only taken by bind_to")
        if self.decision == pd.CHOOSE:
            if not self.chosen_entity_id or self.chosen_entity_id not in persons:
                raise ValueError("choose needs chosenEntityId, one of the listed persons")
        elif self.chosen_entity_id:
            raise ValueError("chosenEntityId is only taken by choose")
