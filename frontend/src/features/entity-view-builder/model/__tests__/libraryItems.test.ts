/**
 * The library gates, in BOTH directions, and the copy every row needs.
 *
 * - every row resolves to a registered component (a row can never add a section the
 *   renderer would degrade), and
 * - every registered component has a row (a widget cannot ship that no author can pick).
 */

import { describe, expect, it } from 'vitest';
import { COMPONENT_KEYS } from '@/features/entities/view-renderer';
import en from '@/i18n/locales/en/entities.json';
import fr from '@/i18n/locales/fr/entities.json';
import { libraryDescriptionKey, libraryGroupKey, componentLabelKey } from '../labelKeys';
import {
  LIBRARY_GROUPS,
  LIBRARY_ITEMS,
  isLibraryDragId,
  libraryDragId,
  libraryItemFromDragId,
  libraryItemsIn,
} from '../libraryItems';

function lookup(doc: unknown, dotted: string): unknown {
  return dotted
    .split('.')
    .reduce<unknown>((node, key) => (node as Record<string, unknown> | undefined)?.[key], doc);
}

describe('the library gates', () => {
  it('every row resolves to a registered component', () => {
    for (const item of LIBRARY_ITEMS) expect(COMPONENT_KEYS).toContain(item.component);
  });

  it('every registered component has a row, exactly one', () => {
    const offered = LIBRARY_ITEMS.map((item) => item.component);
    expect([...offered].sort()).toEqual([...COMPONENT_KEYS].sort());
    expect(new Set(offered).size).toBe(offered.length);
  });

  it('row ids are unique, so a drag id names exactly one row', () => {
    const ids = LIBRARY_ITEMS.map((item) => item.id);
    expect(new Set(ids).size).toBe(ids.length);
    for (const item of LIBRARY_ITEMS) {
      expect(isLibraryDragId(libraryDragId(item))).toBe(true);
      expect(libraryItemFromDragId(libraryDragId(item))).toBe(item);
    }
    expect(libraryItemFromDragId('library:nope')).toBeNull();
    expect(libraryItemFromDragId('section:x')).toBeNull();
  });
});

describe('the groups', () => {
  it('every row is in a declared group, and every group has rows', () => {
    for (const item of LIBRARY_ITEMS) expect(LIBRARY_GROUPS).toContain(item.group);
    for (const group of LIBRARY_GROUPS) expect(libraryItemsIn(group).length).toBeGreaterThan(0);
  });

  it('the flat list is already in display order: groups in order, rows authored within', () => {
    const order = LIBRARY_ITEMS.map((item) => LIBRARY_GROUPS.indexOf(item.group));
    expect(order).toEqual([...order].sort((a, b) => a - b));
  });

  it('keeps the most-used widget first inside its group', () => {
    expect(libraryItemsIn('details')[0].component).toBe('metadata-table');
    expect(libraryItemsIn('media')[0].component).toBe('asset-gallery');
    expect(libraryItemsIn('relationships')[0].component).toBe('relationship-list');
    expect(libraryItemsIn('time-place')[0].component).toBe('timeline');
  });

  it('places the new widgets where an author looks for them', () => {
    expect(libraryItemsIn('details').map((item) => item.component)).toContain('facts-strip');
    expect(libraryItemsIn('time-place').map((item) => item.component)).toContain('segment-bar');
  });
});

describe('the copy', () => {
  it.each([
    ['en', en],
    ['fr', fr],
  ])('%s has a label and a description for every component, and a heading per group', (_, doc) => {
    for (const component of COMPONENT_KEYS) {
      expect(typeof lookup(doc, componentLabelKey(component))).toBe('string');
      const description = lookup(doc, libraryDescriptionKey(component));
      expect(typeof description).toBe('string');
      expect((description as string).length).toBeGreaterThan(0);
    }
    for (const group of LIBRARY_GROUPS) {
      expect(typeof lookup(doc, libraryGroupKey(group))).toBe('string');
    }
  });
});
