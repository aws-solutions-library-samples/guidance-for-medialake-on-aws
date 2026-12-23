/**
 * Review Feature Types
 *
 * Domain types for the content-review workflow, regenerated from the
 * canonical review enums and the backend API response models
 * (`backend/src/reviews/api/models.py`). The wire is camelCase (platform
 * envelope), so these mirror it 1:1.
 */

import type { BaseEntity } from '@/shared/api';
import type { UserDirectory } from '@/shared/hooks/useUserLabels';

// Canonical enums

/** Review lifecycle status. `partially_approved` is the mixed aggregate. */
export type ReviewStatus =
  | 'pending'
  | 'in_progress'
  | 'approved'
  | 'rejected'
  | 'partially_approved'
  | 'changes_requested'
  | 'timed_out'
  | 'cancelled';

/** Review priority (`urgent` is most urgent, sorts first). */
export type ReviewPriority = 'urgent' | 'high' | 'normal' | 'low';

/** Decision verbs accepted by the P1 API. */
export type ReviewDecision = 'approve' | 'reject' | 'request_changes';

/** Per-subject decision state (one row per subject). */
export type SubjectDecision = 'undecided' | 'approved' | 'rejected';

/** Structural shape of a review. Only `single` ships today. */
export type ReviewMode = 'single' | 'comparison' | 'batch';

/** How a review is assigned. */

/** Creator attribution type. */
export type CreatedByType = 'user' | 'workflow' | 'agent' | 'system';

/** Segment/annotation anchor kinds. */
export type AnchorKind = 'TIME_RANGE' | 'PAGE_RANGE' | 'REGION';

import type { AssetSegmentRef, Extent, MetadataSelection, Provenance } from '@/shared/types/ref';

// Identity reviews

/**
 * What a review is *for*.
 *
 * `generic` is every review that predates the identity contract and every review that has
 * no typed payload — it means "no typed payload", not "unknown". Identity purposes carry a
 * payload and unlock the identity panels and the structured decision form; a generic review
 * renders exactly as it always did.
 */
export type ReviewPurpose = 'generic' | 'identity.naming' | 'identity.merge' | 'identity.proposal';

// Identity proposals: one entities-domain question per review item.

/** The closed set of identity proposal kinds. */
export type IdentityProposalKind =
  | 'voice.same_voice'
  | 'voice.name_conflict'
  | 'voice.merge_refused'
  | 'voice.bind_conflict'
  | 'voice.voice_tag_conflict'
  | 'face.match'
  | 'face.same_face'
  | 'face.bind_conflict'
  | 'face.name_conflict'
  | 'face.voice_bind'
  | 'name.variant'
  | 'evidence.conflict';

/** A family of kinds: the part of a kind before the dot. */
export type IdentityProposalGroup = 'voice' | 'face' | 'name' | 'evidence';

/** How many questions each family holds (`meta.proposalGroups` of the identity list). */
export type IdentityProposalGroupCounts = Partial<Record<IdentityProposalGroup, number>>;

/** What a reviewer may conclude; which apply depends on the item's kind and row shape. */
export type IdentityProposalDecisionVerb =
  'merge' | 'keep_distinct' | 'dismiss' | 'bind_to' | 'confirm' | 'reject' | 'choose';

/** One side of a proposal: a person, a voice cluster (`vs_`) or a face cluster (`fc_`). */
export interface IdentityProposalSubject {
  role: string;
  entityId?: string | null;
  clusterId?: string | null;
  name?: string | null;
  hourAssetId?: string | null;
  hourSpeakerId?: string | null;
  hourFaceId?: string | null;
}

/** Where the evidence is: an asset, a time, a crop in the Derived bucket, a short text. */
export interface IdentityProposalEvidence {
  assetId?: string | null;
  timeMs?: number | null;
  cropKey?: string | null;
  text?: string | null;
}

