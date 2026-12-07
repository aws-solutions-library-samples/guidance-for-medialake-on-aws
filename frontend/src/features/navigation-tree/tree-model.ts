/**
 * Domain → React Arborist projection.
 *
 * Arborist wants a nested `{ id, children }` shape. The canonical store is
 * normalized, so this module builds that shape on demand — and it is the ONLY
 * place that does. Nothing outside this feature should know Arborist's data
 * requirements.
 *
 * Two deliberate properties:
 *
 * * **Unloaded branches project `children: undefined`, not `[]`.** Arborist
 *   treats an empty array as a leaf, so an unexpanded folder with unknown
 *   contents would lose its disclosure arrow and become unopenable. `undefined`
 *   keeps it expandable so expanding can trigger the fetch.
 * * **A "load more" sentinel row** is projected when a branch has further pages.
 *   Paging is thereby visible in the tree itself rather than hidden behind a
 *   scroll heuristic.
 */

import type { NodeId, TreeNodeEntity, TreeState } from './tree-store';

/** Marks the synthetic "load more" row. */
export const LOAD_MORE_PREFIX = '__more__:';

export interface TreeProjectionNode {
  id: string;
  name: string;
  /** `undefined` = children unknown (expandable); `[]` = genuinely a leaf. */
  children?: TreeProjectionNode[];
  /** Absent on the synthetic load-more row. */
  entity?: TreeNodeEntity;
  isLoadMore: boolean;
  parentId: NodeId | null;
}

export function isLoadMoreId(id: string): boolean {
  return id.startsWith(LOAD_MORE_PREFIX);
}

export function loadMoreParentId(id: string): NodeId {
  return id.slice(LOAD_MORE_PREFIX.length);
}

function project(
  id: NodeId,
  state: Pick<TreeState, 'entities'>,
  depthGuard: Set<NodeId>
): TreeProjectionNode | null {
  const entity = state.entities[id];
  if (!entity) return null;
  // A cycle would otherwise recurse until the stack blows. The server prevents
  // them, but a mid-flight optimistic move plus a stale page could still produce
  // one locally, and a corrupt tree must not take the app down.
  if (depthGuard.has(id)) return null;
  depthGuard.add(id);

  let children: TreeProjectionNode[] | undefined;
  if (entity.childrenLoaded) {
    children = entity.childIds
      .map((childId) => project(childId, state, depthGuard))
      .filter((n): n is TreeProjectionNode => n !== null);
    if (entity.hasMoreChildren) {
      children.push({
        id: `${LOAD_MORE_PREFIX}${entity.id}`,
        name: '',
        children: [],
        isLoadMore: true,
        parentId: entity.id,
      });
    }
  }

  depthGuard.delete(id);
  return {
    id: entity.id,
    name: entity.name,
    children,
    entity,
    isLoadMore: false,
    parentId: entity.parentId,
  };
}

/** Project the whole visible tree. Memoize at the call site. */
export function projectTree(state: Pick<TreeState, 'entities' | 'roots'>): TreeProjectionNode[] {
  const guard = new Set<NodeId>();
  return state.roots
    .map((id) => project(id, state, guard))
    .filter((n): n is TreeProjectionNode => n !== null);
}

/** Ancestor ids of `id`, nearest-root first. Used to reveal a node. */
export function ancestorsOf(state: Pick<TreeState, 'entities'>, id: NodeId): NodeId[] {
  const out: NodeId[] = [];
  const seen = new Set<NodeId>();
  let current = state.entities[id]?.parentId ?? null;
  while (current && !seen.has(current)) {
    seen.add(current);
    out.unshift(current);
    current = state.entities[current]?.parentId ?? null;
  }
  return out;
}

/** Whether `candidate` is `ancestor` or sits beneath it. */
export function isSelfOrDescendant(
  state: Pick<TreeState, 'entities'>,
  ancestor: NodeId,
  candidate: NodeId
): boolean {
  if (ancestor === candidate) return true;
  const seen = new Set<NodeId>();
  let current = state.entities[candidate]?.parentId ?? null;
  while (current && !seen.has(current)) {
    if (current === ancestor) return true;
    seen.add(current);
    current = state.entities[current]?.parentId ?? null;
  }
  return false;
}

/**
 * Arborist's synthetic root id.
 *
 * Arborist wraps the forest in an internal root node. `onMove` already reports
 * `parentId: null` for a top-level drop, but `disableDrop` receives the raw
 * `parentNode` — which for a top-level drop IS that synthetic root. Passing its id
 * through as a target means looking up a collection that cannot exist, so the move
 * is refused as UNKNOWN_TARGET and **every top-level drop becomes impossible**,
 * with no affordance and nothing logged.
 *
 * Kept here, in the adapter, because this is exactly the kind of tree-library
 * detail that must not leak into the domain rules.
 */
export const ARBORIST_ROOT_ID = '__REACT_ARBORIST_INTERNAL_ROOT__';

/**
 * Translate an Arborist drop parent into a domain parent id.
 *
 * Returns null for "top level" — the synthetic root, a missing node, or the paging
 * placeholder, none of which are real destinations.
 */
export function domainParentId(
  parentNode: { id: string; isRoot?: boolean } | null | undefined
): string | null {
  if (!parentNode) return null;
  if (parentNode.isRoot) return null;
  if (parentNode.id === ARBORIST_ROOT_ID) return null;
  if (parentNode.id.startsWith(LOAD_MORE_PREFIX)) return null;
  return parentNode.id;
}

/**
 * Row height in px.
 *
 * Fixed, because virtualization needs deterministic row geometry. 32 rather than the
 * original 28: at 28 the rows read as a dense wall of text with no breathing room,
 * and 32 is still compact enough to show a useful depth of hierarchy without
 * scrolling.
 */
export const TREE_ROW_HEIGHT = 32;

/**
 * Indent per level in px.
 *
 * Shared with the row renderer so the indent GUIDES line up with the indentation
 * Arborist applies. Two constants would drift and the guides would sit beside the
 * rows they describe rather than under them.
 */
export const TREE_INDENT = 20;

/**
 * Number of rows currently on screen, honouring which branches are expanded.
 *
 * The projection contains every branch whose children have been LOADED, not every
 * branch that is OPEN — Arborist decides visibility itself. So the length of the
 * projection is the root count, and using it to size the panel meant a tree with an
 * expanded branch was given a height for fewer rows than it was drawing, clipping the
 * last ones behind the panel edge.
 */
export function countVisibleRows(
  nodes: TreeProjectionNode[],
  expanded: ReadonlySet<NodeId>
): number {
  let total = 0;
  for (const node of nodes) {
    total += 1;
    if (expanded.has(node.id) && node.children && node.children.length > 0) {
      total += countVisibleRows(node.children, expanded);
    }
  }
  return total;
}
