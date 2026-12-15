import { describe, expect, it } from 'vitest';
import { collectionKeys, collectionTypeKeys } from '../keys';
import { encodeRefKey, queryString } from '../http';

describe('collectionKeys', () => {
  it('nests everything about one collection under its detail key', () => {
    const scope = collectionKeys.scope('c-1');
    for (const key of [
      collectionKeys.items('c-1'),
      collectionKeys.itemsPage('c-1', { limit: 50, excluded: true }),
      collectionKeys.grants('c-1'),
      collectionKeys.rules('c-1'),
      collectionKeys.coverCredits('c-1'),
      collectionKeys.ancestors('c-1'),
      collectionKeys.movePreview('c-1', 'p-1'),
    ]) {
      expect(key.slice(0, scope.length)).toEqual([...scope]);
    }
  });

  it('keeps children, favorites and orphans out of the list prefix the factory patches', () => {
    const lists = collectionKeys.lists();
    for (const key of [
      collectionKeys.children('c-1'),
      collectionKeys.favorites(),
      collectionKeys.orphaned(),
      collectionKeys.byItem({ kind: 'asset', id: 'a-1' }),
    ]) {
      expect(key.slice(0, lists.length)).not.toEqual([...lists]);
    }
  });

  it('separates the main items page from the excluded one', () => {
    expect(collectionKeys.itemsPage('c-1', { excluded: false })).not.toEqual(
      collectionKeys.itemsPage('c-1', { excluded: true })
    );
    expect(collectionKeys.itemsPage('c-1')).toEqual(
      collectionKeys.itemsPage('c-1', { excluded: false })
    );
  });

  it('distinguishes children of different parents and by-item lookups of different items', () => {
    expect(collectionKeys.children('a')).not.toEqual(collectionKeys.children('b'));
    expect(collectionKeys.byItem({ kind: 'asset', id: 'x' })).not.toEqual(
      collectionKeys.byItem({ kind: 'entity', id: 'x' })
    );
  });

  it('keys hydration per kind and id, and per chunk', () => {
    expect(collectionKeys.hydration.entry('asset', 'x')).not.toEqual(
      collectionKeys.hydration.entry('entity', 'x')
    );
    expect(collectionKeys.hydration.chunk('asset', ['a', 'b'])).toEqual([
      'collections',
      'hydration',
      'chunk',
      'asset',
      'a',
      'b',
    ]);
  });

  it('filters are part of the list key', () => {
    expect(collectionKeys.list({ rootOnly: true })).not.toEqual(collectionKeys.list({}));
  });

  it('the one types hook has its own root, not a raw literal under another feature', () => {
    expect(collectionTypeKeys.all).toEqual(['collection-types']);
    expect(collectionTypeKeys.detail('t-1')).toEqual(['collection-types', 'detail', 't-1']);
  });
});

describe('request helpers', () => {
  it('percent-encodes a ref key, which contains #', () => {
    expect(encodeRefKey('ASSET#a-1')).toBe('ASSET%23a-1');
  });

  it('builds a query string and skips empty values', () => {
    expect(queryString({ limit: 50, cursor: undefined, search: '', rootOnly: true })).toBe(
      '?limit=50&rootOnly=true'
    );
    expect(queryString({ cursor: undefined })).toBe('');
  });
});