/** The `identity.proposal` payload. `allowedDecisions` is computed by the server. */
export interface IdentityProposalPayload {
  schemaVersion?: number;
  proposalId: string;
  proposalKind: IdentityProposalKind;
  subjects: IdentityProposalSubject[];
  score?: number | null;
  evidence: IdentityProposalEvidence[];
  context?: Record<string, unknown>;
  allowedDecisions: IdentityProposalDecisionVerb[];
  /** Set when the proposal closed elsewhere (`decided_elsewhere`, `purged`, …). */
  outcome?: string | null;
  /** Set when the entities domain could not apply the decision. */
  applyError?: string | null;
  /** The review this one retries after an apply failure. */
  retryOf?: string | null;
}

/** The `identityDecision` body of a decision on an `identity.proposal` review. */
export interface IdentityProposalDecisionInput {
  decision: IdentityProposalDecisionVerb;
  /** A `name.variant` merge: the surviving person (one of the two). */
  survivorId?: string | null;
  /** `bind_to`: the person the cluster belongs to. */
  targetEntityId?: string | null;
  /** `choose`: one of the listed persons. */
  chosenEntityId?: string | null;
  rationale?: string | null;
}

/**
 * Filters of the identity queue
 * (`GET reviews?type=identity&status=…&proposalGroup=…&proposalKind=…`).
 */
export interface IdentityProposalFilters {
  type: 'identity';
  /** One status, or several joined by commas (`approved,rejected,cancelled`). */
  status?: string | null;
  /** The caller's open reviews (`me`), or the open reviews nobody holds. */
  assignee?: Exclude<FilterAssignee, 'any'> | null;
  /** One family of kinds (`voice`); a kind narrows it further. */
  proposalGroup?: IdentityProposalGroup | null;
  proposalKind?: IdentityProposalKind | null;
  /** Free text over the review titles (which carry the sides' names). */
  q?: string | null;
}

/** Provenance of the candidate a naming review came from — audit, not a live pointer. */
export interface CandidateRef {
  runId: string;
  clusterId: string;
  artifactUri?: string;
}

/**
 * One piece of evidence that this person is on screen: a track, plus the frames that show
 * it.
 *
 * The `TIME_RANGE` anchor is the track; the `REGION` anchors (each with `frameTimeMs`) are
 * the evidence frames. Selecting one seeks the existing player to its moment and draws its
 * box through the existing overlay — no new player, no second overlay engine.
 */
export interface SubjectOccurrence {
  occurrenceId: string;
  anchor: SegmentAnchor;
  /** Derived-bucket key of the crop. Signed at render time; may have expired. */
  cropKey?: string;
  trackId?: string;
  qualityRank?: number;
}

/** The celebrity plurality vote, when one decided. */
export interface CelebrityVote {
  name: string;
  score: number;
  datapoints: number;
  instant?: boolean;
}

/**
 * One ranked match against the tenant's face collection.
 *
 * A suppressed match is **marked, not omitted**. A reviewer who cannot see that a
 * keep-distinct constraint fired is left wondering why an obvious match is missing, and
 * would plausibly recreate the very pairing somebody already rejected.
 */
export interface RankedMatch {
  entityId: string;
  name?: string;
  similarity: number;
  faceModelVersion?: string;
  cropKey?: string;
  suppressed?: boolean;
  suppressionReason?: string;
}

/** What auto-naming proposes. It pre-fills the form; it never skips the review. */
export interface PrefillSuggestion {
  name?: string;
  entityId?: string;
  identityKind?: string;
  source?: string;
  confidence?: number;
}

/** The typed payload of an `identity.naming` review — self-contained by design. */
export interface IdentityNamingPayload {
  schemaVersion: number;
  candidateRef: CandidateRef;
  assetId: string;
  subjectOccurrences: SubjectOccurrence[];
  celebrityVote?: CelebrityVote | null;
  rankedMatches: RankedMatch[];
  prefill?: PrefillSuggestion | null;
}

/** Per-side evidence in a merge review. */
export interface MergeEvidenceSide {
  entityId: string;
  name?: string;
  occurrences: SubjectOccurrence[];
  attachedCropKeys?: string[];
  assetCount?: number;
  totalScreenTimeMs?: number;
}

