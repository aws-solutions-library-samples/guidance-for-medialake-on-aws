import { describe, expect, it } from 'vitest';
import {
  getLaneCollapseStorageKey,
  isPathWithinBoundary,
  loadLaneCollapseState,
  longestMatchingPath,
  sanitizeLaneCollapseState,
} from '../LeftMenuSidebar';

describe('lane persistence validation', () => {
  it.each([null, [], 'collapsed', 1, true])('discards non-plain state: %j', (value) => {
    expect(sanitizeLaneCollapseState(value)).toEqual({});
  });

  it('retains only known namespaced boolean group keys', () => {
    expect(
      sanitizeLaneCollapseState({
        'settings:general': true,
        'platform:platform-health': false,
        'schema:schema-author': true,
        general: true,
        'settings:unknown': true,
        'workflows:pipelines': 'yes',
      })
    ).toEqual({
      'settings:general': true,
      'platform:platform-health': false,
      'schema:schema-author': true,
    });
  });

  it('loads only the current user and tenant scope and discards the legacy global value', () => {
    const firstKey = getLaneCollapseStorageKey('user-1', 'tenant-1')!;
    const secondKey = getLaneCollapseStorageKey('user-1', 'tenant-2')!;
    localStorage.setItem(
      'medialake:lane-groups-collapsed',
      JSON.stringify({ 'settings:general': true })
    );
    localStorage.setItem(firstKey, JSON.stringify({ 'settings:general': true }));
    localStorage.setItem(secondKey, JSON.stringify({ 'platform:platform-health': true }));

    expect(loadLaneCollapseState(localStorage, firstKey)).toEqual({ 'settings:general': true });
    expect(loadLaneCollapseState(localStorage, secondKey)).toEqual({
      'platform:platform-health': true,
    });
    expect(localStorage.getItem('medialake:lane-groups-collapsed')).toBeNull();
    expect(loadLaneCollapseState(localStorage, null)).toEqual({});
  });
});

describe('lane route boundaries', () => {
  it('includes Schema routes at exact path boundaries', () => {
    expect(isPathWithinBoundary('/metadata/schema', '/metadata/schema')).toBe(true);
    expect(isPathWithinBoundary('/metadata/schema/fields', '/metadata/schema')).toBe(true);
  });

  it('excludes near prefixes', () => {
    expect(isPathWithinBoundary('/metadata/schema2', '/metadata/schema')).toBe(false);
    expect(isPathWithinBoundary('/settings-old', '/settings')).toBe(false);
    expect(isPathWithinBoundary('/workflows2', '/workflows')).toBe(false);
  });

  it('preserves case-sensitive router semantics while enforcing segment boundaries', () => {
    expect(isPathWithinBoundary('/METADATA/SCHEMA/FIELDS', '/metadata/schema')).toBe(false);
    expect(isPathWithinBoundary('/SETTINGS-OLD', '/settings')).toBe(false);
  });
});

describe('primary rail active item', () => {
  const paths = [
    '/',
    '/assets',
    '/metadata/entities',
    '/metadata/schema',
    '/review',
    '/review/identity',
  ];

  it('keeps a section lit on its detail routes', () => {
    expect(longestMatchingPath('/metadata/entities/entity-1', paths)).toBe('/metadata/entities');
    expect(longestMatchingPath('/assets/asset-1', paths)).toBe('/assets');
  });

  it('gives a nested item its own routes instead of its parent', () => {
    expect(longestMatchingPath('/review/identity', paths)).toBe('/review/identity');
    expect(longestMatchingPath('/review/review-1', paths)).toBe('/review');
  });

  it('lights Home only on the exact root', () => {
    expect(longestMatchingPath('/', paths)).toBe('/');
    expect(longestMatchingPath('/search', paths)).toBeUndefined();
  });
});
