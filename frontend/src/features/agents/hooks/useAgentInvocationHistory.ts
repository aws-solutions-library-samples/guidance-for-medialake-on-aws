/**
 * useAgentInvocationHistory — the tiered read for agent invocations.
 *
 * Three rungs, each answering a different question:
 *
 * * `hot` — DynamoDB. Instant and strongly consistent, bounded by the item TTL.
 * * `recent` — OpenSearch. Wider and richer, eventually consistent, bounded by ISM.
 * * `archive` — Athena over Iceberg. Everything, at seconds and per-byte cost.
 *
 * The escalation rules live in `@/shared/hooks/useTieredHistory`, because they are not
 * per-surface: the tier belongs in the query key, escalation is user-driven, and there has
 * to be a way back to the cheapest rung. Written twice they diverge, and the surface that
 * diverges is the one that starts billing scans nobody asked for.
 */

import { useTieredHistory } from '@/shared/hooks/useTieredHistory';

import {
  listRecentInvocationsTiered,
  type InvocationTierMeta,
  type SearchedTier,
} from '../api/agentsApi';
import type { InvocationRecord } from '../types';

/** Rungs cheapest-first. Order is the escalation order, so it is declared once. */
export const AGENT_INVOCATION_TIERS = [
  'hot',
  'recent',
  'archive',
] as const satisfies readonly SearchedTier[];

export interface AgentInvocationHistoryFilters {
  limit?: number;
  /** ISO-8601 lower bound on startedAt, so the list matches the selected range. */
  from?: string;
  status?: string;
}

export function agentInvocationHistoryKey(
  filters: AgentInvocationHistoryFilters,
  tier: SearchedTier
) {
  // The tier is part of the key: two tiers answering the same filters are different
  // results, and caching them together would show archive rows labelled as instant ones.
  return ['agents', 'invocations', 'history', tier, filters] as const;
}

export function useAgentInvocationHistory(filters: AgentInvocationHistoryFilters = {}) {
  const tiered = useTieredHistory<SearchedTier, InvocationRecord, InvocationTierMeta>({
    tiers: AGENT_INVOCATION_TIERS,
    fetchPage: (tier, cursor) => listRecentInvocationsTiered({ ...filters, tier, cursor }),
    queryKey: (tier) => agentInvocationHistoryKey(filters, tier),
    // The archive is immutable for any closed window, so re-querying it spends money to
    // receive the same answer. The instant view is the only one worth short staleness.
    staleTimeFor: (tier) =>
      tier === 'archive' ? 15 * 60 * 1000 : tier === 'recent' ? 60 * 1000 : 30 * 1000,
  });

  return {
    ...tiered,
    // Defaulted so a consumer can render the tier notice before the first response
    // resolves, without special-casing undefined.
    meta: tiered.meta ?? ({ searchedTier: tiered.tier } satisfies InvocationTierMeta),
    searchRecent: () => tiered.escalate('recent'),
    searchArchive: () => tiered.escalate('archive'),
    resetTier: tiered.reset,
  };
}