/** The typed payload of an `identity.merge` review — two identities, side by side. */
export interface IdentityMergePayload {
  schemaVersion: number;
  leftEntityId: string;
  rightEntityId: string;
  evidence: {
    left: MergeEvidenceSide;
    right: MergeEvidenceSide;
  };
  proposedBy?: {
    kind?: string;
    reference?: string;
  } | null;
}

/**
 * The four things a reviewer can decide about an identity.
 *
 * There is deliberately no enrol-or-not choice. A reviewer's decision is *who this is*;
 * whether the platform stores a face vector for them is a deployment property
 * (`faces.enrollment_enabled`), and which crops it uses is answered by quality rank. An
 * earlier draft had a `name_and_enroll` kind, which made a governance question look like a
 * checkbox on a triage screen.
 */
export type IdentityDecisionKind = 'name' | 'merge_into' | 'reject_not_person' | 'defer';

/**
 * Who the reviewer says this is — **exactly one** of an existing identity or a new one.
 *
 * Both would be ambiguous about whether to create; neither says nothing. The API enforces
 * the same rule, so the form refusing it early is a courtesy rather than the guarantee.
 */
export interface NamedTarget {
  entityId?: string;
  name?: string;
  identityKind?: string;
}

/**
 * A keep-distinct decision: "these two are not the same person."
 *
 * Scoped and expiring by design. A permanent tenant-wide suppression would keep blocking
 * *correct* matches after somebody's appearance changes, so the default a keep-distinct
 * outcome writes is tenant scope with a 180-day expiry — filled in by the API, not here.
 */
/**
 * A keep-distinct suppression, as the API models it.
 *
 * The two endpoints are named explicitly because the constraint is symmetric and the
 * server stores it in both directions. The decision form never asks for them: on a merge
 * review the pair is exactly the two identities on screen, so the server derives it —
 * asking would make somebody retype what they are looking at, and give them a way to get
 * it wrong.
 */
export interface NegativeConstraint {
  entityA: string;
  entityB: string;
  scope?: string;
  expiresAt?: string;
}

/** Deferral detail: why, and when to ask again. */
export interface DeferDetail {
  reason?: string;
  revisitAfter?: string;
}

/**
 * A structured identity decision, validated per kind.
 *
 * Each variant's required fields ARE the contract: an under-specified decision is a 400
 * rather than a downstream surprise, and a field belonging to another kind is refused
 * rather than ignored.
 */
export interface IdentityDecision {
  schemaVersion?: number;
  kind: IdentityDecisionKind;
  /** `name` only. */
  target?: NamedTarget | null;
  /** `merge_into` only. */
  mergeTargetEntityId?: string | null;
  /**
   * `reject_not_person` (and `name`) only, and normally ABSENT.
   *
   * On a merge review the server derives the pair from the two identities under
   * comparison. Set this only to suppress a pair the review is not itself about.
   */
  negativeConstraint?: NegativeConstraint | null;
  /** `defer` only. */
  defer?: DeferDetail | null;
  rationale?: string | null;
}

// Segment / asset sub-models

