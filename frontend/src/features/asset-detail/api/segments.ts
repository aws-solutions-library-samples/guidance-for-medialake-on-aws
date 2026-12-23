/**
 * Segment plane read — the timeline metadata model.
 *
 * Two reads, two shapes:
 *
 * 1. `GET /assets/{id}/marker-bars` — the LANE PROJECTION: one fully-resolved
 *    bar per (namespace, alias, level), carrying label, group, order, colour,
 *    version, counts and editability. One cheap call paints the lane list for
 *    BOTH surfaces; no segment rows ride along.
 * 2. `GET /assets/{id}/segments?namespace=X&alias=production` — ONE lane's
 *    rows at its aliased version, cursor-paginated. Fetched per lane (an
 *    infinite query keyed per namespace+alias), shared between the Segment
 *    Metadata tab and the player lanes so the two never disagree.
 *
 * The alias-map read (`GET /assets/{id}/segments` with no namespace) is no longer
 * called from the client: it returned raw version numbers that each surface then
 * had to label, group, order and colour for itself, which is precisely how the
 * tab and the player were free to disagree about one lane. The projection decides
 * all of that once, server-side.
 *
 * Rows carry the full schema payload plus the typed actor
 * (`createdBy`/`createdByType`/`createdByRunId`); their lane's display metadata
 * arrives on the bar, not from a second client-side Schema Service call.
 *
 * The per-segment CRUD of the old model is gone with its routes: lanes are
 * written whole, as versions, through pipelines or the segments write API.
 *
 * On top of those two reads sits the VERSION plane: history, the pending list,
 * the two-version diff, and the production moves (promote, reject, revert, restore) —
 * see below.
 */

import { useEffect } from 'react';
import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
  type InfiniteData,
} from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiError, ApiResponse } from '@/shared/api';
import { assetDetailKeys } from './keys';
import type { LaneLevels } from './namespace-catalog';
import type { Provenance } from '@/shared/provenance/types';
import { useAsset } from './queries';
import { liveTailRange, type LaneRange } from '../utils/liveSource';

// Wire types

/** OTIO RationalTime on the read wire (camelCased by the envelope). */
export interface RationalTime {
  value: number;
  rate: number;
}

/**
 * OTIO TimeRange on the read wire: start + DURATION, never an end.
 *
 * `start_time` keeps OTIO's own snake_case naming, and so does the wire — the
 * segments read preserves this subtree rather than camelCasing it, because these
 * are SCHEMA field names, not service-internal ones. That symmetry is what makes
 * a read-modify-write round trip possible: the write validates an OTIO TimeRange
 * and rejected `startTime` outright, so an editor carrying a row's own range back
 * failed on every row.
 */
export interface SegmentTimeRange {
  start_time?: RationalTime;
  duration?: RationalTime;
}

/** Who wrote a lane version (typed actor). */
export type SegmentActorType = 'user' | 'api_key' | 'service' | 'workflow';

/**
 * One lane's alias-map entry — a namespace's version state on this asset.
 * `group` is the server's dotted-prefix fallback; the namespace record's
 * `group` (when present) overrides it client-side.
 */
export interface SegmentLaneSummary {
  namespace: string;
  group: string;
  production: number | null;
  candidate: number | null;
  latest: number;
  productionCount: number;
  candidateCount: number;
  updatedAt?: string | null;
  /** The review this lane is held for: production moves only on its approval. */
  reviewHold?: SegmentReviewHold | null;
}

/** A lane held for a review. */
export interface SegmentReviewHold {
  reviewId: string;
  version: number;
  /** The held review's status (pending, in_progress, changes_requested, approved, rejected). */
  status?: string;
}

/** One segment row of a lane version (public projection). */
export interface SegmentItem {
  id: string;
  timeRange: SegmentTimeRange | null;
  startMs: number;
  endMs: number;
  /** The full schema payload — field names are the bound schema's own. */
  payload: Record<string, unknown>;
  createdBy: string | null;
  createdByType: SegmentActorType | null;
  createdByRunId?: string | null;
  executionId?: string | null;
  createdAt?: string | null;
  /** The version that wrote the row (lanes are patch-versioned; rows carry their own). */
  version?: number | null;
  /**
   * A digest of the row's times and payload — an edit's base. The server refuses the
   * edit only if THIS ROW changed since it was read, never because the lane moved.
   */
  digest?: string | null;
}

