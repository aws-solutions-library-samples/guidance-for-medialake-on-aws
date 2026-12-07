/**
 * Pure logic for identity reviews.
 *
 * Kept out of the components for the usual reason and one specific one: the per-kind
 * required-field rules are the same rules the API enforces, and asserting they agree is
 * worth doing without mounting a workspace. A form that let an under-specified decision
 * through would turn a clear 400 into a submit button that silently does nothing.
 */

import type {
  IdentityDecision,
  IdentityDecisionKind,
  IdentityMergePayload,
  IdentityNamingPayload,
  IdentityProposalDecisionInput,
  IdentityProposalDecisionVerb,
  IdentityProposalKind,
  IdentityProposalPayload,
  IdentityProposalSubject,
  Review,
  ReviewPurpose,
  SubjectOccurrence,
} from '../types/review';

/** Purposes that carry a typed payload and unlock the identity surfaces. */
export const IDENTITY_PURPOSES: readonly ReviewPurpose[] = ['identity.naming', 'identity.merge'];

/**
 * Whether a review is an identity review.
 *
 * A closed set, not a `startsWith('identity.')` test. A prefix check would silently admit a
 * future purpose nobody has built panels or a decision form for, and it would render that
 * purpose's review with the wrong surface rather than the generic one.
 */
export function isIdentityReview(review: Pick<Review, 'purpose'>): boolean {
  const purpose = review.purpose ?? 'generic';
  return IDENTITY_PURPOSES.includes(purpose);
}

/** The naming payload, or null — including for a merge review, which has a different one. */
export function namingPayload(review: Review): IdentityNamingPayload | null {
  return review.purpose === 'identity.naming' ? (review.identityNaming ?? null) : null;
}

/** The merge payload, or null. */
export function mergePayload(review: Review): IdentityMergePayload | null {
  return review.purpose === 'identity.merge' ? (review.identityMerge ?? null) : null;
}

/**
 * The decision kinds a reviewer may choose, per purpose.
 *
 * A naming review cannot be resolved with `merge_into` and a merge review cannot be
 * resolved by naming: the payload does not carry what the other kind needs, so offering it
 * would be offering a decision the API will refuse. `defer` is available on both, because
 * "I cannot tell yet" is always a legitimate answer and is the one kind that does not
 * finalize.
 */
export function allowedDecisionKinds(
  purpose: ReviewPurpose | null | undefined
): IdentityDecisionKind[] {
  if (purpose === 'identity.naming') return ['name', 'reject_not_person', 'defer'];
  if (purpose === 'identity.merge') return ['merge_into', 'reject_not_person', 'defer'];
  return [];
}

/**
 * Why this decision cannot be submitted yet, or null when it can.
 *
 * Mirrors the API's per-kind required-field dispatch. Returns a message KEY rather than a
 * message, so the caller translates — and so a test can assert which rule fired instead of
 * matching English.
 */
export function decisionBlocker(decision: IdentityDecision): string | null {
  switch (decision.kind) {
    case 'name': {
      const target = decision.target ?? {};
      const hasExisting = Boolean(target.entityId);
      const hasNew = Boolean(target.name);
      // Exactly one. Both is ambiguous about whether to create a person; neither says
      // nothing at all, and the API refuses both.
      if (hasExisting && hasNew) return 'IDENTITY.DECISION.ERROR_TARGET_BOTH';
      if (!hasExisting && !hasNew) return 'IDENTITY.DECISION.ERROR_TARGET_MISSING';
      if (hasNew && !target.identityKind) return 'IDENTITY.DECISION.ERROR_KIND_MISSING';
      return null;
    }
    case 'merge_into':
      if (!decision.mergeTargetEntityId) return 'IDENTITY.DECISION.ERROR_MERGE_TARGET_MISSING';
      return null;
    case 'reject_not_person':
      // Requires nothing, matching the API. Two different decisions share this kind and
      // only one of them suppresses anything: on a MERGE review it means "these two are
      // different people", and the server derives the pair from the review itself; on a
      // NAMING review it means "this is not a person" — a poster, a reflection, a face on
      // a passing screen — which has no second party to be distinct from. An earlier
      // version of this form demanded an entity id here, which made the poster case
      // impossible to record.
      return null;
    case 'defer':
      if (!decision.defer?.reason) return 'IDENTITY.DECISION.ERROR_DEFER_REASON_MISSING';
      return null;
    default:
      return 'IDENTITY.DECISION.ERROR_KIND_UNKNOWN';
  }
}

