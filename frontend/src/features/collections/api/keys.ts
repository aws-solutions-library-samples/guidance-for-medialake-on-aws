/**
 * Collections query keys.
 *
 * One typed factory for every cache entry of the feature, so a realtime frame or a mutation
 * invalidates by key instead of by guessing a literal. Two rules shape the layout:
 *
 * - Everything about one collection nests under `detail(id)`, so invalidating the detail
 *   also refreshes its items, grants and rules.
 * - Lists the resource factory patches optimistically (`lists()`) hold only collection rows
 *   from the main list. Children, favorites and orphans have their own roots, so those
 *   patches never touch them and `invalidateCollectionListViews` can reach all of them.
 */

import { createQueryKeys } from '@/shared/api';
import type { ByItemQuery, CollectionFilters } from '../types';

const base = createQueryKeys<CollectionFilters>('collections');

export interface ItemsKeyParams {
  limit?: number;
  excluded?: boolean;
}

export const collectionKeys = {
  ...base,
  /** Everything under one collection. */
  scope: (id: string) => base.detail(id),
  items: (id: string) => [...base.detail(id), 'items'] as const,
  itemsPage: (id: string, params: ItemsKeyParams = {}) =>
    [
      ...base.detail(id),
      'items',
      { excluded: params.excluded ?? false, limit: params.limit },
    ] as const,
  grants: (id: string) => [...base.detail(id), 'grants'] as const,
  movePreview: (id: string, parentId: string | null) =>
    [...base.detail(id), 'move-preview', parentId] as const,
  rules: (id: string) => [...base.detail(id), 'rules'] as const,
  /** The Search catalog of fields a rule may test; the same for every collection. */
  ruleFields: (target: string) => ['collections', 'rule-fields', target] as const,
  coverCredits: (id: string) => [...base.detail(id), 'cover-credits'] as const,
  ancestors: (id: string) => [...base.detail(id), 'ancestors'] as const,
  /** Lazy tree children by parent id. */
  children: (parentId: string) => ['collections', 'children', parentId] as const,
  allChildren: () => ['collections', 'children'] as const,
  favorites: () => ['collections', 'favorites'] as const,
  orphaned: () => ['collections', 'orphaned'] as const,
  byItem: (query: ByItemQuery) => ['collections', 'by-item', query.kind, query.id] as const,
  allByItem: () => ['collections', 'by-item'] as const,
  shareablePrincipals: (search?: string) =>
    ['collections', 'shareable-principals', search ?? ''] as const,
  hydration: {
    all: () => ['collections', 'hydration'] as const,
    entry: (kind: 'asset' | 'entity', id: string) =>
      ['collections', 'hydration', kind, id] as const,
    chunk: (kind: 'asset' | 'entity', ids: readonly string[]) =>
      ['collections', 'hydration', 'chunk', kind, ...ids] as const,
  },
} as const;

/** The unified collection-types keys (replaces the former duplicate in `config`). */
export const collectionTypeKeys = createQueryKeys<Record<string, never>>('collection-types');