/** Cursor pagination block (platform envelope shape). */
export interface SegmentPagePagination {
  nextCursor: string | null;
  hasMore: boolean;
  pageSize: number;
}

/** One page of a lane's rows at an aliased version. */
export interface SegmentPage {
  namespace: string;
  alias: string;
  /** The version the alias resolved to — null when nothing is committed. */
  version: number | null;
  items: SegmentItem[];
  pagination: SegmentPagePagination;
  /** The review the lane is held for, if any. */
  reviewHold?: SegmentReviewHold | null;
}

interface SegmentsEnvelope {
  segments?: SegmentPage;
}

/** Which alias a lane read resolves through. */
export type SegmentAlias = 'production' | 'candidate';

/**
 * One fully-resolved marker bar, as the assets service projects it.
 *
 * The server decides label, group, order, colour and visibility default — the
 * client used to derive all of that (`groupLanes()`, a group precedence rule,
 * client-side level splitting, `effectiveAlias()`), which is how the Segment
 * Metadata tab and the player overlay were free to disagree about the same lane.
 */
export type MarkerEditabilityState =
  'editable' | 'no_grant' | 'schema_readonly' | 'schema_unavailable' | 'unsupported_controls';

export interface MarkerFieldConstraints {
  min?: number;
  max?: number;
  step?: number;
  minLength?: number;
  maxLength?: number;
  pattern?: string;
  enum?: Array<string | number>;
  options?: Array<{ value: string | number; label?: string }>;
}

export interface MarkerFieldDescriptor {
  name: string;
  displayName: string;
  type: string;
  required: boolean;
  multiline?: boolean;
  constraints?: MarkerFieldConstraints;
  enum?: Array<string | number>;
  supported?: boolean;
  readOnly?: boolean;
}

export interface MarkerEditability {
  state: MarkerEditabilityState;
  reason?: string | null;
  endpoint?: string | null;
  fields: MarkerFieldDescriptor[];
  /** Authoritative write intent from the marker projection; absent/unknown values fail closed. */
  writeMode?: 'direct' | 'gated' | 'review';
}

export interface MarkerBar {
  /**
   * Registry/track identity. Deterministic and stable across requests, derived
   * server-side from namespace + alias + level.
   *
   * OPAQUE: the client must never parse it. Everything it needs arrives as its
   * own field, which is what lets the server change the derivation without a
   * client release.
   */
  id: string;
  /** Markers-fetch and editability grain. */
  namespace: string;
  alias: SegmentAlias;
  /**
   * The SHARED visibility grain — `namespace`, or `namespace:level` for a bar
   * split out of a levels block.
   *
   * Deliberately alias-free: production and candidate are the same lane in two
   * states, so they share a 👁 toggle, and the alias axis is carried separately
   * by the store's `candidateLanes`. Matches the key space `hiddenLanes` already
   * persists, so no migration is needed.
   */
  visibilityKey: string;
  /** Fully resolved, server-side. */
  label: string;
  /** Fully resolved, server-side. */
  group: string;
  /** Authoritative ordering — also decides which bars fit the mount budget. */
  order: number;
  /** The version this alias resolves to. */
  version: number;
  /** Semantic colour token; an unknown value degrades to `neutral` client-side. */
  colorToken: string;
  /** Which hue within the token — level value, entity, severity. */
  colorHue?: number | null;
  /** An explicit colour that bypasses the token entirely. */
  colorOverride?: string | null;
  markerCount: number;
  /**
   * Undeclared level values folded into this bar. Expected to be 0.
   *
   * Non-zero means schema drift: a payload carried a level value the namespace
   * record does not declare. Those items render here unsplit rather than being
   * dropped or minting a synthetic bar, and the server logs a warning.
   */
  flattenedCount: number;
  /**
   * The operator-authored levels declaration, passed through UNTOUCHED.
   *
   * Server-side `preserve_keys` keeps its inner keys un-camelCased, because they
   * name SCHEMA fields (`field`, and each `values[].value`) that the client
   * matches payload values against — camelCasing them would rename the very
   * fields being matched.
   *
   * The level SPLIT happens client-side, over rows already fetched for a bar
   * already being shown: the level value lives inside each row's payload, rows
   * are keyed by `start_ms`, and no index covers payload fields, so the server
   * cannot know which level values a version actually contains without a full
   * scan on every request.
   */
  levels?: LaneLevels | null;
  /**
   * The payload field naming the ENTITY a row is about.
   *
   * Passed through for the same reason `levels` is: the value lives inside each
   * row's payload, no index covers payload fields, and the client is already
   * holding the rows. The client hashes that value into the lane's token hue ramp,
   * so the same person reads the same hue slot everywhere with nothing stored per
   * marker. `null` when the namespace does not declare one.
   */
  colorBy?: string | null;
  /**
   * Whether this lane may be edited BY THIS CALLER.
   *
   * Two independent conditions the server ANDs together: the compiled schema
   * marks at least one field editable, and the caller holds a write grant on the
   * namespace. So this can be trusted to gate an affordance — it is not a
   * schema-only fact that still needs a permission check.
   *
   * Carried on BOTH aliases: the base of an edit is the alias being edited, so
   * editing the production bar bases on production and editing a visible candidate
   * bases on that candidate and stays there.
   */
  editable: boolean;
  editEndpoint?: string | null;
  /**
   * WHICH fields the editor may offer, sorted.
   *
   * Server-decided for the same reason the label is: the client deriving it would
   * mean a second Schema call and two answers that could disagree about one lane.
   * `[]` whenever `editable` is false. On the seeded segment namespaces this is
   * `['label', 'notes']` — everything else is system-defined.
   */
  editableFields: string[];
  /** Reasoned, schema-authored editing contract. Compatibility fields above remain supported. */
  editability?: MarkerEditability | null;
  /**
   * The draft a save to PRODUCTION would discard, or null when there is none.
   *
   * A production commit does `REMOVE candidate`, so publishing an edit drops
   * whatever candidate the lane was holding — a reviewer's draft, or a pipeline
   * re-run waiting to be promoted. Warn with these numbers before publishing.
   *
   * Only ever set on the production bar; you cannot displace yourself.
   */
  outstandingCandidate?: { version: number; markerCount: number } | null;
  /** Production true, candidate false. The user opts into candidates. */
  defaultVisible: boolean;
}