/**
 * Strip the fields that do not belong to the chosen kind.
 *
 * The API refuses a misplaced field rather than ignoring it, and a form that keeps state for
 * every kind will accumulate them as the reviewer changes their mind. Pruning at submit time
 * means switching kinds cannot produce a request the API rejects for a reason the reviewer
 * cannot see.
 */
export function pruneDecision(decision: IdentityDecision): IdentityDecision {
  const base: IdentityDecision = { kind: decision.kind };
  if (decision.rationale?.trim()) base.rationale = decision.rationale.trim();
  switch (decision.kind) {
    case 'name':
      if (decision.target) base.target = decision.target;
      break;
    case 'merge_into':
      if (decision.mergeTargetEntityId) base.mergeTargetEntityId = decision.mergeTargetEntityId;
      break;
    case 'reject_not_person':
      // Normally absent: on a merge review the server derives the suppressed pair from the
      // two identities under comparison, and on a naming review there is no pair. Carried
      // only when a caller genuinely means a different pair than the review's own.
      if (decision.negativeConstraint) base.negativeConstraint = decision.negativeConstraint;
      break;
    case 'defer':
      if (decision.defer) base.defer = decision.defer;
      break;
  }
  return base;
}

/**
 * The generic verb that travels with an identity decision.
 *
 * The two are not redundant. Queues, SLA and history are built on the generic verb, so it
 * still has to say whether the review was resolved; the identity decision says what was
 * decided about the person. `defer` maps to `request_changes` because it is the only
 * non-terminal verb the API has — a deferral must not finalize the review, and mapping it to
 * `approve` would close a review nobody has answered.
 */
export function verbForKind(kind: IdentityDecisionKind): 'approve' | 'reject' | 'request_changes' {
  if (kind === 'defer') return 'request_changes';
  if (kind === 'reject_not_person') return 'reject';
  return 'approve';
}

/**
 * The occurrence a reviewer should be shown first.
 *
 * Quality rank ascending, because rank 1 is the best crop — the frontal, well-lit frame the
 * quality ranking put first. Showing an arbitrary occurrence would ask somebody to identify a
 * person from a profile shot when a better frame was available.
 */
export function bestOccurrence(
  occurrences: readonly SubjectOccurrence[]
): SubjectOccurrence | null {
  if (occurrences.length === 0) return null;
  const ranked = [...occurrences].sort(
    (a, b) =>
      (a.qualityRank ?? Number.MAX_SAFE_INTEGER) - (b.qualityRank ?? Number.MAX_SAFE_INTEGER)
  );
  return ranked[0] ?? null;
}

/**
 * The time to seek to for an occurrence, in milliseconds, or null if it has none.
 *
 * A region's `frameTimeMs` wins over the track's start: the region IS the evidence frame,
 * and seeking to the track start would show the moment the person entered rather than the
 * moment the crop was taken.
 */
export function seekTargetMs(occurrence: SubjectOccurrence): number | null {
  const { anchor } = occurrence;
  if (anchor.frameTimeMs != null) return anchor.frameTimeMs;
  if (anchor.timeStartMs != null) return anchor.timeStartMs;
  return null;
}

/**
 * Matches in the order a reviewer should consider them: best similarity first, suppressed
 * last.
 *
 * Suppressed matches stay in the list — omitting them leaves a reviewer wondering why an
 * obvious match is missing, and liable to recreate a pairing somebody already rejected — but
 * they sort below every live one, because they are context rather than candidates.
 */
export function rankMatches<T extends { similarity: number; suppressed?: boolean }>(
  matches: readonly T[]
): T[] {
  return [...matches].sort((a, b) => {
    const suppression = Number(Boolean(a.suppressed)) - Number(Boolean(b.suppressed));
    if (suppression !== 0) return suppression;
    return b.similarity - a.similarity;
  });
}

// ---------------------------------------------------------------------------
// identity.proposal
// ---------------------------------------------------------------------------

