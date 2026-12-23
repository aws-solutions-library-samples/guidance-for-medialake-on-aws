/**
 * Tree data loading and selectors.
 *
 * Loading is **explicit**: roots are fetched once, and a branch's children are
 * fetched when it is first expanded. Nothing walks the whole hierarchy — the v1
 * tree fetched every collection upfront and rebuilt a nested graph on each change,
 * which is exactly what makes a large hierarchy unusable.
 *
 * Fetches go through the API client directly rather than a `useQuery` per node:
 * a hook-per-node cannot work when the set of expanded nodes is dynamic, and
 * TanStack Query is still the cache of record for the *collection* entities via
 * invalidation from the command layer.
 */

import { useCallback, useEffect } from 'react';
import { api, type ApiListResponse } from '@/shared/api';
import { fetchCollectionChildren } from '@/features/collections/api';
import type { Collection } from '@/features/collections/types';
import { toEntity } from './tree-commands';
import { useTreeStore, type NodeId } from './tree-store';

const PAGE_SIZE = 100;

/**
 * Whether the tree's requests ask for deleted collections too. Read from the store at
 * request time, so every level loads under the setting in force when it is fetched.
 */
const wantsDeleted = (): boolean => useTreeStore.getState().showDeleted;

/** The root level's request: one page, by name. */
function rootsRequest(cursor?: string): string {
  return (
    `collections?rootOnly=true&limit=${PAGE_SIZE}&sort=name` +
    (wantsDeleted() ? '&includeDeleted=true' : '') +
    (cursor ? `&cursor=${encodeURIComponent(cursor)}` : '')
  );
}

/** Fetch and install the root level once per mount. */
export function useTreeRoots(): { isLoading: boolean } {
  const rootsLoaded = useTreeStore((s) => s.rootsLoaded);
  const setRoots = useTreeStore((s) => s.setRoots);

  useEffect(() => {
    if (rootsLoaded) return;
    let cancelled = false;
    void (async () => {
      try {
        const response = await api.get<ApiListResponse<Collection>>(rootsRequest());
        if (cancelled) return;
        setRoots((response.data.items ?? []).map(toEntity));
      } catch {
        // Leave rootsLoaded false so a remount retries; the tree renders its
        // empty state meanwhile rather than a spinner that never resolves.
        if (!cancelled) setRoots([]);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [rootsLoaded, setRoots]);

  return { isLoading: !rootsLoaded };
}

/** Load (or page) a branch's children. Safe to call repeatedly. */
export function useLoadChildren() {
  const mergeChildren = useTreeStore((s) => s.mergeChildren);
  const markChildrenLoading = useTreeStore((s) => s.markChildrenLoading);

  return useCallback(
    async (parentId: NodeId, opts: { more?: boolean } = {}) => {
      const node = useTreeStore.getState().entities[parentId];
      if (!node || node.childrenLoading) return;
      // Already complete and not explicitly paging: nothing to do.
      if (!opts.more && node.childrenLoaded && !node.hasMoreChildren) return;
      if (opts.more && !node.childCursor) return;

      markChildrenLoading(parentId, true);
      try {
        const response = await fetchCollectionChildren(parentId, {
          limit: PAGE_SIZE,
          cursor: opts.more && node.childCursor ? node.childCursor : undefined,
          includeDeleted: wantsDeleted(),
        });
        const { items, pagination } = response.data;
        mergeChildren(parentId, items.map(toEntity), {
          cursor: pagination.hasMore ? pagination.nextCursor : null,
        });
      } catch {
        // Mark loaded so the row stops spinning; hasMoreChildren stays true so the
        // user can retry by collapsing and expanding again.
        mergeChildren(parentId, [], { cursor: node.childCursor });
      } finally {
        markChildrenLoading(parentId, false);
      }
    },
    [mergeChildren, markChildrenLoading]
  );
}

/**
 * Reveal a node: load every ancestor level, expand the path, and select it.
 *
 * Needed after search or deep-link navigation, where the target may sit inside
 * branches that have never been fetched.
 */
export function useRevealNode() {
  const loadChildren = useLoadChildren();

  return useCallback(
    async (path: NodeId[], target: NodeId) => {
      for (const ancestorId of path) {
        await loadChildren(ancestorId);
      }
      const store = useTreeStore.getState();
      store.setExpanded([...store.expanded, ...path]);
      store.setSelected([target]);
    },
    [loadChildren]
  );
}

/** Most pages one level is refetched across; a longer level pages on demand. */
const REFRESH_MAX_PAGES = 10;

/**
 * Re-read the roots and every branch the user has opened, and reconcile the store.
 *
 * The store is not a query cache, so a server-side change (a create elsewhere, a move, a
 * delete, a realtime hint) only shows when something calls this. It refetches each level
 * across as many pages as the level had loaded, so the user's place is kept.
 */
export function useRefreshTree() {
  return useCallback(async () => {
    const reload = async (parentId: NodeId | null) => {
      const state = useTreeStore.getState();
      const wanted =
        parentId === null ? state.roots.length : (state.entities[parentId]?.childIds.length ?? 0);
      const nodes: Collection[] = [];
      let cursor: string | undefined;
      let next: string | null = null;
      for (let page = 0; page < REFRESH_MAX_PAGES; page += 1) {
        const response =
          parentId === null
            ? await api.get<ApiListResponse<Collection>>(rootsRequest(cursor))
            : await fetchCollectionChildren(parentId, {
                limit: PAGE_SIZE,
                cursor,
                includeDeleted: wantsDeleted(),
              });
        const { items, pagination } = response.data;
        nodes.push(...(items ?? []));
        next = pagination?.hasMore ? (pagination.nextCursor ?? null) : null;
        if (!next || nodes.length >= wanted) break;
        cursor = next;
      }
      useTreeStore.getState().reconcileLevel(parentId, nodes.map(toEntity), { cursor: next });
    };

    try {
      await reload(null);
      // Breadth first over what is still loaded after the roots changed.
      const queue: NodeId[] = [...useTreeStore.getState().roots];
      while (queue.length > 0) {
        const id = queue.shift() as NodeId;
        const node = useTreeStore.getState().entities[id];
        if (!node || !node.childrenLoaded || node.childIds.length === 0) continue;
        await reload(id);
        queue.push(...(useTreeStore.getState().entities[id]?.childIds ?? []));
      }
    } catch {
      // A failed refresh leaves the tree as it was; the next hint tries again.
    }
  }, []);
}
