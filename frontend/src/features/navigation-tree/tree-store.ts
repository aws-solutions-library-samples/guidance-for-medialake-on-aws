/**
 * The navigation tree's canonical domain state.
 *
 * Deliberately independent of the tree renderer. React Arborist receives a
 * *projection* of this (see `tree-model.ts`); it does not own the hierarchy. That
 * separation is what lets the same data drive a sidebar, a picker dialog, a
 * breadcrumb and a future graph or table view, and it is what makes swapping the
 * renderer a contained change.
 *
 * The shape is **normalized**: entities keyed by id, with ordered child-id lists.
 * A recursively nested object graph would force replacing an entire branch every
 * time a page of children arrives or a node is renamed, which is both a
 * correctness hazard (lost sibling state) and the main source of avoidable
 * re-renders at depth.
 */

import { create } from 'zustand';

export type NodeId = string;

/**
 * A node in the navigation hierarchy.
 *
 * `kind` is wider than what ships today (only `collection`) on purpose: the tree
 * is intended to carry saved searches and virtual grouping nodes later, and
 * baking "everything is a collection" into the model is exactly the assumption
 * that would have to be unpicked then.
 */
export interface TreeNodeEntity {
  id: NodeId;
  name: string;
  kind: 'collection' | 'folder' | 'saved-search' | 'virtual';
  parentId: NodeId | null;
  childIds: NodeId[];
  /** More children exist server-side beyond `childIds`. */
  hasMoreChildren: boolean;
  /** Whether a child fetch has completed at least once. */
  childrenLoaded: boolean;
  /** Opaque cursor for the next page of children. */
  childCursor: string | null;
  /** True while a child page is in flight — drives the row's loading affordance. */
  childrenLoading: boolean;
  /** Server-computed; never inferred locally. */
  permissions: {
    canRead: boolean;
    canRename: boolean;
    canMove: boolean;
    canCreateChildren: boolean;
  };
  /** Optimistic-concurrency token, surfaced so a stale move can be reconciled. */
  version: number;
  /** Denormalised for display only. */
  assetCount: number;
  /** Direct sub-collections, items under the whole subtree and when the counts were taken. */
  subCollectionCount?: number;
  subtreeItemCount?: number;
  countsAsOf?: string | null;
  /**
   * Display-only signals, denormalised from the collection.
   *
   * Shared is the state that changes how a collection behaves, so a row shows it.
   */
  isShared?: boolean;
  /** `deleted` marks a deleted root; its descendants are deleted with it (see projection). */
  status?: 'active' | 'deleted';
  /** The collection has no owner and needs an admin to reassign it. */
  isOrphaned?: boolean;
  /** Owner, owning-team admin or tenant admin. Governs delete and recover. */
  canDelete?: boolean;
  /** Collections beneath this one at any depth, for the delete explanation. */
  descendantCount?: number;
}

export interface TreeState {
  entities: Record<NodeId, TreeNodeEntity>;
  roots: NodeId[];
  rootsLoaded: boolean;
  expanded: Set<NodeId>;
  selected: Set<NodeId>;
  /** Nodes whose optimistic position has not yet been confirmed by the server. */
  pending: Set<NodeId>;
  /** An in-place create row is open under this parent (`null` = the top level). */
  creating: { parentId: NodeId | null } | null;
  /** Show deleted collections (muted, with Recover) instead of hiding them. */
  showDeleted: boolean;
}