interface MarkerBarsEnvelope {
  bars: MarkerBar[];
}

/** Page size for lane row reads (server max 500). */
const LANE_PAGE_SIZE = 500;

// Query keys — shared by the tab and the player lanes (one cache, one truth).

export const segmentKeys = {
  /** Everything on the segment plane for one asset — the invalidation grain. */
  all: (assetId: string) => [...assetDetailKeys.detail(assetId), 'segments'] as const,
  bars: (assetId: string) => [...assetDetailKeys.detail(assetId), 'segments', 'bars'] as const,
  page: (assetId: string, namespace: string, alias: SegmentAlias, range?: LaneRange | null) =>
    [
      ...assetDetailKeys.detail(assetId),
      'segments',
      'page',
      namespace,
      alias,
      range ? `${range.fromMs}-${range.toMs}` : 'whole',
    ] as const,
  versions: (assetId: string, namespace: string) =>
    [...assetDetailKeys.detail(assetId), 'segments', 'versions', namespace] as const,
  pending: (assetId: string, namespace: string) =>
    [...assetDetailKeys.detail(assetId), 'segments', 'pending', namespace] as const,
  diff: (assetId: string, namespace: string, from: number, to: number) =>
    [...assetDetailKeys.detail(assetId), 'segments', 'diff', namespace, from, to] as const,
  compare: (assetId: string, a: LaneRef, b: LaneRef) =>
    [
      ...assetDetailKeys.detail(assetId),
      'segments',
      'compare',
      a.namespace,
      a.version ?? 'production',
      b.namespace,
      b.version ?? 'production',
    ] as const,
};

/** One side of a lane comparison: a lane, at a version (default: its production). */
export interface LaneRef {
  namespace: string;
  version?: number | null;
}

/**
 * Invalidate the WHOLE segment plane for an asset.
 *
 * Every key above shares the `[...detail(assetId), 'segments']` prefix and
 * TanStack matches by prefix, so this refreshes the lane list, the marker bars,
 * every alias page, the version history and the diff in one call.
 *
 * A prefix rather than an enumerated list on purpose. The call sites used to name
 * four keys explicitly, which was correct until a fifth key existed — and the
 * failure mode of forgetting one is SILENT staleness on whichever surface reads
 * it. Adding the marker-bars key is exactly that fifth key. With a prefix, any
 * key added under the plane later is covered by construction, which is what makes
 * "the tab and the player cannot disagree" a property rather than a discipline.
 */
export function invalidateSegmentPlane(
  queryClient: ReturnType<typeof useQueryClient>,
  assetId: string
): Promise<void> {
  return queryClient.invalidateQueries({ queryKey: segmentKeys.all(assetId) });
}

