/**
 * Platform observability types — the wire shapes of `platform/observability/*`.
 *
 * Bands are the canonical `HealthBand` from `@/shared/types/health`, not a local
 * union. That module is the frontend binding of `contracts/health/health-bands.json`
 * and four vocabularies existed before it; re-declaring the strings here would make
 * a fifth, and this surface is precisely the one that has to agree with every other.
 */

import type { HealthBand } from '@/shared/types/health';

/** Windows the read API accepts. Anything else is rejected server-side. */
export const OBSERVABILITY_WINDOWS = ['1h', '6h', '24h', '7d', '30d'] as const;
export type ObservabilityWindow = (typeof OBSERVABILITY_WINDOWS)[number];

export const DEFAULT_OBSERVABILITY_WINDOW: ObservabilityWindow = '24h';

/**
 * A zoomed range, `range:<startEpochSeconds>-<endEpochSeconds>` — the key the API
 * answers a `from`/`to` request under. See `utils/span.ts`.
 */
export type ObservabilityRange = `range:${number}-${number}`;

/** What every observability read is scoped to: a window label or a zoomed range. */
export type ObservabilitySpan = ObservabilityWindow | ObservabilityRange;

/** Row id of the rollup row the timeline draws on top. */
export const PLATFORM_ROW_ID = 'platform';

/** One reason a subject is not healthy. */
export interface HealthIssue {
  /** Stable machine key (`error_rate`, `dlq_backlog`, `not_reporting`, ...). */
  type: string;
  /** Operator-facing prose naming the measured value and the threshold it crossed. */
  message: string;
  band: HealthBand;
  since?: string;
}

/**
 * A contiguous run of buckets in one band.
 *
 * `end` is the timestamp of the run's LAST bucket, inclusive. The chart extends it
 * by one period when drawing; treating it as exclusive drops the newest bucket.
 */
export interface TimelineSegment {
  band: HealthBand;
  start: string;
  end: string;
  buckets: number;
}

export interface TimelineRow {
  /** Domain name, or `platform` for the rollup row. */
  id: string;
  /** Band of the last *reported* bucket — not the last bucket on the axis. */
  current: HealthBand;
  segments: TimelineSegment[];
  issues: HealthIssue[];
}

export type MarkerKind = 'deploy' | 'alarm';

export interface TimelineMarkerPayload {
  kind: MarkerKind | string;
  at: string;
  label: string;
  detail: string;
  /** Empty for deploys — a stack name does not reliably map to a domain. */
  subject: string;
}

export interface TimelineResponse {
  window: ObservabilitySpan;
  periodSeconds: number;
  start: string;
  end: string;
  buckets: string[];
  rows: TimelineRow[];
  /**
   * Always empty — markers come from `GET /markers` now, not from this payload.
   *
   * Retained in the contract rather than removed so a reader finds an empty
   * collection instead of an absent field. The split exists because collecting
   * markers walks CloudFormation stack-event history, which throttles account-wide:
   * bundled into this request it overran its own 5s budget on the deployed stack and
   * the bands were held ~2s for annotations that then rendered empty anyway.
   */
  markers: TimelineMarkerPayload[];
  observedAt: string;
}

export type MarkerRequestKind = 'alarm' | 'deploy';

export interface MarkersResponse {
  window: ObservabilitySpan;
  /** Which kind the server answered: `alarm`, `deploy`, or `all`. */
  kind?: MarkerRequestKind | 'all';
  markers: TimelineMarkerPayload[];
  observedAt: string;
}

export interface HealthSubjectSummary {
  id: string;
  band: HealthBand;
  issues: HealthIssue[];
  pendingFailures: number;
}

export interface CurrentHealthResponse {
  band: HealthBand;
  window: ObservabilitySpan;
  subjects: HealthSubjectSummary[];
  /** True when the pending-failure counts hit their scan ceiling. */
  pendingCapped: boolean;
  observedAt: string;
}

