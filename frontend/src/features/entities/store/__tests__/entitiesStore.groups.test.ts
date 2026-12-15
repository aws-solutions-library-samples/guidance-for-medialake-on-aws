/**
 * Collapsed entity-type groups live in the store, not in component state, so
 * opening an entity and coming back to the list keeps what the user collapsed.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderHook } from '@testing-library/react';

type StoreModule = typeof import('../entitiesStore');

let store: StoreModule;

function getActions() {
  return renderHook(() => store.useEntitiesActions()).result.current;
}

function collapsed(): Set<string> {
  return renderHook(() => store.useCollapsedGroups()).result.current;
}

beforeEach(async () => {
  vi.resetModules();
  store = await import('../entitiesStore');
});

describe('entities store — collapsed groups', () => {
  it('starts with every group expanded', () => {
    expect(collapsed().size).toBe(0);
  });

  it('toggles a group collapsed and expanded again', () => {
    const actions = getActions();
    actions.toggleGroupCollapsed('person');
    expect([...collapsed()]).toEqual(['person']);
    actions.toggleGroupCollapsed('person');
    expect(collapsed().size).toBe(0);
  });

  it('keeps each group independent', () => {
    const actions = getActions();
    actions.toggleGroupCollapsed('person');
    actions.toggleGroupCollapsed('location');
    actions.toggleGroupCollapsed('person');
    expect([...collapsed()]).toEqual(['location']);
  });
});
