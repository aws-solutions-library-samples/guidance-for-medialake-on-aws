/**
 * Move validation and the normalized store — tested without rendering a tree.
 *
 * That independence is the point of the adapter boundary: the rules that decide
 * whether a drop is legal, and the store that applies and rolls one back, are the
 * parts most likely to corrupt a hierarchy, and they should not need a DOM,
 * virtualization or pointer events to verify.
 */

import { describe, expect, it, beforeEach } from 'vitest';
import { TREE_DISPLAY_LIMIT, planFromDrop, validateMove } from '../tree-dnd-policy';
import {
  ancestorsOf,
  countVisibleRows,
  isSelfOrDescendant,
  LOAD_MORE_PREFIX,
  projectTree,
  type TreeProjectionNode,
} from '../tree-model';
import { useTreeStore, type TreeNodeEntity, type TreeState } from '../tree-store';

function node(id: string, over: Partial<TreeNodeEntity> = {}): TreeNodeEntity {
  return {
    id,
    name: id,
    kind: 'collection',
    parentId: null,
    childIds: [],
    hasMoreChildren: false,
    childrenLoaded: true,
    childCursor: null,
    childrenLoading: false,
    permissions: { canRead: true, canRename: true, canMove: true, canCreateChildren: true },
    version: 1,
    assetCount: 0,
    ...over,
  };
}

/** a → b → c, plus a sibling root `d`. */
function state(): TreeState {
  const entities: Record<string, TreeNodeEntity> = {
    a: node('a', { childIds: ['b'] }),
    b: node('b', { parentId: 'a', childIds: ['c'] }),
    c: node('c', { parentId: 'b' }),
    d: node('d'),
  };
  return {
    entities,
    roots: ['a', 'd'],
    rootsLoaded: true,
    expanded: new Set(),
    selected: new Set(),
    pending: new Set(),
    creating: null,
    showDeleted: false,
  };
}

describe('validateMove', () => {
  it('allows a legal move to another root', () => {
    const r = validateMove(
      { sourceIds: ['c'], destinationParentId: 'd', insertIndex: 0, mode: 'move' },
      state()
    );
    expect(r.ok).toBe(true);
  });

  it('refuses dropping a node onto itself', () => {
    const r = validateMove(
      { sourceIds: ['a'], destinationParentId: 'a', insertIndex: 0, mode: 'move' },
      state()
    );
    expect(r).toMatchObject({ ok: false, reasonKey: 'SELF' });
  });

  it('refuses dropping a node into its own descendant — the cycle case', () => {
    // a → b → c; moving a into c would detach the whole branch from the root.
    const r = validateMove(
      { sourceIds: ['a'], destinationParentId: 'c', insertIndex: 0, mode: 'move' },
      state()
    );
    expect(r).toMatchObject({ ok: false, reasonKey: 'CYCLE' });
  });

  it('refuses when the source may not be moved', () => {
    const s = state();
    s.entities.c = node('c', {
      parentId: 'b',
      permissions: { ...s.entities.c.permissions, canMove: false },
    });
    const r = validateMove(
      { sourceIds: ['c'], destinationParentId: 'd', insertIndex: 0, mode: 'move' },
      s
    );
    expect(r).toMatchObject({ ok: false, reasonKey: 'SOURCE_FORBIDDEN' });
  });

  it('refuses when the destination may not take children', () => {
    const s = state();
    s.entities.d = node('d', {
      permissions: { ...s.entities.d.permissions, canCreateChildren: false },
    });
    const r = validateMove(
      { sourceIds: ['c'], destinationParentId: 'd', insertIndex: 0, mode: 'move' },
      s
    );
    expect(r).toMatchObject({ ok: false, reasonKey: 'TARGET_FORBIDDEN' });
  });

  it('accepts a move under a chain deeper than the display limit: there is no depth cap', () => {
    const depth = TREE_DISPLAY_LIMIT + 20;
    const entities: Record<string, TreeNodeEntity> = {};
    let previous: string | null = null;
    for (let i = 0; i < depth; i += 1) {
      const id = `n${i}`;
      entities[id] = node(id, { parentId: previous, childIds: [] });
      if (previous) entities[previous].childIds = [id];
      previous = id;
    }
    entities.p = node('p', { childIds: ['q'] });
    entities.q = node('q', { parentId: 'p' });
    const s: TreeState = {
      entities,
      roots: ['n0', 'p'],
      rootsLoaded: true,
      expanded: new Set(),
      selected: [],
      pending: new Set(),
    } as unknown as TreeState;
    const r = validateMove(
      {
        sourceIds: ['p'],
        destinationParentId: `n${depth - 1}`,
        insertIndex: 0,
        mode: 'move',
      },
      s
    );
    expect(r).toEqual({ ok: true });
  });

  it('refuses a same-position drop as a no-op rather than calling the server', () => {
    const s = state();
    s.entities.a.childIds = ['b', 'x'];
    s.entities.x = node('x', { parentId: 'a' });
    const r = validateMove(
      { sourceIds: ['b'], destinationParentId: 'a', insertIndex: 0, mode: 'move' },
      s
    );
    expect(r).toMatchObject({ ok: false, reasonKey: 'NO_OP' });
  });

  it('refuses an unknown destination rather than guessing', () => {
    const r = validateMove(
      { sourceIds: ['c'], destinationParentId: 'nope', insertIndex: 0, mode: 'move' },
      state()
    );
    expect(r).toMatchObject({ ok: false, reasonKey: 'UNKNOWN_TARGET' });
  });
});