export type QueueRole = 'main' | 'dlq';

export interface ManagedQueue {
  name: string;
  arn: string;
  domain: string;
  role: QueueRole | string;
  /** `redrive` or `lambda-failure`; empty for a main queue. */
  dlqKind: string;
  /** Name of the queue a replayed message returns to; empty when there is none. */
  replayTarget: string;
  /**
   * Live depth. `null` means the read failed — deliberately distinct from `0`,
   * which means the queue is genuinely empty.
   */
  depth?: number | null;
  inFlight?: number | null;
  /** From CloudWatch, so it lags depth by minutes. `null` when unavailable. */
  oldestMessageAgeSeconds?: number | null;
}

export interface MetricDatapoint {
  t: string;
  v: number;
}

export interface MetricSeries {
  metric: string;
  label: string;
  unit: string;
  datapoints: MetricDatapoint[];
  /**
   * Client-side only: pin the line's colour, so a meaning (e.g. "dead-letter")
   * keeps one colour across cards that plot different sets of lines.
   */
  color?: string;
}

export interface DomainHealthResponse {
  domain: string;
  band: HealthBand;
  issues: HealthIssue[];
  segments: TimelineSegment[];
  queues: ManagedQueue[];
  pendingFailures: number;
  series: MetricSeries[];
  window: ObservabilitySpan;
  observedAt: string;
}

export interface MetricsResponse {
  window: ObservabilitySpan;
  domain: string;
  series: MetricSeries[];
  observedAt: string;
}

/**
 * One Lambda's metric series on the per-service page.
 *
 * `series` carries the five per-function metrics (invocations, errors, throttles,
 * durationP95, concurrency) keyed by `metric`, in the order the backend pivoted
 * them — busiest function first at the list level, so the loud ones lead.
 */
export interface ServiceFunction {
  function: string;
  series: MetricSeries[];
}

/** One queue's depth-over-time and oldest-age-over-time on the per-service page. */
export interface ServiceQueueSeries {
  name: string;
  role: QueueRole | string;
  /** On a dead-letter queue, the name of the queue it serves; empty otherwise. */
  replayTarget?: string;
  series: MetricSeries[];
}

/**
 * The per-service drill-down payload: per-function and per-queue *time series* for
 * one domain, from `GET platform/observability/service/{domain}`.
 *
 * Distinct from {@link DomainHealthResponse}, which carries the domain-aggregated
 * series and the point-in-time queue table. This is the expensive, one-domain-scoped
 * read that powers the Functions and Queues tabs of the service page.
 */
export interface ServiceDetailResponse {
  domain: string;
  window: ObservabilitySpan;
  functions: ServiceFunction[];
  queues: ServiceQueueSeries[];
  observedAt: string;
}

export interface QueuesResponse {
  queues: ManagedQueue[];
  observedAt: string;
}

/** One dependency probe from a domain's self-test. */
export interface SelfTestCheck {
  id: string;
  band: HealthBand;
  latencyMs?: number;
  error?: string;
}

export interface SelfTestResponse {
  domain: string;
  band: HealthBand;
  latencyMs: number;
  checks: SelfTestCheck[];
  coldStart: boolean;
  buildVersion: string;
  /** Why the test could not complete, when it could not. Empty on success. */
  reason: string;
}

// Failed-message inbox

/**
 * The four inbox states, and the one source of truth for them.
 *
 * `DLQ_EVENT_STATUSES` exists so a filter dropdown is derived from the union rather
 * than hand-listed beside it — the previous filter enumerated the four states in a
 * separate array, which is the arrangement where a fifth state ships and never
 * appears in the filter.
 */
export const DLQ_EVENT_STATUSES = ['pending', 'replaying', 'resolved', 'discarded'] as const;
export type DlqEventStatus = (typeof DLQ_EVENT_STATUSES)[number];