export interface TreeActions {
  /** Replace the root list (first load or a full refresh). */
  setRoots: (nodes: TreeNodeEntity[]) => void;
  /** Merge a page of children under `parentId`, preserving order. */
  mergeChildren: (
    parentId: NodeId,
    nodes: TreeNodeEntity[],
    opts: { cursor: string | null }
  ) => void;
  markChildrenLoading: (parentId: NodeId, loading: boolean) => void;
  /** Upsert a single node without disturbing its siblings. */
  upsert: (node: Partial<TreeNodeEntity> & { id: NodeId }) => void;
  remove: (id: NodeId) => void;
  /**
   * Reparent locally. Returns an undo closure so a failed server call can be
   * rolled back to the exact prior position rather than an approximation.
   */
  applyMove: (id: NodeId, newParentId: NodeId | null, index: number) => () => void;
  setExpanded: (ids: Iterable<NodeId>) => void;
  toggleExpanded: (id: NodeId) => void;
  setSelected: (ids: Iterable<NodeId>) => void;
  setPending: (id: NodeId, pending: boolean) => void;
  /** Open the in-place create row under `parentId`, expanding it. */
  startCreate: (parentId: NodeId | null) => void;
  cancelCreate: () => void;
  setShowDeleted: (show: boolean) => void;
  /** Add one new node under its parent without a refetch (a create reply). */
  insertChild: (node: TreeNodeEntity) => void;
  /**
   * Replace one level with a refetch of it. Rows the server no longer returns are dropped;
   * a row still there keeps its own children, expansion and paging state, so a refresh
   * never collapses a branch the user opened.
   */
  reconcileLevel: (
    parentId: NodeId | null,
    nodes: TreeNodeEntity[],
    opts: { cursor: string | null }
  ) => void;
  reset: () => void;
}

const EMPTY: TreeState = {
  entities: {},
  roots: [],
  rootsLoaded: false,
  expanded: new Set(),
  selected: new Set(),
  pending: new Set(),
  creating: null,
  showDeleted: false,
};

/** Child list for a parent, or the root list when `parentId` is null. */
function childListOf(state: TreeState, parentId: NodeId | null): NodeId[] {
  return parentId === null ? state.roots : (state.entities[parentId]?.childIds ?? []);
}

