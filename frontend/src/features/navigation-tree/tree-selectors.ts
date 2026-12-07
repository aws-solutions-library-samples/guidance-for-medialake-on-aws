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
import { api } from '@/shared/api';
import type { Collection } from '@/features/collections/types';
import { toEntity } from './tree-commands';
import { useTreeStore, type NodeId } from './tree-store';

/** api.get<T>() resolves to the BODY, so response.data is the envelope below. */
interface ItemsEnvelope {
  items: Collection[];
  nextCursor?: string | null;
}

const PAGE_SIZE = 100;

/** Fetch and install the root level once per mount. */
export function useTreeRoots(): { isLoading: boolean } {
  const rootsLoaded = useTreeStore((s) => s.rootsLoaded);
  const setRoots = useTreeStore((s) => s.setRoots);

  useEffect(() => {
    if (rootsLoaded) return;
    let cancelled = false;
    void (async () => {
      try {
        const response = await api.get<{ data: ItemsEnvelope }>(
          `collections?rootOnly=true&limit=${PAGE_SIZE}&sortBy=name&sortOrder=asc`
        );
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
        const cursor =
          opts.more && node.childCursor ? `&cursor=${encodeURIComponent(node.childCursor)}` : '';
        const response = await api.get<{ data: ItemsEnvelope }>(
          `collections/${parentId}/children?limit=${PAGE_SIZE}${cursor}`
        );
        const items = response.data.items ?? [];
        mergeChildren(parentId, items.map(toEntity), {
          cursor: response.data.nextCursor ?? null,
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
