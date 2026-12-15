import { describe, expect, it } from 'vitest';
import { refKey } from '@/shared/types/ref';
import en from '@/i18n/locales/en/collections.json';
import fr from '@/i18n/locales/fr/collections.json';
import { displayOf, searchHitToGridItem, toGridItem } from '../gridItems';
import { describeExtent, formatClock, itemRefOf, refFromKey, segmentSeconds } from '../itemRef';
import { dropAtEnd, dropBefore, stepNeighbours } from '../reorder';
import type { CollectionItemListEntry } from '../../types';

const entry = (refKeyValue: string, over: Partial<CollectionItemListEntry> = {}) =>
  ({
    collectionId: 'c1',
    kind: 'asset',
    refKey: refKeyValue,
    refId: 'a1',
    orderKey: 'a',
    inclusions: { manual: {} },
    excluded: false,
    itemVersion: 1,
    ...over,
  }) as CollectionItemListEntry;

describe('refFromKey', () => {
  it('reads an asset and an entity', () => {
    expect(refFromKey('ASSET#a1')).toEqual({ kind: 'asset', assetId: 'a1' });
    expect(refFromKey('ENTITY#e1')).toEqual({ kind: 'entity', entityId: 'e1' });
  });

  it('round-trips a time range segment through the canonical key', () => {
    const ref = refFromKey('ASEG#a1#T#0000000012500000#0000000018250000');
    expect(ref).not.toBeNull();
    expect(refKey(ref!)).toBe('ASEG#a1#T#0000000012500000#0000000018250000');
    expect(segmentSeconds(ref)).toEqual({ start: 12.5, end: 18.25 });
  });

  it('round-trips a point, a page range and a region', () => {
    for (const key of [
      'ASEG#a1#P#0000000003000000',
      'ASEG#a1#G#000003#000004',
      'ASEG#a1#R#0100000#0200000#0300000#0250000#-',
      'ASEG#a1#R#0100000#0200000#0300000#0250000#0000000008000000',
    ]) {
      const ref = refFromKey(key);
      expect(ref, key).not.toBeNull();
      expect(refKey(ref!)).toBe(key);
    }
  });

  it('refuses a key it does not know', () => {
    expect(refFromKey('NOPE#x')).toBeNull();
    expect(refFromKey('ASEG#a1#T#5#5')).toBeNull();
  });
});

describe('itemRefOf', () => {
  it('prefers the ref the list returned over the key', () => {
    const ref = { kind: 'asset', assetId: 'from-list' } as const;
    expect(itemRefOf({ refKey: 'ASSET#from-key', ref })).toBe(ref);
  });
});

describe('describeExtent', () => {
  it('formats a range, a point and pages', () => {
    expect(describeExtent(refFromKey('ASEG#a1#T#0000000065000000#0000003725000000'))).toBe(
      '1:05–1:02:05'
    );
    expect(describeExtent(refFromKey('ASEG#a1#P#0000000003000000'))).toBe('0:03');
    expect(describeExtent(refFromKey('ASEG#a1#G#000003#000004'))).toBe('pp. 3–4');
    expect(describeExtent(refFromKey('ASSET#a1'))).toBeNull();
  });

  it('formats clock times', () => {
    expect(formatClock(5)).toBe('0:05');
    expect(formatClock(3600)).toBe('1:00:00');
  });
});

describe('reorder neighbours', () => {
  const keys = ['a', 'b', 'c', 'd'];

  it('drops before a target between its new neighbours', () => {
    expect(dropBefore(keys, 'd', 'b')).toEqual({ after: 'a', before: 'b' });
    expect(dropBefore(keys, 'a', 'c')).toEqual({ after: 'b', before: 'c' });
  });

  it('drops before the first item with no predecessor', () => {
    expect(dropBefore(keys, 'c', 'a')).toEqual({ after: null, before: 'a' });
  });

  it('does nothing for itself or the slot it already holds', () => {
    expect(dropBefore(keys, 'b', 'b')).toBeNull();
    expect(dropBefore(keys, 'a', 'b')).toBeNull();
    expect(dropBefore(keys, 'x', 'b')).toBeNull();
  });

  it('drops at the end after the last remaining item', () => {
    expect(dropAtEnd(keys, 'a')).toEqual({ after: 'd', before: null });
    expect(dropAtEnd(keys, 'd')).toBeNull();
  });

  it('steps one place for the keyboard and stops at the edges', () => {
    expect(stepNeighbours(keys, 'c', -1)).toEqual({ after: 'a', before: 'b' });
    expect(stepNeighbours(keys, 'b', 1)).toEqual({ after: 'c', before: 'd' });
    expect(stepNeighbours(keys, 'a', -1)).toBeNull();
    expect(stepNeighbours(keys, 'd', 1)).toBeNull();
    expect(stepNeighbours(keys, 'a', 1)).toEqual({ after: 'b', before: 'c' });
  });
});

describe('grid items', () => {
  it('marks an item added only by a rule', () => {
    expect(toGridItem(entry('ASSET#a1', { inclusions: { 'rule:r1': {} } })).fromRule).toBe(true);
    expect(
      toGridItem(entry('ASSET#a1', { inclusions: { manual: {}, 'rule:r1': {} } })).fromRule
    ).toBe(false);
  });

  it('names a no-access item without leaking its id', () => {
    const item = toGridItem(entry('ASSET#secret-id', { refId: 'secret-id' }));
    const shown = displayOf(item, { state: 'no_access' });
    expect(shown.state).toBe('no_access');
    expect(shown.imageUrl).toBeUndefined();
  });

  it('maps a search hit of an asset to a found grid item', () => {
    const item = searchHitToGridItem({
      documentKind: 'asset',
      assetId: 'a9',
      title: 'Harbour',
      thumbnailPath: '/t.jpg',
    } as never);
    expect(item.refKey).toBe('ASSET#a9');
    expect(displayOf(item, item.hydrated)).toMatchObject({ name: 'Harbour', state: 'found' });
  });
});

describe('collections i18n', () => {
  const keys = (value: unknown, prefix = ''): string[] =>
    value && typeof value === 'object'
      ? Object.entries(value).flatMap(([k, v]) => keys(v, `${prefix}${k}.`))
      : [prefix.slice(0, -1)];

  it('has the same keys in English and French', () => {
    expect(keys(fr).sort()).toEqual(keys(en).sort());
  });
});
