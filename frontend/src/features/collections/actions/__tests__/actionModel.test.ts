import { describe, expect, it } from 'vitest';
import { createAbilityFor } from '@/authorization/ability';
import { DEFAULT_TENANT_ID, createUser } from '@/authorization/__tests__/fixtures';
import type { TypeAction } from '../../types';
import {
  holdsPermission,
  isInternalRoute,
  linkPath,
  missingPermission,
  needsSelection,
  resolveSlot,
} from '../actionModel';

const scopes = ['collections:read', 'collections:update', 'collections.items:list'];
const ability = createAbilityFor(createUser({ scopes }));
const can = (action: string, subject: object) => ability.can(action as never, subject as never);

const editor = {
  id: 'c-1',
  tenantId: DEFAULT_TENANT_ID,
  myLevel: 'editor' as const,
  canDelete: false,
};
const viewer = {
  id: 'c-1',
  tenantId: DEFAULT_TENANT_ID,
  myLevel: 'viewer' as const,
  canDelete: false,
};

const pipelineAction = (overrides: Partial<TypeAction> = {}): TypeAction => ({
  id: 'export',
  labelKey: 'x',
  requires: 'collections:read',
  target: { kind: 'pipeline', pipelineId: 'p-1', input: 'collection' },
  ...overrides,
});

describe('holdsPermission', () => {
  it('asks CASL with the caller level on the collection', () => {
    expect(holdsPermission(can, editor, 'collections:update')).toBe(true);
    expect(holdsPermission(can, viewer, 'collections:update')).toBe(false);
  });

  it('fails closed for a permission with no frontend subject', () => {
    expect(holdsPermission(can, editor, 'unknown-thing:read')).toBe(false);
    expect(holdsPermission(can, editor, 'not-a-permission')).toBe(false);
  });
});

describe('missingPermission', () => {
  it('names the permission the action requires', () => {
    const action = pipelineAction({ requires: 'collections:update' });
    expect(missingPermission(can, viewer, action, 'toolbar')).toBe('collections:update');
    expect(missingPermission(can, editor, action, 'toolbar')).toBeNull();
  });

  it('also requires items:list for the item slots', () => {
    const noItems = createAbilityFor(createUser({ scopes: ['collections:read'] }));
    const canNoItems = (a: string, s: object) => noItems.can(a as never, s as never);
    const action = pipelineAction();
    expect(missingPermission(canNoItems, editor, action, 'toolbar')).toBeNull();
    expect(missingPermission(canNoItems, editor, action, 'bulkBar')).toBe('collections.items:list');
  });
});

describe('needsSelection', () => {
  it('is true for item slots and for an items input, false for a link', () => {
    expect(needsSelection(pipelineAction(), 'toolbar')).toBe(false);
    expect(needsSelection(pipelineAction(), 'bulkBar')).toBe(true);
    expect(needsSelection(pipelineAction(), 'itemMenu')).toBe(true);
    expect(
      needsSelection(
        pipelineAction({ target: { kind: 'pipeline', pipelineId: 'p', input: 'items' } }),
        'toolbar'
      )
    ).toBe(true);
    expect(
      needsSelection(pipelineAction({ target: { kind: 'link', route: '/x' } }), 'bulkBar')
    ).toBe(false);
  });
});

describe('resolveSlot', () => {
  it('disables with a permission reason, then a selection reason, else enables', () => {
    const actions = [
      pipelineAction({ id: 'a', requires: 'collections:update' }),
      pipelineAction({ id: 'b' }),
    ];
    const forViewer = resolveSlot(actions, 'bulkBar', viewer, can, []);
    expect(forViewer[0]).toMatchObject({ isDisabled: true, reason: 'permission' });
    expect(forViewer[1]).toMatchObject({ isDisabled: true, reason: 'selection' });

    const ready = resolveSlot(actions, 'bulkBar', editor, can, ['ASSET#1']);
    expect(ready.every((entry) => !entry.isDisabled)).toBe(true);
  });
});

describe('links', () => {
  it('accepts only in-app paths', () => {
    expect(isInternalRoute('/collections/all')).toBe(true);
    expect(isInternalRoute('//evil.test/x')).toBe(false);
    expect(isInternalRoute('https://evil.test')).toBe(false);
    expect(isInternalRoute('relative')).toBe(false);
  });

  it('fills the collection id placeholder', () => {
    expect(linkPath('/collections/{collectionId}/x', 'a b')).toBe('/collections/a%20b/x');
  });
});