/** Severities the error taxonomy assigns, worst first. */
export const DLQ_SEVERITIES = ['CRITICAL', 'HIGH', 'MEDIUM', 'LOW'] as const;
export type DlqSeverity = (typeof DLQ_SEVERITIES)[number];

/**
 * The partition key used for a failed message that carried no tenant.
 *
 * Mirrors `PLATFORM_SCOPE` in `shared_utilities.dlq_events`. Rendered as a named
 * scope rather than as a blank cell, because "we could not attribute this" is a
 * fact worth showing.
 */
export const PLATFORM_TENANT_SCOPE = 'PLATFORM';

export interface DlqGroup {
  groupId: string;
  domain: string;
  errorCode: string;
  count: number;
  /** How many members are actually replayable — the "12 of 44" number. */
  replayableCount: number;
  severity: DlqSeverity | string;
  firstSeenAt: string;
  lastSeenAt: string;
}

/**
 * The groups-list envelope.
 *
 * Not `{items}`. The endpoint returns `groups` plus a whole-scope `totalItems` and a
 * `capped` flag, and reading it as a generic item list is what made the inbox render
 * empty on every deployment while five hundred messages sat in it — the key simply
 * did not exist, so the empty-state branch always won and nothing failed loudly.
 */
export interface DlqGroupsResponse {
  groups: DlqGroup[];
  /**
   * Items behind the groups returned, *after* the filters ran — so the summary
   * line always agrees with the rows under it. Counting the raw scope was the
   * previous shape, under which a filtered inbox said "3 groups, 500 messages".
   */
  totalItems: number;
  /** True when the scope hit the server's bulk ceiling and was truncated. */
  capped: boolean;
}

/** One retry-history entry. Objects, not strings — this was typed `string[]` and never rendered. */
export interface DlqRetryAttempt {
  at: string;
  errorCode: string;
  retryability: string;
}

export interface DlqEvent {
  eventId: string;
  domain: string;
  status: DlqEventStatus | string;
  errorCode: string;
  severity: DlqSeverity | string;
  failureClass: string;
  retryability: string;
  queueName: string;
  /** `redrive` or `lambda-failure` — a lambda failure destination has no partner queue. */
  dlqKind: string;
  /** `PLATFORM` when the message carried no tenant. */
  tenantId: string;
  attemptCount: number;
  firstSeenAt: string;
  lastSeenAt: string;
  /** True when the stored payload was truncated, so replaying it would send a partial. */
  payloadTruncated: boolean;
  taxonomyVersion: number;
  /**
   * Why replay is refused, or `null` when it is available.
   *
   * This — not a queue URL — is the field to gate the button on. The API deliberately
   * never returns `replay_target_url` (it is internal routing detail), so gating on
   * that meant the button was disabled on every message including replayable ones.
   */
  replayRefusal: string | null;
  /** Why discard is refused, or `null` when it is available. */
  discardRefusal: string | null;
  /** Only present on the detail endpoint — it is a data-exposure surface. */
  originalMessage?: string;
  /** Opaque customer-supplied attributes. Keys are preserved verbatim. */
  messageAttributes?: Record<string, unknown>;
  retryHistory?: DlqRetryAttempt[];
  discardReason?: string | null;
  resolvedAt?: string | null;
  resolvedBy?: string | null;
}

/** Eligibility counts from a group action's dry run, before anything is acted on. */
export interface DlqGroupDryRunResponse {
  groupId: string;
  dryRun: true;
  matched: number;
  eligible: number;
  ineligible: number;
  capped: boolean;
}

/** Per-item outcome of a group action. */
export interface DlqActionResult {
  eventId: string;
  outcome: 'replayed' | 'discarded' | 'skipped' | 'failed' | string;
  reason?: string;
}

export interface DlqGroupActionResponse {
  groupId: string;
  summary: {
    total: number;
    replayed: number;
    discarded: number;
    failed: number;
    skipped: number;
  };
  results: DlqActionResult[];
  /** True when the group exceeded the bulk cap and was truncated. */
  capped: boolean;
}
