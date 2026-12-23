/**
 * The resolver (requirement 6): last-used Space that handles the kind, else Library, else
 * Console, else nowhere. A link into a Space the user cannot open resolves the same way.
 */
import { describe, expect, it } from 'vitest';
import {
  resolveResource,
  resourceFromRootPath,
  resourceFromSubpath,
  resourceHref,
  type ResolveInput,
} from '../resource';

const kinds = ['asset', 'collection', 'entity'] as const;
const library = {
  id: 'library',
  handles: [
    { kind: 'asset', route: '/s/library/assets/$assetId' },
    { kind: 'collection', route: '/s/library/collections/$collectionId' },
    { kind: 'entity', route: '/s/library/entities/$entityId' },
  ],
} as const;
const consoleSpace = {
  id: 'console',
  handles: [
    { kind: 'asset', route: '/assets/$assetId' },
    { kind: 'collection', route: '/collections/$collectionId' },
    { kind: 'entity', route: '/metadata/entities/$entityId' },
  ],
} as const;
const agents = { id: 'agents', handles: [] } as const;
const other = {
  id: 'photos',
  handles: [{ kind: 'asset', route: '/s/photos/a/$assetId' }],
} as const;

const input = (openable: string[], lastUsed?: string | null): ResolveInput => ({
  openable,
  manifests: [library, consoleSpace, agents, other],
  lastUsed,
});

describe('resolveResource', () => {
  it.each(kinds)('Library only: %s opens in Library', (kind) => {
    expect(resolveResource(kind, input(['library']))?.spaceId).toBe('library');
  });
  it.each(kinds)('Console only: %s opens in Console', (kind) => {
    expect(resolveResource(kind, input(['console']))?.spaceId).toBe('console');
  });
  it.each(kinds)('both, no last used: %s opens in Library', (kind) => {
    expect(resolveResource(kind, input(['console', 'library']))?.spaceId).toBe('library');
  });
  it('both, last used Console: Console', () => {
    expect(resolveResource('asset', input(['console', 'library'], 'console'))?.spaceId).toBe(
      'console'
    );
  });
  it('both, last used Library: Library', () => {
    expect(resolveResource('asset', input(['console', 'library'], 'library'))?.spaceId).toBe(
      'library'
    );
  });
  it('last used a Space that does not handle the kind: Library', () => {
    expect(
      resolveResource('asset', input(['agents', 'library', 'console'], 'agents'))?.spaceId
    ).toBe('library');
  });
  it('last used a Space the user cannot open: ignored', () => {
    expect(resolveResource('asset', input(['library'], 'console'))?.spaceId).toBe('library');
  });
  it('last used another Space that handles the kind wins over Library', () => {
    expect(resolveResource('asset', input(['library', 'photos'], 'photos'))?.spaceId).toBe(
      'photos'
    );
    expect(resolveResource('collection', input(['library', 'photos'], 'photos'))?.spaceId).toBe(
      'library'
    );
  });
  it('a user who can open nothing that handles the kind gets nowhere', () => {
    expect(resolveResource('asset', input(['agents']))).toBeNull();
    expect(resolveResource('asset', input([]))).toBeNull();
  });
  it('a named Space the user can open and that handles the kind is used first', () => {
    expect(
      resolveResource('asset', input(['library', 'photos'], 'library'), 'photos')?.spaceId
    ).toBe('photos');
  });
  it('a named Space the user cannot open resolves as without it', () => {
    expect(resolveResource('asset', input(['library'], null), 'photos')?.spaceId).toBe('library');
    expect(resolveResource('asset', input(['console'], null), 'library')?.spaceId).toBe('console');
  });
  it('a named Space that does not handle the kind resolves as without it', () => {
    expect(resolveResource('collection', input(['library', 'photos']), 'photos')?.spaceId).toBe(
      'library'
    );
  });
});

describe('resourceFromRootPath', () => {
  it.each([
    ['/assets/a1', { kind: 'asset', id: 'a1' }],
    ['/assets/a1/', { kind: 'asset', id: 'a1' }],
    ['/Assets/a%201', { kind: 'asset', id: 'a 1' }],
    ['/collections/c1', { kind: 'collection', id: 'c1' }],
    ['/metadata/entities/e1', { kind: 'entity', id: 'e1' }],
  ])('%s', (path, expected) => {
    expect(resourceFromRootPath(path)).toEqual(expected);
  });
  it.each([
    '/',
    '/assets',
    '/assets/duplicate-review',
    '/assets/a1/edit',
    '/collections',
    '/collections/types',
    '/collections/orphaned',
    '/metadata/entities',
    '/metadata/schema/fields',
    '/search',
    '/assets/%E0%A4%A',
  ])('%s is not a resource', (path) => {
    expect(resourceFromRootPath(path)).toBeNull();
  });
});

describe('resourceFromSubpath', () => {
  it.each([
    ['assets/a1', { kind: 'asset', id: 'a1' }],
    ['/collections/c1/', { kind: 'collection', id: 'c1' }],
    ['entities/e1', { kind: 'entity', id: 'e1' }],
    ['metadata/entities/e1', { kind: 'entity', id: 'e1' }],
  ])('%s', (path, expected) => {
    expect(resourceFromSubpath(path)).toEqual(expected);
  });
  it.each(['', 'assets', 'search', 'assets/a1/edit'])('%s is not a resource', (path) => {
    expect(resourceFromSubpath(path)).toBeNull();
  });
});

describe('resourceHref', () => {
  it('fills the one parameter and encodes the id', () => {
    expect(resourceHref('/s/library/assets/$assetId', 'a/b c')).toBe('/s/library/assets/a%2Fb%20c');
  });
});
