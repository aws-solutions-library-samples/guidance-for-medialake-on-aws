/**
 * Entities removed from browse by this client and not yet gone from the search projection.
 *
 * Browse reads the search projection, which takes a few seconds to drop a trashed, merged or
 * erased entity. A refetch inside that window used to put the card and its count straight
 * back after the "Moved to Trash" toast. Every list read filters these ids out, and the
 * facet counts are capped at what the removal left, until the projection agrees or the entry
 * expires (two minutes; after that the server is trusted again).
 *
 * ## Link counts
 *
 * A second store here covers the page's relationship COUNTS. The context summary reads the
 * same projection, so a refetch right after an unlink still carries the old number. Each
 * removal lowers a ceiling for its `(entity, relationshipType, direction)`, and
 * `useContextSummary` hands out the summary with its relationship counts capped
 * ({@link capSummaryLinkCounts}). Every number on the page is read off that one summary: the
 * card, the group band, the jump bar chip and the card's echo test, so they cannot disagree. A ceiling is a cap and not a subtraction, so
 * once the summary has caught up (its own count is at or under the ceiling) nothing is
 * taken off twice. A new link clears the ceilings of its type, since the number may go up.
 */

import { useSyncExternalStore } from 'react';
import type { Entity } from '../types';
import type { ContextSummary, EntityFacets } from './index';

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
  publishLinkCeilings(new Map());
}

// Link counts

type LinkCeilings = ReadonlyMap<string, { count: number; at: number }>;

/**
 * Replaced, never mutated, on every change: the map itself is the store's snapshot, so a
 * reader memoised over it re-runs exactly when a ceiling moves. Expired entries are skipped
 * on read and dropped on the next write, so reading never changes the snapshot.
 */
let linkCeilings: LinkCeilings = new Map();
const linkCeilingListeners = new Set<() => void>();

const linkKey = (entityId: string, relationshipType: string, direction: string) =>
  `${entityId}|${relationshipType}|${direction}`;

const isLive = (ceiling: { at: number }, now: number) => now - ceiling.at <= RECENT_REMOVAL_TTL_MS;

function publishLinkCeilings(next: Map<string, { count: number; at: number }>): void {
  linkCeilings = next;
  linkCeilingListeners.forEach((listener) => listener());
}

/**
 * A link of this type was just removed from `entityId`.
 *
 * @param shownCount - the count the page shows for `(type, direction)` right now (already
 *   capped by an earlier removal), so a second removal lowers the ceiling again.
 */
export function recordLinkRemoval(
  entityId: string,
  relationshipType: string,
  direction: string,
  shownCount: number
): void {
  const now = Date.now();
  const next = new Map([...linkCeilings].filter(([, ceiling]) => isLive(ceiling, now)));
  next.set(linkKey(entityId, relationshipType, direction), {
    count: Math.max(0, shownCount - 1),
    at: now,
  });
  publishLinkCeilings(next);
}

/** A link of this type was added: the number may rise, so the caps for it are lifted. */
export function forgetLinkCeilings(entityId: string, relationshipType: string): void {
  const prefix = `${entityId}|${relationshipType}|`;
  if (![...linkCeilings.keys()].some((key) => key.startsWith(prefix))) return;
  publishLinkCeilings(new Map([...linkCeilings].filter(([key]) => !key.startsWith(prefix))));
}

/**
 * The count a reader should see for `(entity, type, direction)` right now: the summary's
 * number, capped at what this client's removals left. A cap and not a subtraction, so a
 * summary that already excludes the row is not lowered a second time.
 */
export function capLinkCount(
  entityId: string,
  relationshipType: string,
  direction: string,
  summaryCount: number,
  ceilings: LinkCeilings = linkCeilings
): number {
  const ceiling = ceilings.get(linkKey(entityId, relationshipType, direction));
  return ceiling && isLive(ceiling, Date.now())
    ? Math.min(summaryCount, ceiling.count)
    : summaryCount;
}

/**
 * The summary with each relationship count capped by {@link capLinkCount}. The same object
 * comes back when nothing is capped, so a page with no unlink re-renders nothing.
 */
export function capSummaryLinkCounts(
  summary: ContextSummary,
  ceilings: LinkCeilings = linkCeilings
): ContextSummary {
  if (ceilings.size === 0) return summary;
  let changed = false;
  const relationships = summary.counts.relationships.map((row) => {
    if (!Number.isFinite(row.count)) return row;
    const count = capLinkCount(
      summary.entityId,
      row.relationshipType,
      row.direction,
      row.count,
      ceilings
    );
    if (count === row.count) return row;
    changed = true;
    return { ...row, count };
  });
  return changed ? { ...summary, counts: { ...summary.counts, relationships } } : summary;
}

function subscribeLinkCeilings(listener: () => void): () => void {
  linkCeilingListeners.add(listener);
  return () => linkCeilingListeners.delete(listener);
}

const linkCeilingSnapshot = (): LinkCeilings => linkCeilings;

/** The current link-count ceilings; a new map whenever one moves. */
export function useLinkCeilings(): LinkCeilings {
  return useSyncExternalStore(subscribeLinkCeilings, linkCeilingSnapshot, linkCeilingSnapshot);
}