/** Every proposal kind, in the order the queue's kind filter lists them. */
export const PROPOSAL_KINDS: readonly IdentityProposalKind[] = [
  'voice.same_voice',
  'voice.name_conflict',
  'voice.merge_refused',
  'voice.bind_conflict',
  'voice.voice_tag_conflict',
  'face.match',
  'face.same_face',
  'face.bind_conflict',
  'face.name_conflict',
  'face.voice_bind',
  'name.variant',
  'evidence.conflict',
];

/** The proposal payload, or null on any other purpose. */
export function proposalPayload(review: Review): IdentityProposalPayload | null {
  return review.purpose === 'identity.proposal' ? (review.identityProposal ?? null) : null;
}

/** `review` namespace key of a kind's label: `voice.same_voice` → `IDENTITY_QUEUE.KIND.VOICE_SAME_VOICE`. */
export function proposalKindLabelKey(kind: IdentityProposalKind): string {
  const suffix = kind
    .replace('voice.voice_tag_conflict', 'voice.tag_conflict')
    .replace('.', '_')
    .toUpperCase();
  return `IDENTITY_QUEUE.KIND.${suffix}`;
}

/** `review` namespace key of a decision's label. */
export function proposalDecisionLabelKey(decision: IdentityProposalDecisionVerb): string {
  return `IDENTITY_QUEUE.DECISION.${decision.toUpperCase()}`;
}

/**
 * The generic verb that travels with a proposal decision (the API checks they agree): an
 * effect is an approval; a refusal or a dismissal is a rejection.
 */
export function verbForProposalDecision(
  decision: IdentityProposalDecisionVerb
): 'approve' | 'reject' {
  return decision === 'keep_distinct' || decision === 'reject' || decision === 'dismiss'
    ? 'reject'
    : 'approve';
}

/** The persons a proposal lists (the only valid `choose` and `survivorId` values). */
export function proposalPersons(payload: IdentityProposalPayload): IdentityProposalSubject[] {
  return payload.subjects.filter((subject) => Boolean(subject.entityId));
}

/**
 * Why this proposal decision cannot be submitted yet (a `review` key), or null.
 *
 * Mirrors the server's per-kind rule: the decision must be one the item offers, a
 * `name.variant` merge names one of the two persons as survivor, `bind_to` names a person,
 * and `choose` picks one of the listed persons.
 */
export function proposalDecisionBlocker(
  payload: IdentityProposalPayload,
  input: IdentityProposalDecisionInput
): string | null {
  if (!payload.allowedDecisions.includes(input.decision)) return 'IDENTITY_QUEUE.ERROR_NOT_ALLOWED';
  const persons = new Set(proposalPersons(payload).map((s) => s.entityId));
  if (input.decision === 'merge' && payload.proposalKind === 'name.variant') {
    if (!input.survivorId || !persons.has(input.survivorId)) return 'IDENTITY_QUEUE.ERROR_SURVIVOR';
  }
  if (input.decision === 'bind_to' && !input.targetEntityId?.trim()) {
    return 'IDENTITY_QUEUE.ERROR_TARGET';
  }
  if (
    input.decision === 'choose' &&
    (!input.chosenEntityId || !persons.has(input.chosenEntityId))
  ) {
    return 'IDENTITY_QUEUE.ERROR_CHOICE';
  }
  return null;
}

/** Only the fields the chosen decision takes (the API refuses a misplaced one). */
export function pruneProposalDecision(
  input: IdentityProposalDecisionInput
): IdentityProposalDecisionInput {
  const out: IdentityProposalDecisionInput = { decision: input.decision };
  if (input.decision === 'merge' && input.survivorId) out.survivorId = input.survivorId;
  if (input.decision === 'bind_to' && input.targetEntityId) {
    out.targetEntityId = input.targetEntityId.trim();
  }
  if (input.decision === 'choose' && input.chosenEntityId)
    out.chosenEntityId = input.chosenEntityId;
  if (input.rationale?.trim()) out.rationale = input.rationale.trim();
  return out;
}

/** The number in a `vs_12` / `fc_3` cluster id, for the "Speaker 12" / "Face 3" labels. */
export function clusterNumber(clusterId: string | null | undefined): string | null {
  const match = /^(?:vs|fc)_(\d+)$/.exec(clusterId ?? '');
  return match ? (match[1] ?? null) : null;
}