describe('planFromDrop', () => {
  it('corrects the index for a same-parent downward drag', () => {
    // Siblings [b, x, y]; dragging b to display index 2 means index 1 once b is
    // removed. Without the correction the node lands one position short.
    const s = state();
    s.entities.a.childIds = ['b', 'x', 'y'];
    s.entities.x = node('x', { parentId: 'a' });
    s.entities.y = node('y', { parentId: 'a' });
    const plan = planFromDrop(s, { dragIds: ['b'], parentId: 'a', index: 2 });
    expect(plan.insertIndex).toBe(1);
  });

  it('does not adjust when moving to a different parent', () => {
    const plan = planFromDrop(state(), { dragIds: ['c'], parentId: 'd', index: 0 });
    expect(plan.insertIndex).toBe(0);
  });

  it('treats a null parent as the root list', () => {
    const plan = planFromDrop(state(), { dragIds: ['c'], parentId: null, index: 1 });
    expect(plan.destinationParentId).toBeNull();
    expect(plan.insertIndex).toBe(1);
  });
});

describe('tree-model projection', () => {
  it('projects unloaded branches as expandable, not as leaves', () => {
    const s = state();
    s.entities.d = node('d', { childrenLoaded: false, hasMoreChildren: true });
    const [, dProjection] = projectTree(s);
    // `[]` would make Arborist treat it as a leaf and hide the disclosure arrow.
    expect(dProjection.children).toBeUndefined();
  });

  it('appends a load-more row when further pages exist', () => {
    const s = state();
    s.entities.a = node('a', { childIds: ['b'], childrenLoaded: true, hasMoreChildren: true });
    const [a] = projectTree(s);
    const last = a.children?.[(a.children?.length ?? 0) - 1];
    expect(last?.id).toBe(`${LOAD_MORE_PREFIX}a`);
    expect(last?.isLoadMore).toBe(true);
  });

  it('survives a cycle instead of recursing forever', () => {
    const s = state();
    // A corrupt local state (stale page + optimistic move) must not crash the app.
    s.entities.c.childIds = ['a'];
    s.entities.a.parentId = 'c';
    expect(() => projectTree(s)).not.toThrow();
  });

  it('reports ancestors nearest-root first', () => {
    expect(ancestorsOf(state(), 'c')).toEqual(['a', 'b']);
  });

  it('detects descendants', () => {
    const s = state();
    expect(isSelfOrDescendant(s, 'a', 'c')).toBe(true);
    expect(isSelfOrDescendant(s, 'd', 'c')).toBe(false);
    expect(isSelfOrDescendant(s, 'a', 'a')).toBe(true);
  });
});

