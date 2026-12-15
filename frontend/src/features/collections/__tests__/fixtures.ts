/** Test fixtures: a complete wire `Collection` and the view models built from it. */

import { toCollectionCardData } from '../mappers';
import type { Collection, CollectionCover } from '../types';

export const autoCover: CollectionCover = {
  poster: { source: 'auto', refs: [] },
  banner: { source: 'auto', refs: [] },
  square: { source: 'auto', refs: [] },
};

export function makeCollection(overrides: Partial<Collection> = {}): Collection {
  return {
    id: 'c-1',
    name: 'Travel Photos',
    description: '',
    owner: { kind: 'user', id: 'u-1' },
    parentId: null,
    path: [],
    pathVersion: 1,
    typeId: 'default',
    blockMajor: null,
    metadata: {},
    cover: autoCover,
    inherit: true,
    status: 'active',
    version: 3,
    createdAt: '2025-01-01T00:00:00Z',
    createdBy: 'u-1',
    updatedAt: '2025-06-15T00:00:00Z',
    updatedBy: 'u-1',
    shareCount: 0,
    myPermission: { level: 'owner', sourceId: null, inherited: false, canDelete: true },
    counts: {
      itemCount: 45,
      subCollectionCount: 3,
      subtreeItemCount: 61,
      subtreeCollectionCount: 4,
      asOf: '2025-06-15T00:00:00Z',
    },
    ...overrides,
  };
}

/** Card data for a shared, favorite collection owned by Alice. */
export function makeCardData(
  overrides: Partial<Collection> = {},
  facts: { ownerName?: string; coverImage?: string; isFavorite?: boolean } = {}
) {
  return toCollectionCardData(makeCollection({ shareCount: 2, ...overrides }), {
    ownerName: 'Alice',
    isFavorite: true,
    ...facts,
  });
}