// Hooks

/**
 * Which alias a lane is read through, and why it may be nothing.
 *
 * Replaces the old `effectiveAlias`, whose `production ?? candidate` fallback was
 * a fallback pretending to be a default: a candidate-only lane rendered
 * identically to an approved one, so in QC a draft read as signed off. Candidate
 * is now opt-in.
 *
 * The `null` cases are kept apart deliberately — "nothing has ever been
 * committed" and "a draft exists but you have not asked to see it" need different
 * UI, and collapsing them into one falsy value is what hid the second case.
 */
export type LaneAliasState =
  | { alias: SegmentAlias; version: number; provisional: boolean; candidateAvailable: boolean }
  | { alias: null; reason: 'empty' | 'candidate-not-enabled' };

/**
 * The alias-version pair `resolveLaneAlias` needs, from EITHER source.
 *
 * Structural rather than tied to one wire shape so the marker-bar projection
 * (which carries the same two numbers, folded from its per-alias bars) resolves
 * through the identical rule. One alias rule, whoever calls it — which is the
 * property this whole projection exists to hold.
 */
export interface LaneAliasVersions {
  production: number | null;
  candidate: number | null;
}

/**
 * Resolve a lane's read alias against the user's candidate opt-in.
 *
 * Production wins by default even when a candidate exists. Opting in swaps the
 * read to the candidate and marks it PROVISIONAL rather than adding a second
 * body — the player shows both bars side by side, but a tab lane has one body,
 * and silently showing a draft in it is the defect this replaces.
 */
export function resolveLaneAlias(
  versions: LaneAliasVersions,
  candidateEnabled: boolean
): LaneAliasState {
  // A candidate pointing at the SAME version as production is not a draft to
  // review — the two aliases resolve to identical rows. Treating it as available
  // would offer a toggle that changes nothing, which reads as a broken control.
  // This matches `laneChip`, which only reports a candidate as pending when it
  // differs from production.
  const candidateAvailable =
    versions.candidate != null && versions.candidate !== versions.production;

  if (candidateEnabled && candidateAvailable) {
    return {
      alias: 'candidate',
      version: versions.candidate!,
      provisional: true,
      candidateAvailable: true,
    };
  }
  if (versions.production != null) {
    return {
      alias: 'production',
      version: versions.production,
      provisional: false,
      candidateAvailable,
    };
  }
  // A distinct candidate exists but was not opted into: the lane is real and must
  // stay discoverable, so this is NOT the same as empty.
  return { alias: null, reason: candidateAvailable ? 'candidate-not-enabled' : 'empty' };
}

/**
 * The asset's marker-bar projection — the single lane-projection read.
 *
 * Both surfaces read this: the Segment Metadata tab renders one lane per bar, and
 * the player mounts a bounded window of the same bars. That is what makes "the
 * tab and the player agree" structural rather than a matter of remembering to
 * share a cache.
 *
 * Returns ALL bars. Only MOUNTING is budgeted (10) — the tab is not limited, and
 * a budget applied at fetch time would make the tab's lane list depend on the
 * player's capacity.
 */
export function useMarkerBars(assetId: string | undefined) {
  return useQuery({
    queryKey: segmentKeys.bars(assetId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiResponse<MarkerBarsEnvelope>>(
        `assets/${encodeURIComponent(assetId!)}/marker-bars`
      );
      return response.data?.bars ?? [];
    },
    enabled: !!assetId,
    staleTime: 30 * 1000,
  });
}

/**
 * One lane's rows at its aliased version — cursor-following infinite query.
 *
 * Keyed per (asset, namespace, alias) and shared by every consumer: the tab's
 * lane body, its coverage micro-bar, and the player lane all read the same
 * loaded pages, so "what the lane shows" cannot drift between surfaces.
 */
export interface NamespaceSegmentOptions {
  enabled?: boolean;
  /** Follow cursor pages until this lane's shared cache entry is complete. */
  autoFetchAll?: boolean;
}

