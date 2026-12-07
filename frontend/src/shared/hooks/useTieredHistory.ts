/**
 * useTieredHistory — one escalation model for every tiered list, with paging.
 *
 * WHY THIS IS SHARED
 * ------------------
 * Two surfaces already read tiered invocation history and a third is plausible. The
 * escalation rules are not per-surface: the tier belongs in the query key, escalation is
 * user-driven, and there has to be a way back to the cheapest rung. Written twice, those
 * rules diverge — and the surface that diverges is the one that starts billing scans
 * nobody asked for.
 *
 * WHY ESCALATION IS STATE AND NOT A FALLBACK
 * ------------------------------------------
 * Each rung costs more than the last; the deepest is an Athena scan billed by bytes. A
 * hook that escalated automatically on an empty result would scan the whole history every
 * time a page happened to be empty — which for a new tenant is every page, and none of
 * which the user asked for.
 *
 * So the tier is state the user moves, and the response says which tier answered so the
 * UI can label the rows rather than presenting cold data as live.
 *
 * WHY PAGING IS DELEGATED
 * -----------------------
 * This hook first shipped fetching exactly one page, with no concept of a second — so
 * every tiered list showed one bounded page however much history existed, and the resume
 * cursor the API had been returning all along was discarded. The replacement does not
 * hand-roll that: it composes {@link useCursorInfiniteList}, so the cursor protocol lives
 * in one place and the result drops straight into the data grid's server mode, which
 * already renders a load-more control, a fetching spinner and an inline retry.
 */

import { useCallback, useState } from 'react';
import {
  latestMeta,
  useCursorInfiniteList,
  type CursorListPage,
  type ResponseMeta,
} from '@/shared/api';

export interface TieredHistoryOptions<TTier extends string, TRow, TMeta = ResponseMeta> {
  /** Rungs cheapest-first. The first is the default and the one `reset` returns to. */
  tiers: readonly TTier[];
  /**
   * Fetches ONE PAGE of one rung in the standard list envelope. Receives the resume cursor
   * for pages after the first.
   *
   * Returning the envelope rather than a bare array is what lets the shared cursor
   * primitive find `pagination.hasMore` — a fetcher that returned `data.items` alone is
   * precisely how the truncation this hook used to have got in.
   */
  fetchPage: (tier: TTier, cursor?: string) => Promise<CursorListPage<TRow, TMeta>>;
  /**
   * Must include the tier. Two tiers answering the same filters are DIFFERENT results,
   * and caching them together would show archive rows labelled as live ones.
   */
  queryKey: (tier: TTier) => readonly unknown[];
  /**
   * Staleness per rung. A deeper rung's answer does not go stale the way the cheapest
   * does — an archived invocation is immutable, so re-querying it spends money to receive
   * the same answer.
   */
  staleTimeFor?: (tier: TTier) => number;
}

export function useTieredHistory<TTier extends string, TRow, TMeta = ResponseMeta>({
  tiers,
  fetchPage,
  queryKey,
  staleTimeFor,
}: TieredHistoryOptions<TTier, TRow, TMeta>) {
  const cheapest = tiers[0];
  const [tier, setTier] = useState<TTier>(cheapest);

  const query = useCursorInfiniteList<TRow, TMeta>({
    queryKey: queryKey(tier),
    fetchPage: useCallback((cursor?: string) => fetchPage(tier, cursor), [fetchPage, tier]),
    staleTime: staleTimeFor?.(tier),
    // Only the cheapest rung is worth refetching on focus. Refetching a deeper one would
    // re-spend a scan for an answer that cannot have changed.
    refetchOnWindowFocus: tier === cheapest,
  });

  const escalate = useCallback(
    (target: TTier) => {
      // Guarded so a stale callback cannot select a rung this list does not offer, which
      // would send an unknown tier the server rejects.
      if (tiers.includes(target)) setTier(target);
    },
    [tiers]
  );

  // The way OUT of an escalation, so a user who escalated by mistake is not left paying
  // for scans on every refetch.
  const reset = useCallback(() => setTier(cheapest), [cheapest]);

  return {
    /**
     * The infinite query itself, for `useInfiniteListAdapter(query)`. Exposed rather than
     * re-wrapped so the grid's existing load-more UI drives the paging and no surface has
     * to build its own button — and so ROWS are flattened once, by the adapter, rather than
     * again here for a caller that then ignores it.
     */
    query,
    /** Meta of the LATEST page — which rung answered, what window, what else is reachable. */
    meta: latestMeta(query.data),
    tier,
    escalate,
    reset,
    isLoading: query.isLoading,
    isError: query.isError,
    error: query.error,
    refetch: query.refetch,
    /** True while a deeper rung is loading. Drives the escalation control's disabled state. */
    isEscalating: tier !== cheapest && query.isFetching,
  };
}
