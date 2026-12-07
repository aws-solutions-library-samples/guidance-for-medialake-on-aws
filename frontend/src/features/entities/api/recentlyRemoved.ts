/**
 * Entities removed from browse by this client and not yet gone from the search projection.
 *
 * Browse reads the search projection, which takes a few seconds to drop a trashed, merged or
 * erased entity. A refetch inside that window used to put the card and its count straight
 * back after the "Moved to Trash" toast. Every list read filters these ids out, and the
 * facet counts are capped at what the removal left, until the projection agrees or the entry
 * expires (two minutes; after that the server is trusted again).
 */

import type { Entity } from '../types';
import type { EntityFacets } from './index';

/** How long a removal is enforced locally. Far longer than the projection's usual lag. */
export const RECENT_REMOVAL_TTL_MS = 120_000;

interface Removal {
  type: string | null;
  at: number;
}

const removals = new Map<string, Removal>();
/** Per type (and '*' for the total): the count a removal left, and when it was recorded. */
const ceilings = new Map<string, { count: number; at: number }>();

function live(now = Date.now()): void {
  for (const [id, r] of removals) if (now - r.at > RECENT_REMOVAL_TTL_MS) removals.delete(id);
  for (const [k, c] of ceilings) if (now - c.at > RECENT_REMOVAL_TTL_MS) ceilings.delete(k);
}

/**
 * Record removals. ``facets`` is the count snapshot before the removal (when cached), so the
 * new ceilings are that count minus the removed ones.
 */
export function recordRemovals(
  items: readonly { id: string; type?: string | null }[],
  facets?: EntityFacets
): void {
  const now = Date.now();
  live(now);
  for (const { id, type } of items) {
    if (removals.has(id)) continue;
    removals.set(id, { type: type ?? null, at: now });
    if (!facets) continue;
    const total = ceilings.get('*')?.count ?? facets.total;
    ceilings.set('*', { count: Math.max(0, total - 1), at: now });
    if (type) {
      const current =
        ceilings.get(type)?.count ??
        facets.byType.find((f) => f.entityTypeId === type)?.count ??
        null;
      if (current !== null) ceilings.set(type, { count: Math.max(0, current - 1), at: now });
    }
  }
}

/** Forget removals that were undone (restore). Counts are re-read from the server. */
export function forgetRemovals(ids: readonly string[]): void {
  for (const id of ids) removals.delete(id);
  ceilings.clear();
}

export function isRecentlyRemoved(id: string): boolean {
  live();
  return removals.has(id);
}

/** A list page without the entities this client removed. */
export function withoutRecentRemovals(entities: Entity[]): Entity[] {
  live();
  if (removals.size === 0) return entities;
  return entities.filter((e) => !removals.has(e.id));
}

/** Facet counts capped at what this client's removals left. */
export function cappedFacets<T extends EntityFacets>(facets: T): T {
  live();
  if (ceilings.size === 0) return facets;
  const cap = (key: string, count: number) => {
    const c = ceilings.get(key);
    return c ? Math.min(count, c.count) : count;
  };
  return {
    ...facets,
    total: cap('*', facets.total),
    byType: facets.byType.map((f) => ({ ...f, count: cap(f.entityTypeId, f.count) })),
  };
}

/** Tests only. */
export function resetRecentRemovals(): void {
  removals.clear();
  ceilings.clear();
}