describe('store move + rollback', () => {
  beforeEach(() => {
    useTreeStore.getState().reset();
    const s = state();
    useTreeStore.setState({ entities: s.entities, roots: s.roots, rootsLoaded: true });
  });

  it('reparents and can be rolled back to the exact prior position', () => {
    const store = useTreeStore.getState();
    store.upsert({ id: 'a', childIds: ['b', 'x'] });
    useTreeStore.setState((s) => ({
      entities: { ...s.entities, x: node('x', { parentId: 'a' }) },
    }));

    const undo = useTreeStore.getState().applyMove('b', 'd', 0);
    expect(useTreeStore.getState().entities.b.parentId).toBe('d');
    expect(useTreeStore.getState().entities.d.childIds).toEqual(['b']);
    expect(useTreeStore.getState().entities.a.childIds).toEqual(['x']);

    undo();
    // Position, not merely parent: b must be back at index 0, before x.
    expect(useTreeStore.getState().entities.b.parentId).toBe('a');
    expect(useTreeStore.getState().entities.a.childIds).toEqual(['b', 'x']);
    expect(useTreeStore.getState().entities.d.childIds).toEqual([]);
  });

  it('moves a node to the root list and back', () => {
    const undo = useTreeStore.getState().applyMove('c', null, 0);
    expect(useTreeStore.getState().roots[0]).toBe('c');
    expect(useTreeStore.getState().entities.c.parentId).toBeNull();
    undo();
    expect(useTreeStore.getState().roots).toEqual(['a', 'd']);
    expect(useTreeStore.getState().entities.b.childIds).toEqual(['c']);
  });

  it('merges a child page without duplicating or reordering existing rows', () => {
    useTreeStore.getState().mergeChildren('d', [node('d1', { parentId: 'd' })], { cursor: 'cur' });
    useTreeStore
      .getState()
      .mergeChildren('d', [node('d1', { parentId: 'd' }), node('d2', { parentId: 'd' })], {
        cursor: null,
      });
    expect(useTreeStore.getState().entities.d.childIds).toEqual(['d1', 'd2']);
    expect(useTreeStore.getState().entities.d.hasMoreChildren).toBe(false);
  });

  it('detaches a removed node from its parent and from selection', () => {
    useTreeStore.getState().setSelected(['c']);
    useTreeStore.getState().remove('c');
    expect(useTreeStore.getState().entities.c).toBeUndefined();
    expect(useTreeStore.getState().entities.b.childIds).toEqual([]);
    expect(useTreeStore.getState().selected.has('c')).toBe(false);
  });
});

describe('countVisibleRows', () => {
  const node = (id: string, children?: TreeProjectionNode[]): TreeProjectionNode =>
    ({ id, name: id, children }) as TreeProjectionNode;

  it('counts only the rows actually on screen', () => {
    // Regression: the projection holds every LOADED branch, so its length is the root
    // count. Sizing the panel from it clipped rows whenever a branch was expanded.
    const tree = [node('a', [node('a1'), node('a2')]), node('b')];
    expect(countVisibleRows(tree, new Set())).toBe(2);
    expect(countVisibleRows(tree, new Set(['a']))).toBe(4);
  });

  it('counts nested expansion', () => {
    const tree = [node('a', [node('a1', [node('a1x')])])];
    expect(countVisibleRows(tree, new Set(['a']))).toBe(2);
    expect(countVisibleRows(tree, new Set(['a', 'a1']))).toBe(3);
  });

  it('ignores an expanded branch with no loaded children', () => {
    expect(countVisibleRows([node('a')], new Set(['a']))).toBe(1);
  });
});