export function useNamespaceSegments(
  assetId: string,
  namespace: string,
  alias: SegmentAlias | null,
  options?: NamespaceSegmentOptions
) {
  // A live or stalled source's lanes are read by range only (the server answers
  // `400 RANGE_REQUIRED` to a whole-lane read); the tail of the timeline is what every
  // lane surface shows on one until the viewport read replaces it.
  const { data: asset } = useAsset(assetId, { enabled: !!assetId });
  const range = liveTailRange(asset?.mediaTimeline);
  const query = useInfiniteQuery<
    SegmentPage,
    ApiError,
    InfiniteData<SegmentPage>,
    readonly unknown[],
    string | undefined
  >({
    queryKey: segmentKeys.page(assetId, namespace, alias ?? 'production', range),
    queryFn: async ({ pageParam }) => {
      const params = new URLSearchParams({
        namespace,
        alias: alias ?? 'production',
        pageSize: String(LANE_PAGE_SIZE),
      });
      if (range) {
        params.set('fromMs', String(range.fromMs));
        params.set('toMs', String(range.toMs));
      }
      if (pageParam) params.set('cursor', pageParam);
      const response = await api.get<ApiResponse<SegmentsEnvelope>>(
        `assets/${encodeURIComponent(assetId)}/segments?${params.toString()}`
      );
      return (
        response.data?.segments ?? {
          namespace,
          alias: alias ?? 'production',
          version: null,
          items: [],
          pagination: { nextCursor: null, hasMore: false, pageSize: LANE_PAGE_SIZE },
        }
      );
    },
    getNextPageParam: (lastPage) =>
      lastPage.pagination.hasMore ? (lastPage.pagination.nextCursor ?? undefined) : undefined,
    initialPageParam: undefined as string | undefined,
    // Not before the asset read answers: a live source read whole is refused, so the
    // range must be known before the first lane request.
    enabled:
      (options?.enabled ?? true) &&
      !!assetId &&
      !!namespace &&
      alias != null &&
      asset !== undefined,
    staleTime: 30 * 1000,
  });

  const autoFetchAll = options?.autoFetchAll ?? false;
  const { hasNextPage, isFetchingNextPage, isFetchNextPageError, fetchNextPage } = query;
  useEffect(() => {
    if (autoFetchAll && hasNextPage && !isFetchingNextPage && !isFetchNextPageError) {
      void fetchNextPage();
    }
  }, [autoFetchAll, hasNextPage, isFetchingNextPage, isFetchNextPageError, fetchNextPage]);

  return query;
}

/** Flatten all loaded pages into one complete, stable timeline without duplicate rows. */
export function segmentsFromPages(data: InfiniteData<SegmentPage> | undefined): SegmentItem[] {
  const byId = new Map<string, { item: SegmentItem; index: number }>();
  let index = 0;
  for (const page of data?.pages ?? []) {
    for (const item of page.items) {
      if (!byId.has(item.id)) byId.set(item.id, { item, index });
      index += 1;
    }
  }
  return [...byId.values()]
    .sort((a, b) => a.item.startMs - b.item.startMs || a.index - b.index)
    .map(({ item }) => item);
}

// Version plane — history, diff, and the two alias repoints.
//
// The lane's `candidate vN pending` chip is only honest if the reviewer can act
// on it, so these four reads/writes are what make a gated lane resolvable:
// `GET …/segments/versions`, `GET …/segments/pending`, `GET …/segments/diff`, and
// `POST …/segments/{promote,reject,revert,restore}` (uniform plane).

/** Where a version sits in the commit lifecycle (server `state`, the coarse label). */
export type SegmentVersionState = 'production' | 'candidate' | 'open' | string;

/**
 * What became of a lane version (the lane's own record, finer than `state`):
 * `production` — applied; `pending` — held for review; `open` — an assembly still
 * writing it; `rejected` — dropped without being applied; `failed` — a write that stopped
 * before it finished (`failedReason` says why) and was undone.
 */
export type SegmentVersionOutcome =
  'production' | 'pending' | 'open' | 'rejected' | 'failed' | string;

/** How a version came to be: a window append, a range replace, an edit, a restore, a revert. */
export type SegmentVersionKind = 'append' | 'replace' | 'edit' | 'restore' | 'revert' | string;

/** A time range on the lane, relative to the asset's timeline start. */
export interface LaneRangeMs {
  fromMs: number;
  toMs: number;
}

/**
 * One entry of a namespace's version history — META only, never segment rows
 * (a transcript version's rows are far too large for a history list).
 */
