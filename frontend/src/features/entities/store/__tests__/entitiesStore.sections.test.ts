/**
 * Section-expansion regression tests.
 *
 * Entity cards render only inside an EXPANDED section. The default-expanded set
 * used to be hardcoded to `['person', 'interview']` — legacy slugs that may hold
 * no entities (or not exist at all), so every tenant-authored type's section
 * stayed collapsed and the screen looked empty even after the list loaded.
 * Expansion is now seeded from the data, one-shot per section id so a
 * deliberate collapse survives refetches.
 *
 * The store is module-level singleton state (including the `seededSections`
 * bookkeeping), so each test re-imports it to get a pristine instance — that is
 * also the only honest way to assert the INITIAL expanded set.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderHook } from '@testing-library/react';

type StoreModule = typeof import('../entitiesStore');

let store: StoreModule;

/** The actions object is created once per store instance. */
function getActions() {
  return renderHook(() => store.useEntitiesActions()).result.current;
}

/** Current expanded set (read fresh — actions mutate the store, not React state). */
function expanded(): Set<string> {
  return renderHook(() => store.useExpandedSections()).result.current;
}

beforeEach(async () => {
  vi.resetModules();
  store = await import('../entitiesStore');
});

describe('entities store — section expansion', () => {
  it('starts with NO expanded sections (no hardcoded slugs)', () => {
    // The old default was Set(['person', 'interview']) — expansion must come
    // from the data, not from slugs that may hold nothing or not exist.
    expect([...expanded()]).toEqual([]);
  });

  it('seeds the section ids it is given (the ones that have entities)', () => {
    getActions().seedExpandedSections(['character-115232']);
    expect(expanded().has('character-115232')).toBe(true);
  });

  it('does not re-expand a section the user collapsed after seeding', () => {
    const actions = getActions();
    actions.seedExpandedSections(['character-115232']);
    actions.toggleSection('character-115232'); // user collapses it

    // A refetch seeds the same id again — it must stay collapsed.
    actions.seedExpandedSections(['character-115232']);

    expect(expanded().has('character-115232')).toBe(false);
  });

  it('seeds a newly populated section on a later refetch', () => {
    const actions = getActions();
    actions.seedExpandedSections(['character-115232']);
    actions.seedExpandedSections(['character-115232', 'person']);

    expect(expanded().has('person')).toBe(true);
    expect(expanded().has('character-115232')).toBe(true);
  });

  it('ignores empty ids', () => {
    getActions().seedExpandedSections(['']);
    expect([...expanded()]).toEqual([]);
  });

  it('expandAllSections takes the real type ids', () => {
    getActions().expandAllSections(['a', 'b', '__other__']);
    expect([...expanded()].sort()).toEqual(['__other__', 'a', 'b']);
  });

  it('collapseAllSections clears expansion and a refetch does not undo it', () => {
    const actions = getActions();
    actions.seedExpandedSections(['x']);
    actions.collapseAllSections();
    actions.seedExpandedSections(['x']);
    expect(expanded().has('x')).toBe(false);
  });
});
