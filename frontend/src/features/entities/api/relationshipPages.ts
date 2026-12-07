/**
 * Cursor-complete reads for the entity page's relationship region.
 *
 * ## Why these exist beside `useEntityRelationships`
 *
 * `useEntityRelationships` returns `response.data.items` and drops `pagination`,
 * so it shows the FIRST PAGE ONLY — fine while the region rendered a short list,
 * wrong the moment the region claims to be the complete set and offers to sort and
 * filter it. Sorting a truncated set is worse than not sorting: the reader gets a
 * confident "first by name" that is really "first by name among the first fifty".
 *
 * Both hooks here read to the end through {@link useCursorPages}, which is bounded
 * and reports `truncated` so the region can say so out loud.
 *
 * ## Why names come from ONE list read, not per row
 *
 * A relationship carries ids, not names: `sourceId` / `targetId`. The old row
 * component resolved each counterpart with its own `useEntity` / `useAsset` call,
 * which is tolerable at six rows and indefensible at six hundred — it is the
 * per-row waterfall the section architecture exists to prevent. So the grid
 * resolves names from a single (cached, cursor-complete) entity list read and
 * looks them up in a map.
 *
 * Asset counterparts are deliberately NOT resolved here: asset edges render as
 * cards in the Related Assets row above, where each card already reads its own
 * asset. The grid is the entity-to-entity region.
 */

import { useMemo } from 'react';
import { useCursorPages } from '@/shared/api/useCursorPages';
import type { EntityRelationship } from './index';

/** Every relationship on an entity, both directions, all pages. */
export function useAllEntityRelationships(entityId: string) {
  return useCursorPages<EntityRelationship>({
    queryKey: ['entities', entityId, 'relationships', 'all'],
    path: `entities/${entityId}/relationships`,
    enabled: entityId !== '',
  });
}

/**
 * `id → name` for the tenant's entities, for resolving relationship counterparts.
 *
 * Needed by BOTH shapes of the region, because a relationship carries only ids —
 * `sourceId` / `targetId`, no names — so there is nothing for the short list to
 * resolve from either. `enabled` is therefore not a grid/list distinction but a
 * cost gate for the case where nothing needs naming at all: no edges, no read.
 *
 * It stays ONE cached list read for the whole region. The old row component
 * resolved each counterpart with its own `useEntity` / `useAsset` call, so this is
 * strictly cheaper than what it replaces even on a four-row page.
 *
 * **Reads the RAW wire shape, deliberately typed as such.** `useCursorPages`
 * returns what the endpoint sent, with no mapper, and the entity list sends
 * `entityId` — not the `id` that `toEntity` produces for the rest of the feature.
 * Typing these rows as `Entity` compiled cleanly and resolved NOTHING at runtime:
 * every lookup missed and every counterpart fell back to displaying its own id.
 * Hence `RawEntityListRow`, which is the shape actually on the wire.
 */
interface RawEntityListRow {
  entityId?: string;
  name?: string;
  entityTypeId?: string;
}

export function useEntityNameMap(enabled: boolean) {
  const query = useCursorPages<RawEntityListRow>({
    queryKey: ['entities', 'name-map'],
    path: 'entities',
    enabled,
    staleTime: 60 * 1000,
  });

  const names = useMemo(() => buildEntityNameMap(query.rows), [query.rows]);

  return { names, isLoading: query.isLoading, truncated: query.truncated };
}

/**
 * Fold wire rows into the lookup the grid reads.
 *
 * Exported for its own test: the field-name mismatch above was invisible to the
 * type checker and to every test that mocked this hook, so the mapping needs a
 * test that feeds it a REAL wire row.
 */
export function buildEntityNameMap(
  rows: readonly RawEntityListRow[]
): Map<string, { name: string; entityTypeId: string }> {
  const map = new Map<string, { name: string; entityTypeId: string }>();
  for (const row of rows) {
    if (!row?.entityId) continue;
    map.set(row.entityId, { name: row.name ?? '', entityTypeId: row.entityTypeId ?? '' });
  }
  return map;
}