export interface SegmentVersionRecord {
  version: number;
  state: SegmentVersionState | null;
  outcome?: SegmentVersionOutcome | null;
  kind?: SegmentVersionKind | null;
  /**
   * The range the version wrote (an edit, replace, restore or revert); `null` for a
   * whole-lane write. `restore` of this version's content reuses it as the range.
   */
  range?: LaneRangeMs | null;
  /** For an applied version that came from a pending one: the pending number it applied. */
  pending?: number | null;
  segmentCount: number;
  createdBy: string | null;
  createdByType: SegmentActorType | null;
  createdByRunId?: string | null;
  executionId?: string | null;
  createdAt?: string | null;
  /** When a gate held the version (pending list only). */
  heldAt?: string | null;
  rejectedAt?: string | null;
  /** Why a `failed` version failed. */
  failedReason?: string | null;
  /**
   * The ONE provenance stamp of the lane version — the version is the unit of
   * authorship; rows reference it. Every name on it is the name as it was when the
   * version was written.
   */
  provenance?: Provenance | null;
  allocatedAt?: string | null;
  committedAt?: string | null;
  gateReason?: string | null;
  /** Projections OF the stamp for list views (never a second record). */
  producerLabel?: string | null;
  promptId?: string | null;
  promptVersion?: number | null;
  promptName?: string | null;
  promptCount?: number;
  modelId?: string | null;
  pipelineId?: string | null;
  pipelineName?: string | null;
}

/** One page of the server's paged list envelope. */
interface PagedVersions {
  namespace: string;
  items: SegmentVersionRecord[];
  pagination: { nextCursor: string | null; hasMore: boolean; pageSize: number };
}

/** The version-history envelope: the lane's state plus the newest-first list. */
export interface SegmentVersionHistory extends PagedVersions {
  /** The version production is at, or `null` for a lane with nothing applied. */
  production: number | null;
  /** The highest version allocated (applied, pending or rejected). */
  latest?: number | null;
  /** How many versions are held for review. */
  pendingCount?: number;
  /** @deprecated the lane model has several pending versions; read `candidates`. */
  candidate: number | null;
  /** EVERY version held for review — several producers may propose into one lane. */
  candidates?: number[];
}

/** Several pages of a paged list flattened into one, newest first. */
export interface PagedVersionList<T extends PagedVersions = PagedVersions> {
  /** The first page's lane-level fields with every loaded page's items concatenated. */
  data: T | undefined;
  isLoading: boolean;
  isError: boolean;
  error: unknown;
  hasNextPage: boolean;
  isFetchingNextPage: boolean;
  fetchNextPage: () => void;
}

function flattenPages<T extends PagedVersions>(
  result: ReturnType<typeof useInfiniteQuery<T, Error, InfiniteData<T, string | null>>>
): PagedVersionList<T> {
  const pages = result.data?.pages ?? [];
  const first = pages[0];
  return {
    data:
      first === undefined ? undefined : { ...first, items: pages.flatMap((page) => page.items) },
    isLoading: result.isLoading,
    isError: result.isError,
    error: result.error,
    hasNextPage: result.hasNextPage,
    isFetchingNextPage: result.isFetchingNextPage,
    fetchNextPage: () => void result.fetchNextPage(),
  };
}

/**
 * A namespace's segment version history, newest-first and paged — the edits. A live
 * lane's history is every edit ever made to it, so the panel loads one page and asks
 * for the next; the window appends are a separate, much longer list the panel does
 * not show (`appends=true` on the same route).
 *
 * Lazy (`enabled`) so history only loads when the reviewer opens the panel —
 * the same profile as `useMetadataNamespaceVersions` on the asset-whole plane.
 */
export function useSegmentVersions(
  assetId: string,
  namespace: string | null,
  enabled: boolean
): PagedVersionList<SegmentVersionHistory> {
  const result = useInfiniteQuery<
    SegmentVersionHistory,
    Error,
    InfiniteData<SegmentVersionHistory, string | null>,
    readonly unknown[],
    string | null
  >({
    queryKey: segmentKeys.versions(assetId, namespace ?? ''),
    initialPageParam: null,
    queryFn: async ({ pageParam }) => {
      const params = new URLSearchParams({ namespace: namespace! });
      if (pageParam) params.set('cursor', pageParam);
      const response = await api.get<ApiResponse<SegmentVersionHistory>>(
        `assets/${encodeURIComponent(assetId)}/segments/versions?${params.toString()}`
      );
      return response.data;
    },
    getNextPageParam: (last) => last.pagination?.nextCursor ?? undefined,
    enabled: enabled && !!namespace,
    staleTime: 15 * 1000,
  });
  return flattenPages(result);
}

