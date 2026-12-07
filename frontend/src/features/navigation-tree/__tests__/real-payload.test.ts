/**
 * Move validation against the REAL list-endpoint payload.
 *
 * The other policy tests build entities by hand, which means they only prove the
 * rules are self-consistent. This one starts from a response captured verbatim
 * from the deployed API, because a field that the server simply does not send is
 * invisible to a hand-built fixture — and would refuse every drop in production
 * while every test passed.
 */

import { describe, expect, it } from 'vitest';
import { toEntity } from '../tree-commands';
import { planFromDrop, validateMove } from '../tree-dnd-policy';
import { useTreeStore } from '../tree-store';
import { ARBORIST_ROOT_ID, domainParentId, LOAD_MORE_PREFIX } from '../tree-model';
import type { Collection } from '@/features/collections/types';

/** Captured from GET /collections?rootOnly=true on m2/dev. */
const REAL_ITEMS = [
  {
    collectionId: 'c-asdf',
    name: 'asdf',
    ancestorIds: [],
    assetCount: 0,
    collectionTypeId: 'default',
    createdAt: '2026-08-01T00:00:00Z',
    createdBy: 'u-1',
    description: '',
    isFavorite: false,
    isShared: false,
    membershipType: 'dynamic',
    metadata: {},
    myPermission: 'owner',
    ownerId: 'u-1',
    permissions: { canEdit: true, canDelete: true, canShare: true },
    shareCount: 0,
    status: 'active',
  },
  {
    collectionId: 'c-crud',
    name: 'UI CRUD renamed',
    ancestorIds: [],
    assetCount: 0,
    collectionTypeId: 'default',
    createdAt: '2026-08-01T00:00:00Z',
    createdBy: 'u-1',
    description: '',
    isFavorite: false,
    isShared: false,
    membershipType: 'manual',
    metadata: {},
    myPermission: 'owner',
    ownerId: 'u-1',
    permissions: { canEdit: true, canDelete: true, canShare: true },
    shareCount: 0,
    status: 'active',
  },
] as unknown as Collection[];

describe('move validation against the real payload', () => {
  it('permits dragging one root onto another', () => {
    useTreeStore.getState().reset();
    useTreeStore.getState().setRoots(REAL_ITEMS.map(toEntity));

    const state = useTreeStore.getState();
    const plan = planFromDrop(state, {
      dragIds: ['c-crud'],
      parentId: 'c-asdf',
      index: 0,
    });
    const verdict = validateMove(plan, state);

    // If this refuses, drag-and-drop is dead in production no matter what the
    // hand-built fixtures say.
    expect(verdict.ok, `refused: ${'reasonKey' in verdict ? verdict.reasonKey : ''}`).toBe(true);
  });

  it('permits reordering at the root level', () => {
    useTreeStore.getState().reset();
    useTreeStore.getState().setRoots(REAL_ITEMS.map(toEntity));

    const state = useTreeStore.getState();
    const plan = planFromDrop(state, { dragIds: ['c-crud'], parentId: null, index: 0 });
    const verdict = validateMove(plan, state);
    expect(verdict.ok, `refused: ${'reasonKey' in verdict ? verdict.reasonKey : ''}`).toBe(true);
  });

  it('derives move and child-creation rights from the permissions the server sends', () => {
    const entity = toEntity(REAL_ITEMS[0]);
    expect(entity.permissions.canMove).toBe(true);
    expect(entity.permissions.canCreateChildren).toBe(true);
  });
});

describe("Arborist's synthetic root", () => {
  it('maps to the top level, not to a collection id', () => {
    // Regression: `disableDrop` receives the synthetic root for a top-level drop.
    // Passing its id through as a destination made every top-level drop refuse as
    // UNKNOWN_TARGET — no affordance, no error, drag-and-drop simply dead.
    expect(domainParentId({ id: ARBORIST_ROOT_ID })).toBeNull();
    expect(domainParentId({ id: 'anything', isRoot: true })).toBeNull();
    expect(domainParentId(null)).toBeNull();
  });

  it('passes a real collection through unchanged', () => {
    expect(domainParentId({ id: 'c-asdf', isRoot: false })).toBe('c-asdf');
  });

  it('treats the paging placeholder as no destination', () => {
    expect(domainParentId({ id: `${LOAD_MORE_PREFIX}c-asdf` })).toBeNull();
  });

  it('permits a top-level drop once the root is mapped', () => {
    useTreeStore.getState().reset();
    useTreeStore.getState().setRoots(REAL_ITEMS.map(toEntity));
    const state = useTreeStore.getState();

    // What the tree now passes for a top-level drop.
    const parentId = domainParentId({ id: ARBORIST_ROOT_ID });
    const verdict = validateMove(
      planFromDrop(state, { dragIds: ['c-crud'], parentId, index: 0 }),
      state
    );
    expect(verdict.ok).toBe(true);

    // What it passed BEFORE the fix — proving the refusal was real.
    const broken = validateMove(
      planFromDrop(state, { dragIds: ['c-crud'], parentId: ARBORIST_ROOT_ID, index: 0 }),
      state
    );
    expect(broken.ok).toBe(false);
    expect('reasonKey' in broken && broken.reasonKey).toBe('UNKNOWN_TARGET');
  });
});
