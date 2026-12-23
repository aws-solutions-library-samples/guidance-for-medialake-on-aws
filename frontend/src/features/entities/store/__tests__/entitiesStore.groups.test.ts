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
  window.localStorage.clear();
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

  describe('remembered across a reload', () => {
    const KEY = 'ml.entities.collapsedGroups';

    async function reload() {
      vi.resetModules();
      store = await import('../entitiesStore');
    }

    it('restores the collapsed groups when the store is created', async () => {
      window.localStorage.setItem(KEY, JSON.stringify(['person', 'location']));
      await reload();
      expect([...collapsed()].sort()).toEqual(['location', 'person']);
    });

    it('writes the set as an array on every toggle', () => {
      const actions = getActions();
      actions.toggleGroupCollapsed('person');
      expect(JSON.parse(window.localStorage.getItem(KEY) ?? 'null')).toEqual(['person']);
      actions.toggleGroupCollapsed('person');
      expect(JSON.parse(window.localStorage.getItem(KEY) ?? 'null')).toEqual([]);
    });

    it('survives a reload end to end, and keeps an id for a type it does not know', async () => {
      getActions().toggleGroupCollapsed('retired-type');
      getActions().toggleGroupCollapsed('person');
      await reload();
      expect([...collapsed()].sort()).toEqual(['person', 'retired-type']);
    });

    it.each([
      ['not JSON', '{oops'],
      ['not an array', '{"person":true}'],
      ['a bare string', '"person"'],
    ])('ignores a corrupt value (%s)', async (_label, raw) => {
      window.localStorage.setItem(KEY, raw);
      await reload();
      expect(collapsed().size).toBe(0);
      // And the next toggle overwrites it with something valid.
      getActions().toggleGroupCollapsed('person');
      expect(JSON.parse(window.localStorage.getItem(KEY) ?? 'null')).toEqual(['person']);
    });

    it('drops entries that are not type ids', async () => {
      window.localStorage.setItem(KEY, JSON.stringify(['person', 3, null, '', { a: 1 }]));
      await reload();
      expect([...collapsed()]).toEqual(['person']);
    });

    it('still works when storage is unavailable', async () => {
      const getItem = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
        throw new Error('blocked');
      });
      const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
        throw new Error('blocked');
      });
      try {
        await reload();
        expect(collapsed().size).toBe(0);
        getActions().toggleGroupCollapsed('person');
        expect([...collapsed()]).toEqual(['person']);
      } finally {
        getItem.mockRestore();
        setItem.mockRestore();
      }
    });
  });
});