/** The versions held for review on one lane, newest first and paged. */
export function useSegmentPendingVersions(
  assetId: string,
  namespace: string | null,
  enabled: boolean
): PagedVersionList {
  const result = useInfiniteQuery<
    PagedVersions,
    Error,
    InfiniteData<PagedVersions, string | null>,
    readonly unknown[],
    string | null
  >({
    queryKey: segmentKeys.pending(assetId, namespace ?? ''),
    initialPageParam: null,
    queryFn: async ({ pageParam }) => {
      const params = new URLSearchParams({ namespace: namespace! });
      if (pageParam) params.set('cursor', pageParam);
      const response = await api.get<ApiResponse<PagedVersions>>(
        `assets/${encodeURIComponent(assetId)}/segments/pending?${params.toString()}`
      );
      return response.data;
    },
    getNextPageParam: (last) => last.pagination?.nextCursor ?? undefined,
    enabled: enabled && !!namespace,
    staleTime: 15 * 1000,
  });
  return flattenPages(result);
}

/**
 * The two-version segment diff — ID-LEVEL, not field-level.
 *
 * The segment plane commits a lane version whole, so the meaningful unit of
 * change is the segment: which ids appeared, disappeared, or had their payload
 * (time range included) rewritten. This is deliberately a different shape from
 * the asset-whole `MetadataDiff`, which is per-field.
 */
export interface SegmentDiff {
  namespace: string;
  from: number;
  to: number;
  added: string[];
  removed: string[];
  changed: string[];
}

/** Two-version segment diff; enabled only once both versions are picked. */
export function useSegmentDiff(
  assetId: string,
  namespace: string | null,
  from: number | null,
  to: number | null
) {
  return useQuery({
    queryKey: segmentKeys.diff(assetId, namespace ?? '', from ?? -1, to ?? -1),
    queryFn: async () => {
      const params = new URLSearchParams({
        namespace: namespace!,
        from: String(from),
        to: String(to),
      });
      const response = await api.get<ApiResponse<SegmentDiff>>(
        `assets/${encodeURIComponent(assetId)}/segments/diff?${params.toString()}`
      );
      return response.data;
    },
    enabled: !!namespace && from != null && to != null,
    staleTime: 15 * 1000,
    retry: false, // a 403 grant denial must not retry-storm
  });
}

/** One row of a comparison side, positioned on the timeline. */
export interface LaneCompareRow {
  segmentId: string;
  startMs: number;
  endMs: number;
  label?: string | null;
}

/** Per-field outcome for a matched pair. */
export type LaneFieldOutcome = 'agree' | 'differ' | 'both' | 'only_a' | 'only_b';

/**
 * Time-aligned comparison of two lane versions — the A/B view of two producers.
 *
 * Unlike `SegmentDiff` (by segment id, right for two versions of one producer), this
 * pairs segments by time overlap, so it works across producers and across lanes.
 */
export interface LaneCompare {
  a: SegmentVersionRecord & { namespace: string };
  b: SegmentVersionRecord & { namespace: string };
  summary: {
    rowsA: number;
    rowsB: number;
    matched: number;
    onlyA: number;
    onlyB: number;
    meanIou: number | null;
    meanBoundaryDriftSeconds: number | null;
    minIou: number;
  };
  /** Lane field name → counts. */
  /** `both`: prose present on both sides — never counted as agreement. */
  fields: Record<
    string,
    { agree: number; differ: number; both?: number; onlyA: number; onlyB: number }
  >;
  matched: Array<{
    a: LaneCompareRow;
    b: LaneCompareRow;
    iou: number;
    startDriftSeconds: number;
    endDriftSeconds: number;
    fields: Record<string, LaneFieldOutcome>;
  }>;
  onlyA: LaneCompareRow[];
  onlyB: LaneCompareRow[];
}

/** Compare two lane versions by time; enabled once both sides are chosen. */
export function useLaneCompare(assetId: string, a: LaneRef | null, b: LaneRef | null) {
  return useQuery({
    queryKey: segmentKeys.compare(assetId, a ?? { namespace: '' }, b ?? { namespace: '' }),
    queryFn: async () => {
      const params = new URLSearchParams({ a: a!.namespace, b: b!.namespace });
      if (a!.version != null) params.set('aVersion', String(a!.version));
      if (b!.version != null) params.set('bVersion', String(b!.version));
      const response = await api.get<ApiResponse<LaneCompare>>(
        `assets/${encodeURIComponent(assetId)}/segments/compare?${params.toString()}`
      );
      return response.data;
    },
    enabled: !!a?.namespace && !!b?.namespace,
    staleTime: 15 * 1000,
    retry: false,
  });
}

