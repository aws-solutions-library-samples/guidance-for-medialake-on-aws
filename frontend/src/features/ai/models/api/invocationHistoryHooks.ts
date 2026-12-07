/**
 * Tier-aware invocation history — `GET /models/invocations`.
 *
 * WHY THIS IS THE ONLY INVOCATION READ
 * ------------------------------------
 * It used to sit alongside a hook reading `/models/usage/invocations`, which served the
 * hot DynamoDB rows directly. That route is retired: two endpoints answering "what has
 * this model been doing" is two things to keep in step, and they had already diverged on
 * what an empty answer means.
 *
 * The hot rows are now the FIRST RUNG of this endpoint rather than a separate route, so
 * read-your-write is preserved — a caller sees the invocation it just made — without the
 * list losing the ability to answer past the TTL.
 *
 * WHY THE TIER IS PART OF THE DATA AND NOT A DETAIL
 * -------------------------------------------------
 * Each rung answers for a bounded window, so an empty result is ambiguous in a way the
 * user can act on: "this model has never run" and "it ran, but longer ago than this rung
 * keeps" need different next steps. The API says which tier answered and what lies
 * behind it, and these hooks pass that through so a component can SHOW it — a row served
 * from cold storage is labelled as such rather than silently looking live.
 *
 * WHY ESCALATION IS NOT AUTOMATIC
 * -------------------------------
 * Falling back on every empty page would make the common case wait seconds on Athena to
 * confirm a negative, and would hide that a slower, costlier query just ran on the user's
 * behalf. The rung is state the user moves.
 */
import { useQuery } from '@tanstack/react-query';
import { api, type ApiResponse, type CursorListPage } from '@/shared/api';
import { useTieredHistory } from '@/shared/hooks/useTieredHistory';
import { usageKeys } from './modelKeys';

/** Which storage tier served a page. Part of the response contract. */
export type SearchedTier = 'hot' | 'recent' | 'archive';

/** Rungs cheapest-first. Order is the escalation order, so it is declared once. */
export const TIERS = ['hot', 'recent', 'archive'] as const satisfies readonly SearchedTier[];

/**
 * What the API reports about the answer itself, as opposed to the rows in it.
 */
export interface InvocationTierMeta {
  searchedTier: SearchedTier;
  /** Window the tier can answer for: `30d`, `90d`, or `all` for the archive. */
  window: string;
  /** Total matching the filter, so a count can be shown honestly. */
  total?: number;
  /** Whether an archive query could hold older matches. */
  coldQueryAvailable: boolean;
}

export interface InvocationHistoryFilters {
  modelId?: string;
  status?: string;
  since?: string;
  until?: string;
  limit?: number;
}

/** A row as the API returns it. Not a `BaseEntity` — an invocation is a fact, not a CRUD resource. */
export type InvocationRow = Record<string, unknown>;

/**
 * One page in the STANDARD list envelope.
 *
 * Deliberately not a bespoke shape: returning `{ items, pagination }` is what lets the
 * shared cursor primitive find `pagination.hasMore` and the data grid's server mode drive
 * paging. The earlier bespoke shape is what made this list stop at one page.
 */
export type InvocationHistoryPage = CursorListPage<InvocationRow, InvocationTierMeta>;

function toQueryString(
  filters: InvocationHistoryFilters,
  tier: SearchedTier,
  cursor?: string
): string {
  const params = new URLSearchParams();
  params.set('tier', tier);
  if (filters.modelId) params.set('modelId', filters.modelId);
  if (filters.status) params.set('status', filters.status);
  if (filters.since) params.set('since', filters.since);
  if (filters.until) params.set('until', filters.until);
  params.set('limit', String(filters.limit ?? 50));
  if (cursor) params.set('cursor', cursor);
  return params.toString();
}

/**
 * Read the response and its tier meta together.
 *
 * `meta` is read defensively: an older backend that predates the tier signal
 * returns rows without it, and defaulting to `recent` with no archive offer is the
 * honest reading of that — it says what we know and claims nothing we do not.
 */
async function fetchPage(
  filters: InvocationHistoryFilters,
  tier: SearchedTier,
  cursor?: string
): Promise<InvocationHistoryPage> {
  const response = await api.get<
    ApiResponse<{
      items: InvocationRow[];
      pagination?: { nextCursor?: string | null; hasMore?: boolean; pageSize?: number };
    }>
  >(`models/invocations?${toQueryString(filters, tier, cursor)}`);
  const meta = (response as { meta?: Partial<InvocationTierMeta> }).meta ?? {};
  const pagination = response?.data?.pagination;
  return {
    data: {
      items: response?.data?.items ?? [],
      pagination: {
        nextCursor: pagination?.nextCursor ?? null,
        // Defaulted FALSE, not true: a backend that omits the flag is one we cannot page
        // safely, and guessing `true` would re-fetch the tail forever.
        hasMore: pagination?.hasMore ?? false,
        pageSize: pagination?.pageSize ?? filters.limit ?? 50,
      },
    },
    meta: {
      searchedTier: meta.searchedTier ?? tier,
      window: meta.window ?? 'unknown',
      total: meta.total,
      coldQueryAvailable: meta.coldQueryAvailable ?? false,
    },
  };
}

/**
 * The recent window. This is the default page load, and it is the fast one.
 */
/**
 * The tiered read. One hook, because the tier is a single piece of state and splitting it
 * across two hooks made the caller own the escalation rules — which is where they diverge
 * between surfaces.
 *
 * `recent` is the default page load and the fast one. `archive` is a DELIBERATE second
 * request: an Athena scan is billed by bytes, so a UI that escalated on its own would scan
 * the whole history every time a page happened to be empty.
 */
export function useInvocationHistory(filters: InvocationHistoryFilters = {}) {
  const tiered = useTieredHistory<SearchedTier, InvocationRow, InvocationTierMeta>({
    tiers: TIERS,
    fetchPage: (tier, cursor) => fetchPage(filters, tier, cursor),
    queryKey: (tier) => [usageKeys.custom('invocation-history', JSON.stringify(filters)), tier],
    // An archived invocation is immutable, so re-querying Athena for the same window
    // would spend money to receive the same answer.
    staleTimeFor: (tier) => (tier === 'archive' ? 15 * 60 * 1000 : 60 * 1000),
  });

  return {
    ...tiered,
    // Defaulted so a consumer can render the tier notice before the first response
    // resolves, without special-casing undefined.
    meta:
      (tiered.meta as InvocationTierMeta | undefined) ??
      ({
        searchedTier: tiered.tier,
        window: 'unknown',
        coldQueryAvailable: false,
      } satisfies InvocationTierMeta),
    searchRecent: () => tiered.escalate('recent'),
    searchArchive: () => tiered.escalate('archive'),
  };
}

/**
 * Kept as a named export because the archive is also reachable directly — a deep link to
 * a historical window should not have to escalate through the recent tier to get there.
 *
 * staleTime is long: an archived invocation is immutable, so re-querying Athena for the
 * same window would spend money to receive the same answer.
 */
export function useInvocationArchive(filters: InvocationHistoryFilters = {}, enabled = false) {
  return useQuery({
    queryKey: usageKeys.custom('invocation-archive', JSON.stringify(filters)),
    queryFn: () => fetchPage(filters, 'archive'),
    enabled,
    staleTime: 15 * 60 * 1000,
  });
}