export const useTreeStore = create<TreeState & TreeActions>((set, get) => ({
  ...EMPTY,

  setRoots: (nodes) =>
    set((s) => {
      const entities = { ...s.entities };
      for (const n of nodes) entities[n.id] = { ...entities[n.id], ...n };
      return { entities, roots: nodes.map((n) => n.id), rootsLoaded: true };
    }),

  mergeChildren: (parentId, nodes, { cursor }) =>
    set((s) => {
      const entities = { ...s.entities };
      for (const n of nodes) entities[n.id] = { ...entities[n.id], ...n };
      const parent = entities[parentId];
      if (parent) {
        // Append only ids we do not already have, so re-fetching a page cannot
        // duplicate rows or reorder the ones already shown.
        const existing = new Set(parent.childIds);
        const appended = nodes.map((n) => n.id).filter((id) => !existing.has(id));
        entities[parentId] = {
          ...parent,
          childIds: [...parent.childIds, ...appended],
          childrenLoaded: true,
          childrenLoading: false,
          hasMoreChildren: cursor !== null,
          childCursor: cursor,
        };
      }
      return { entities };
    }),

  markChildrenLoading: (parentId, loading) =>
    set((s) => {
      const parent = s.entities[parentId];
      if (!parent) return s;
      return {
        entities: { ...s.entities, [parentId]: { ...parent, childrenLoading: loading } },
      };
    }),

  upsert: (node) =>
    set((s) => {
      const previous = s.entities[node.id];
      if (!previous) return s;
      return { entities: { ...s.entities, [node.id]: { ...previous, ...node } } };
    }),

  remove: (id) =>
    set((s) => {
      const entities = { ...s.entities };
      const node = entities[id];
      delete entities[id];
      // Detach from whichever list held it.
      const roots = s.roots.filter((r) => r !== id);
      if (node?.parentId && entities[node.parentId]) {
        const parent = entities[node.parentId];
        entities[node.parentId] = {
          ...parent,
          childIds: parent.childIds.filter((c) => c !== id),
        };
      }
      const expanded = new Set(s.expanded);
      expanded.delete(id);
      const selected = new Set(s.selected);
      selected.delete(id);
      return { entities, roots, expanded, selected };
    }),

  applyMove: (id, newParentId, index) => {
    const before = get();
    const node = before.entities[id];
    if (!node) return () => {};

    const previousParentId = node.parentId;
    const previousIndex = childListOf(before, previousParentId).indexOf(id);

    set((s) => {
      const entities = { ...s.entities };
      let roots = [...s.roots];

      // Detach.
      if (previousParentId === null) {
        roots = roots.filter((r) => r !== id);
      } else if (entities[previousParentId]) {
        const p = entities[previousParentId];
        entities[previousParentId] = { ...p, childIds: p.childIds.filter((c) => c !== id) };
      }

      // Insert. The index is computed against the POST-REMOVAL sibling list,
      // which is what makes a same-parent reorder land where the user dropped it.
      if (newParentId === null) {
        roots.splice(Math.min(index, roots.length), 0, id);
      } else if (entities[newParentId]) {
        const p = entities[newParentId];
        const next = [...p.childIds];
        next.splice(Math.min(index, next.length), 0, id);
        entities[newParentId] = { ...p, childIds: next, childrenLoaded: true };
      }

      entities[id] = { ...entities[id], parentId: newParentId };
      return { entities, roots };
    });

    // Undo restores the exact prior position, not merely the prior parent.
    return () => {
      set((s) => {
        const entities = { ...s.entities };
        let roots = [...s.roots];

        if (newParentId === null) {
          roots = roots.filter((r) => r !== id);
        } else if (entities[newParentId]) {
          const p = entities[newParentId];
          entities[newParentId] = { ...p, childIds: p.childIds.filter((c) => c !== id) };
        }

        if (previousParentId === null) {
          roots.splice(Math.max(0, Math.min(previousIndex, roots.length)), 0, id);
        } else if (entities[previousParentId]) {
          const p = entities[previousParentId];
          const next = [...p.childIds];
          next.splice(Math.max(0, Math.min(previousIndex, next.length)), 0, id);
          entities[previousParentId] = { ...p, childIds: next };
        }

        entities[id] = { ...entities[id], parentId: previousParentId };
        return { entities, roots };
      });
    };
  },

  setExpanded: (ids) => set({ expanded: new Set(ids) }),

  toggleExpanded: (id) =>
    set((s) => {
      const expanded = new Set(s.expanded);
      if (expanded.has(id)) expanded.delete(id);
      else expanded.add(id);
      return { expanded };
    }),

  setSelected: (ids) => set({ selected: new Set(ids) }),

  setPending: (id, pending) =>
    set((s) => {
      const next = new Set(s.pending);
      if (pending) next.add(id);
      else next.delete(id);
      return { pending: next };
    }),

  startCreate: (parentId) =>
    set((s) => {
      const expanded = new Set(s.expanded);
      if (parentId) expanded.add(parentId);
      return { creating: { parentId }, expanded };
    }),

  cancelCreate: () => set({ creating: null }),

  setShowDeleted: (show) => set({ showDeleted: show }),

  insertChild: (node) =>
    set((s) => {
      const entities = { ...s.entities, [node.id]: node };
      let roots = s.roots;
      if (node.parentId === null) {
        roots = s.roots.includes(node.id) ? s.roots : [...s.roots, node.id];
      } else {
        const parent = entities[node.parentId];
        if (parent && !parent.childIds.includes(node.id)) {
          entities[node.parentId] = {
            ...parent,
            childIds: [...parent.childIds, node.id],
            // A parent that was a leaf now has a child to show.
            childrenLoaded: parent.childrenLoaded || parent.childIds.length === 0,
          };
        }
      }
      return { entities, roots, creating: null };
    }),

  reconcileLevel: (parentId, nodes, { cursor }) =>
    set((s) => {
      const entities = { ...s.entities };
      for (const n of nodes) {
        const previous = entities[n.id];
        // A refetch carries the server's facts; the local tree position stays.
        entities[n.id] = previous
          ? {
              ...previous,
              ...n,
              childIds: previous.childIds,
              childrenLoaded: previous.childrenLoaded,
              childCursor: previous.childCursor,
              hasMoreChildren: previous.hasMoreChildren,
              childrenLoading: previous.childrenLoading,
            }
          : n;
      }
      const next = nodes.map((n) => n.id);
      const keep = new Set(next);
      const current = parentId === null ? s.roots : (entities[parentId]?.childIds ?? []);
      for (const id of current) if (!keep.has(id)) delete entities[id];
      if (parentId === null) return { entities, roots: next, rootsLoaded: true };
      const parent = entities[parentId];
      if (!parent) return { entities };
      entities[parentId] = {
        ...parent,
        childIds: next,
        childrenLoaded: true,
        hasMoreChildren: cursor !== null,
        childCursor: cursor,
      };
      return { entities };
    }),

  reset: () =>
    set({
      ...EMPTY,
      expanded: new Set(),
      selected: new Set(),
      pending: new Set(),
    }),
}));
