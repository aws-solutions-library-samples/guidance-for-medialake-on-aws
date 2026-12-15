/**
 * Collections behaviour of the tree model and store: no depth cap, lazy loading, the deleted
 * state, the create-in-place row and the refetch reconcile.
 */

import { beforeEach, describe, expect, it } from 'vitest';
import { countVisibleRows, CREATE_ROOT_ID, isSyntheticId, projectTree } from '../tree-model';
import { useTreeStore, type TreeNodeEntity } from '../tree-store';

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

const state = () => useTreeStore.getState();

beforeEach(() => state().reset());

describe('a deep hierarchy', () => {
  it('loads one level at a time and never caps depth', () => {
    const depth = 120;
    state().setRoots([node('n0', { childrenLoaded: false, hasMoreChildren: true })]);
    for (let i = 0; i < depth; i += 1) {
      const id = `n${i}`;
      const child = node(`n${i + 1}`, {
        parentId: id,
        childrenLoaded: false,
        hasMoreChildren: true,
      });
      state().mergeChildren(id, [child], { cursor: null });
    }
    // Only the chain that was asked for is in memory: one entity per level, no more.
    expect(Object.keys(state().entities)).toHaveLength(depth + 1);
    let level = projectTree(state());
    let reached = 0;
    while (level[0]?.children && level[0].children.length > 0) {
      level = level[0].children;
      reached += 1;
    }
    expect(reached).toBe(depth);
  });

  it('keeps an unloaded branch expandable rather than a leaf', () => {
    state().setRoots([node('a', { childrenLoaded: false, hasMoreChildren: true })]);
    expect(projectTree(state())[0].children).toBeUndefined();
  });
});

describe('deleted state', () => {
  const build = () => {
    state().setRoots([node('a', { childIds: ['b'] }), node('x')]);
    state().mergeChildren('a', [node('b', { parentId: 'a', childIds: ['c'] })], { cursor: null });
    state().mergeChildren('b', [node('c', { parentId: 'b' })], { cursor: null });
  };

  it('hides a deleted root and its whole subtree by default', () => {
    build();
    state().upsert({ id: 'a', status: 'deleted' });
    expect(projectTree(state()).map((n) => n.id)).toEqual(['x']);
  });

  it('shows them muted when asked, descendants flagged deleted with the root', () => {
    build();
    state().upsert({ id: 'a', status: 'deleted' });
    state().setShowDeleted(true);
    const [a] = projectTree(state());
    expect(a.id).toBe('a');
    expect(a.isDeleted).toBe(true);
    expect(a.children?.[0].isDeleted).toBe(true);
    expect(a.children?.[0].children?.[0].isDeleted).toBe(true);
  });

  it('brings the subtree back when the root is recovered', () => {
    build();
    state().upsert({ id: 'a', status: 'deleted' });
    state().upsert({ id: 'a', status: 'active' });
    expect(projectTree(state()).map((n) => n.id)).toEqual(['a', 'x']);
  });
});

describe('create in place', () => {
  it('adds an input row at the end of the opened parent and expands it', () => {
    state().setRoots([node('a', { childIds: ['b'] })]);
    state().mergeChildren('a', [node('b', { parentId: 'a' })], { cursor: null });
    state().startCreate('a');
    expect(state().expanded.has('a')).toBe(true);
    const [a] = projectTree(state());
    const last = a.children?.[a.children.length - 1];
    expect(last?.isCreate).toBe(true);
    expect(last && isSyntheticId(last.id)).toBe(true);
  });

  it('adds the row at the top level for a new root collection', () => {
    state().setRoots([node('a')]);
    state().startCreate(null);
    const rows = projectTree(state());
    expect(rows[rows.length - 1].id).toBe(CREATE_ROOT_ID);
  });

  it('replaces the row with the created collection', () => {
    state().setRoots([node('a')]);
    state().startCreate('a');
    state().insertChild(node('new', { parentId: 'a' }));
    expect(state().creating).toBeNull();
    expect(state().entities.a.childIds).toEqual(['new']);
    expect(projectTree(state())[0].children?.map((n) => n.id)).toEqual(['new']);
  });

  it('cancel removes the row', () => {
    state().setRoots([node('a')]);
    state().startCreate(null);
    state().cancelCreate();
    expect(projectTree(state()).map((n) => n.id)).toEqual(['a']);
  });
});

describe('reconcileLevel (refresh)', () => {
  it('drops rows the server no longer returns and keeps the open branches', () => {
    state().setRoots([node('a', { childIds: ['b'] }), node('x')]);
    state().mergeChildren('a', [node('b', { parentId: 'a' })], { cursor: null });
    state().reconcileLevel(null, [node('a', { name: 'renamed', childrenLoaded: false })], {
      cursor: null,
    });
    expect(state().roots).toEqual(['a']);
    expect(state().entities.x).toBeUndefined();
    expect(state().entities.a.name).toBe('renamed');
    // The refetched row says nothing about its children: the opened branch stays.
    expect(state().entities.a.childIds).toEqual(['b']);
    expect(state().entities.a.childrenLoaded).toBe(true);
  });

  it('records the cursor of the last refetched page', () => {
    state().setRoots([node('a', { childIds: ['b'] })]);
    state().reconcileLevel('a', [node('b', { parentId: 'a' })], { cursor: 'next' });
    expect(state().entities.a.hasMoreChildren).toBe(true);
    expect(state().entities.a.childCursor).toBe('next');
  });
});

describe('visible rows', () => {
  it('counts an in-place create row', () => {
    state().setRoots([node('a')]);
    state().startCreate(null);
    expect(countVisibleRows(projectTree(state()), state().expanded)).toBe(2);
  });
});