/** One pending version that promote could not apply: the rows it was built on changed. */
export interface PromoteConflict {
  pendingVersion: number;
  ranges: LaneRangeMs[];
}

/** What a production move answers: the version production is now at and what changed. */
export interface ProductionMoveResponse {
  assetId: string;
  namespace: string;
  action: string;
  production: number | null;
  changed?: boolean;
  ranges?: LaneRangeMs[];
}

/** `promote` answers per pending version: the ones applied and the ones that conflicted. */
export interface PromoteResponse extends ProductionMoveResponse {
  applied: Array<{
    pendingVersion: number;
    version: number;
    changed: boolean;
    ranges: LaneRangeMs[];
  }>;
  conflicts: PromoteConflict[];
}

/**
 * The ranges a 409 `SEGMENT_CHUNK_CONFLICT` names — the rows a promote, revert or
 * restore was built on changed since they were read. `[]` for any other error.
 */
export function conflictRanges(error: unknown): LaneRangeMs[] {
  const candidate = error as Partial<ApiError> & { details?: Record<string, unknown> };
  if (!candidate || candidate.status !== 409) return [];
  const details = (candidate.details ?? {}) as Record<string, unknown>;
  const code = candidate.code ?? (details.code as string | undefined);
  if (code !== 'SEGMENT_CHUNK_CONFLICT') return [];
  const fromDetails = details.ranges;
  // promote's all-conflict 409 nests the per-version conflicts
  const fromConflicts = Array.isArray(details.conflicts)
    ? (details.conflicts as PromoteConflict[]).flatMap((c) => c.ranges ?? [])
    : [];
  const ranges = Array.isArray(fromDetails) ? (fromDetails as LaneRangeMs[]) : fromConflicts;
  return ranges.filter((r) => r && typeof r.fromMs === 'number' && typeof r.toMs === 'number');
}

function useProductionMove<TBody extends { namespace: string }, TResponse>(
  assetId: string,
  action: 'promote' | 'reject' | 'revert' | 'restore'
) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (body: TBody) => {
      const response = await api.post<ApiResponse<TResponse>>(
        `assets/${encodeURIComponent(assetId)}/segments/${action}`,
        body
      );
      return response.data;
    },
    onSuccess: () => {
      // The whole plane, not an enumerated list — enumerating is how a later-added key
      // silently goes stale. A production move changes what the lane list, the marker
      // bars, the alias reads, the pending list and the history resolve to.
      void invalidateSegmentPlane(queryClient, assetId);
    },
  });
}

/**
 * Apply one or several pending versions to production (the chunk-keyed lane). Each is a patch over the rows it was built on, so
 * a promote on a live lane keeps the windows written since; a version whose rows
 * changed underneath is answered in `conflicts` (200 when others applied, 409
 * `SEGMENT_CHUNK_CONFLICT` when none did) and the rest still apply.
 */
export function usePromoteSegmentVersions(assetId: string) {
  return useProductionMove<{ namespace: string; versions: number[] }, PromoteResponse>(
    assetId,
    'promote'
  );
}

/** Apply one pending version (the single-version form of the same route). */
export function usePromoteSegmentVersion(assetId: string) {
  return useProductionMove<{ namespace: string; version: number }, PromoteResponse>(
    assetId,
    'promote'
  );
}

/** Drop a pending version: its staged rows go, production is untouched. */
export function useRejectSegmentVersion(assetId: string) {
  return useProductionMove<{ namespace: string; version: number }, ProductionMoveResponse>(
    assetId,
    'reject'
  );
}

/** A new version undoing what `version` changed, in its range only. */
export function useRevertSegmentVersion(assetId: string) {
  return useProductionMove<{ namespace: string; version: number }, ProductionMoveResponse>(
    assetId,
    'revert'
  );
}

/**
 * A new version setting the rows starting in `[fromMs, toMs)` to their content at
 * `toVersion`; rows outside the range are untouched. Without a range the whole lane is
 * restored, which a live or long lane refuses (400) — pass the version's own `range`.
 */
export function useRestoreSegmentRange(assetId: string) {
  return useProductionMove<
    { namespace: string; toVersion: number; fromMs?: number; toMs?: number },
    ProductionMoveResponse
  >(assetId, 'restore');
}