/** Normalized 0–1 rectangle (RV-2). */
export interface RegionBox {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface SegmentAnchor {
  kind: AnchorKind;
  timeStartMs?: number | null;
  timeEndMs?: number | null;
  pageStart?: number | null;
  pageEnd?: number | null;
  region?: RegionBox | null;
  /**
   * The moment a `REGION` belongs to, in milliseconds.
   *
   * `REGION` on its own cannot say *when* a box was drawn, which is exactly what an
   * identity occurrence needs: "this face, in this part of the frame, at this second". The
   * alternative was a composite anchor; stamping the time onto the region instead mirrors
   * what the annotation model already does for video regions and keeps anchors flat.
   *
   * Only meaningful on `REGION`. The API refuses it on the other kinds rather than
   * ignoring it — a caller sending it on a `TIME_RANGE` has confused the track with one of
   * its frames, and dropping it silently would put the evidence on the wrong moment.
   */
  frameTimeMs?: number | null;
}

/**
 * A review subject: an asset segment named by a platform ref — the
 * owning asset plus a shared `Extent` — with a label, the lane rows it was picked from,
 * and the lane versions pinned when it was picked. Its identity is `refKey(ref)`.
 */
export interface ReviewSubject {
  ref: AssetSegmentRef;
  label: string;
  provenance?: Provenance[];
  metadata?: MetadataSelection | null;
}

export interface ReviewAsset {
  assetId: string;
  role: string;
  type?: string | null;
  subjects: ReviewSubject[];
}

/** One subject's decision (its own `SUBJECT#` row server-side). */
export interface SubjectDecisionState {
  decision: SubjectDecision;
  decidedBy?: string | null;
  decidedAt?: string | null;
}

/** Aggregate per-subject decision counts kept on the review item. */
export interface SubjectCounts {
  total: number;
  decided: number;
  approved: number;
  rejected: number;
}

/** A change request created by a `request_changes` decision. */
export interface ChangeRequest {
  changeRequestId: string;
  reviewId: string;
  instructions: string;
  status: 'open' | 'resolved' | string;
  createdBy: string;
  createdAt?: string | null;
  updatedAt?: string | null;
}

/** A recorded decision (whole-review or per-segment) — audit trail. */
export interface DecisionRecord {
  reviewId: string;
  decidedBy: string;
  verb: string;
  notes?: string;
  revisionCycle: number;
  subjectKey?: string | null;
  decidedAt?: string | null;
  /** The structured identity decision recorded with the verb, when there was one. */
  identityDecision?: Record<string, unknown> | null;
}

/** A persisted checklist tick on the review record. */
export interface ChecklistTickState {
  itemId: string;
  checked: boolean;
  checkedBy?: string | null;
  checkedAt?: string | null;
}

// Entities

/**
 * The review aggregate as returned by the API (camelCase, `stepToken`
 * stripped). Identified by `reviewId`; TanStack Query owns all server state.
 * `createResourceHooks` is configured with `keyField: 'reviewId'`.
 */
export interface Review extends BaseEntity {
  reviewId: string;
  title: string;
  mode: ReviewMode;
  status: ReviewStatus;
  priority: ReviewPriority;
  typeId: string;

  assets: ReviewAsset[];
  /** Per-subject decisions keyed by subject `refKey` (undecided subjects are absent). */
  subjectStates: Record<string, SubjectDecisionState>;
  subjectCounts?: SubjectCounts;

  /** Every review lives in a queue. */
  queueId: string;
  /** People acting on it; empty while it waits in its queue. */
  assignees: string[];
  /** True while it waits in its queue for a member to claim it. */
  unassigned?: boolean;
  /** Set while a queue member holds the review through a claim (`expiresAt` is ISO). */
  claim?: { userId: string; expiresAt: string } | null;
  /** Hours after `dueAt` before the timeout action runs. */
  overdueGraceHours?: number;
  completionRequirement: string;

  mentionedUsers: string[];
  instructions: string;

  dueAt?: string | null;
  timeoutAt?: string | null;
  timeoutAction: string;
  slaHours?: number | null;

  revisionCycle: number;
  checklist: ChecklistTickState[];
  version: number;

  workflowExecutionId?: string | null;
  callbackDeliveredAt?: string | null;
  pipelineId?: string | null;
  agentId?: string | null;
  agentExecutionId?: string | null;

  createdBy: string;
  createdByType: CreatedByType;
  onBehalfOf?: string | null;

  /** Finalizing decision facts (stamped on finalize; cleared on resubmit). */
  decidedBy?: string | null;
  decision?: string | null;

  isOverdue?: boolean | null;
  /** Overdue, unassigned, and its queue has no members: nobody can pick it up. */
  needsStaffing?: boolean | null;

  /** Detail-read includes — absent on list projections. */
  changeRequests?: ChangeRequest[];
  decisions?: DecisionRecord[];

  /**
   * What the CALLER may do on this review (detail read only). Drives disabled controls
   * with a reason; the server stays authoritative.
   */
  viewer?: ReviewViewerCapabilities;

  /** Projection convenience flag — any asset entry carries segments. */
  hasSegments?: boolean;

  /**
   * What this review is for. Absent on anything that predates the
   * identity contract, which reads as `generic` — the panels branch on it, so an absent
   * value must render the review exactly as it always did.
   */
  purpose?: ReviewPurpose | null;
  /** Present iff `purpose === 'identity.naming'`. */
  identityNaming?: IdentityNamingPayload | null;
  /** Present iff `purpose === 'identity.merge'`. Requires `mode === 'comparison'`. */
  identityMerge?: IdentityMergePayload | null;
  /** Present iff `purpose === 'identity.proposal'`. */
  identityProposal?: IdentityProposalPayload | null;

  /** Set by a `defer` decision, which is non-terminal — the review stays open. */
  identityDeferredUntil?: string | null;
  identityDeferredReason?: string | null;
  identityDeferredBy?: string | null;
  /**
   * Erasure audit trail. A review is redacted, never deleted: a resolved decision is an
   * audit record, and an open one is additionally cancelled rather than left asking a
   * reviewer to name somebody who exercised a right to erasure.
   */
  identityRedactions?: Array<Record<string, unknown>> | null;
}

/** A tenant-scoped review type. */
export interface ReviewType extends BaseEntity {
  typeId: string;
  name: string;
  description: string;
  defaultSlaHours: number;
  defaultPriority: ReviewPriority;
  allowedDecisions: ReviewDecision[];
  requiresChecklist: boolean;
  checklistItems: Array<{ id: string; label: string; description: string; required: boolean }>;
  maxRevisionCycles: number;
  isSystem: boolean;
  isActive: boolean;
  /** Queue new reviews of this type go to when the request names none. */
  defaultQueueId?: string | null;
  /** Overdue grace for this type; a queue's own grace wins. */
  overdueGraceHours?: number | null;
}

/** A user or a team that takes work from a queue. */
export interface QueueMember {
  kind: 'user' | 'team';
  id: string;
}

/** Advisory queue counts; absent when the search projection is unavailable. */
export interface QueueCounts {
  open: number;
  unassigned: number;
  overdue: number;
}

/**
 * A queue: where reviews live and who takes them. Members claim work
 * with an exclusive lease; admins see every queue, members see theirs.
 */
export interface ReviewQueue {
  queueId: string;
  name: string;
  description: string;
  /** Minutes a claim lasts without activity from its holder (5–480). */
  claimLeaseMinutes: number;
  /** Hours after the due date before the timeout action runs; null defers to the type. */
  overdueGraceHours?: number | null;
  isSystem: boolean;
  version: number;
  members?: QueueMember[];
  /** Whether the caller is a member (directly or through a team). */
  isMember?: boolean;
  counts?: QueueCounts | null;
}

/** Who a filter matches: anyone, the caller's own assignments, or waiting reviews. */
export type FilterAssignee = 'any' | 'me' | 'unassigned';

export interface FilterCriteria {
  reviewTypes: string[];
  priorities: ReviewPriority[];
  queueIds: string[];
  statuses: ReviewStatus[];
  assignee: FilterAssignee;
}

/** A saved search over the reviews the caller can see. */
export interface ReviewFilter {
  filterId: string;
  name: string;
  description: string;
  criteria: FilterCriteria;
  visibility: 'private' | 'shared';
  ownerId: string;
  isSystem: boolean;
  version: number;
  /** Advisory badge count; absent or null renders as `—`. */
  count?: number | null;
  /** Whether the caller may edit or delete it. */
  editable?: boolean;
}

// Write-side payloads (camelCase, mirror the backend request models)

/** A review-type checklist item definition. */
export interface ChecklistItem {
  id: string;
  label: string;
  description: string;
  required: boolean;
}

/** Create/update payload for a review type (`POST`/`PUT reviews/types`). */
export interface ReviewTypeInput {
  /** Immutable after creation; omit on create to let the server mint one. */
  typeId?: string;
  name: string;
  description: string;
  defaultSlaHours: number;
  defaultPriority: ReviewPriority;
  allowedDecisions: ReviewDecision[];
  requiresChecklist: boolean;
  checklistItems: ChecklistItem[];
  maxRevisionCycles: number;
  isActive: boolean;
  defaultQueueId?: string | null;
  overdueGraceHours?: number | null;
}

/** Create/update payload for a queue (`POST`/`PUT reviews/queues`). */
export interface QueueInput {
  /** Create only; omit to let the server mint one. */
  queueId?: string;
  name: string;
  description: string;
  claimLeaseMinutes: number;
  overdueGraceHours?: number | null;
  /** Required on update (stale writes are refused with 409). */
  expectedVersion?: number;
}

/** Create/update payload for a filter (`POST`/`PUT reviews/filters`). */
export interface FilterInput {
  name: string;
  description: string;
  criteria: FilterCriteria;
  visibility: 'private' | 'shared';
  expectedVersion?: number;
}

/** A subject sent on `POST reviews`. */
export type ReviewSubjectInput = ReviewSubject;

/** An asset subject of a review, with optional segment subjects. */
export interface ReviewAssetInput {
  assetId: string;
  role?: string;
  type?: string | null;
  subjects: ReviewSubjectInput[];
}

/** Create payload for a review (`POST reviews`). */
export interface CreateReviewInput {
  title: string;
  typeId: string;
  assets: ReviewAssetInput[];
  /** The queue; omitted, the review type's default queue, then General. */
  queueId?: string | null;
  /** Optional; with nobody named the review waits in its queue. */
  assignees: string[];
  priority?: ReviewPriority | null;
  dueAt?: string | null;
  instructions: string;
  /** Duplicate override — resend with `true` after a 409 to force create. */
  allowDuplicate?: boolean;
}

/**
 * Shape of the `details` payload the backend attaches to a 409 `DUPLICATE_REVIEW`.
 * The shared error handler forwards `details` on the wire; treat the
 * fields as best-effort — the retry path (`allowDuplicate`) works regardless.
 */
export interface DuplicateReviewDetails {
  reviewIds?: string[];
  existing?: Array<{
    reviewId: string;
    status?: ReviewStatus;
    subjects?: ReviewSubject[];
  }>;
}

// Annotations & comments — RV-2 canonical schema

/** Annotation category, populated by the positional fields (backend `CommentType`). */
export type AnnotationCommentType = 'ASSET' | 'TIMECODE' | 'REGION';

/** OPEN↔RESOLVED lifecycle. */
export type AnnotationStatus = 'OPEN' | 'RESOLVED';

/** A principal reference (author of an annotation/comment). */
export interface PrincipalRef {
  id: string;
}

/** Frame-accuracy context stamped on video annotations. */
export interface FrameContext {
  frameRate?: number | null;
  frameRateMode?: string | null;
  dropFrame?: boolean | null;
}

/**
 * A canonical annotation as returned by the API (camelCase). Its position is the
 * shared `Extent` (absent on an `ASSET` comment type); `subjectKey` is an optional
 * back-reference to a review subject (out-of-subject placement warns, never blocks).
 */
export interface Annotation {
  annotationId: string;
  reviewId: string;
  tenantId: string;
  commentType: AnnotationCommentType;
  author: PrincipalRef;
  body: string;
  status: AnnotationStatus;
  revisionCycle: number;
  subjectKey?: string | null;
  extent?: Extent | null;
  frameContext?: FrameContext | null;
  createdAt?: string | null;
  updatedAt?: string | null;
}

/** A threaded comment on an annotation (depth ≤ 3). */
export interface Comment {
  commentId: string;
  annotationId: string;
  tenantId: string;
  author: PrincipalRef;
  body: string;
  parentCommentId?: string | null;
  depth: number;
  mentions: string[];
  createdAt?: string | null;
  updatedAt?: string | null;
}

/** Fields accepted by `POST /reviews/{id}/annotations` (camelCase wire). */
export interface CreateAnnotationInput {
  commentType: AnnotationCommentType;
  body?: string;
  subjectKey?: string | null;
  extent?: Extent | null;
  frameContext?: FrameContext | null;
}

/** Fields accepted by `PUT /reviews/{id}/annotations/{annId}`. */
export interface UpdateAnnotationInput {
  body?: string;
  status?: AnnotationStatus;
}

/** Fields accepted by `POST /reviews/{id}/annotations/{annId}/comments`. */
export interface CreateCommentInput {
  body: string;
  parentCommentId?: string | null;
  mentions?: string[];
}

/** Payload for `POST /reviews/{id}/decision` (Idempotency-Key header separate). */
export interface DecisionInput {
  decision: ReviewDecision;
  notes?: string;
  /** The subject being decided, on a segmented review (its `refKey`). */
  subjectKey?: string | null;
  checklist?: Array<{ itemId: string; checked: boolean }> | null;
  /**
   * The structured identity decision, on an identity review only.
   *
   * Rides alongside `decision` rather than replacing it: the generic verb still records
   * whether the review was resolved or rejected — which is what queues, SLA and history are
   * built on — while this carries what was actually decided about the person. A `defer` is
   * the one kind that does not finalize, so the API refuses a terminal verb with it.
   */
  identityDecision?: IdentityDecision | IdentityProposalDecisionInput | null;
}

/** Response from a decision submission (camelCase, `convert_case=false` on server). */
export interface DecisionResult {
  reviewId: string;
  status: ReviewStatus | string;
  decision?: string;
  decidedBy?: string;
  revisionCycle?: number;
  finalized: boolean;
  subjectKey?: string;
  subjectDecision?: string;
  subjectDecisions?: Array<{ subjectKey: string; ref: AssetSegmentRef; decision: string }>;
  changeRequestIds?: string[];
}

// UI-derived helper shapes

/** Summary tile counts derived from the currently-loaded review page. */
/**
 * Whole-collection status tallies for the active listing — the server's
 * `meta.summary`. Single source (the projection) for every count
 * surface: stats tiles, sidebar badges, and the table describe the same
 * collection. Advisory: absent when the projection is unavailable.
 */
export interface ReviewListSummary {
  total: number;
  pending: number;
  inProgress: number;
  changesRequested: number;
  approved: number;
  partiallyApproved: number;
  rejected: number;
  timedOut: number;
  cancelled: number;
  overdue: number;
}

/** Stats-tile values derived from {@link ReviewListSummary} (never client-counted). */
export interface ReviewStats {
  total: number;
  pending: number;
  inProgress: number;
  approved: number;
  rejected: number;
}

/** Filters shared by the list + queue-contents endpoints. */
export interface ReviewFilters {
  status?: ReviewStatus | null;
  type?: string | null;
  priority?: ReviewPriority | null;
  requestedBy?: string | null;
  assetId?: string | null;
  q?: string | null;
}

/** Why the caller may not take an action (server reason codes, translated in the UI). */
export type CapabilityReason =
  | 'review_closed'
  | 'service_principal'
  | 'no_permission'
  | 'asset_owner'
  | 'requester'
  | 'not_assigned'
  | 'identity_permission'
  | 'claimed_by_other'
  | 'not_member'
  | 'assigned';

export interface Capability {
  allowed: boolean;
  reason: CapabilityReason | null;
}

export interface ReviewViewerCapabilities {
  decide: Capability;
  annotate: Capability;
  skip: Capability;
  reassign: Capability;
  /** Take the review from its queue (or renew the caller's own claim). */
  claim: Capability;
  /** Give a claimed review back to its queue. */
  release: Capability;
}

/** `GET reviews/directory` — people and teams for review pickers and labels. */
export type ReviewDirectory = UserDirectory;
