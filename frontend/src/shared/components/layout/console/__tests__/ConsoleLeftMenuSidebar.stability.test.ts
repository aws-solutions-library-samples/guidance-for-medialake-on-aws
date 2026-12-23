import { describe, expect, it } from 'vitest';
import {
  activeLaneItemPath,
  getLaneCollapseStorageKey,
  isPathWithinBoundary,
  laneSectionIdsFor,
  loadLaneCollapseState,
  longestMatchingPath,
  railItemsFor,
  sanitizeLaneCollapseState,
  visibleLaneItemCount,
} from '../ConsoleLeftMenuSidebar';
import { gateApiKeys } from '@/features/tenants/hooks/useApiKeysEnabled';

describe('lane persistence validation', () => {
  it.each([null, [], 'collapsed', 1, true])('discards non-plain state: %j', (value) => {
    expect(sanitizeLaneCollapseState(value)).toEqual({});
  });

  it('retains only known namespaced boolean group keys', () => {
    expect(
      sanitizeLaneCollapseState({
        'settings:general': true,
        'platform:platform-health': false,
        'metadata:metadata-schema': true,
        // The Schema section's old key: Schema is a group of Metadata now.
        'schema:schema-author': true,
        general: true,
        'settings:unknown': true,
        'workflows:pipelines': 'yes',
      })
    ).toEqual({
      'settings:general': true,
      'platform:platform-health': false,
      'metadata:metadata-schema': true,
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
  // What the rail matches on: each item's section prefix. The collections list is
  // `/collections` itself; Review owns the identity screen.
  const paths = ['/', '/assets', '/collections', '/metadata', '/review'];

  it('keeps a section lit on its detail routes', () => {
    expect(longestMatchingPath('/assets/asset-1', paths)).toBe('/assets');
  });

  it('lights Metadata on entities and on every schema page', () => {
    expect(longestMatchingPath('/metadata/entities', paths)).toBe('/metadata');
    expect(longestMatchingPath('/metadata/entities/entity-1', paths)).toBe('/metadata');
    expect(longestMatchingPath('/metadata/schema/blocks/block-1', paths)).toBe('/metadata');
  });

  it('lights Collections on every collections page', () => {
    expect(longestMatchingPath('/collections', paths)).toBe('/collections');
    expect(longestMatchingPath('/collections/types', paths)).toBe('/collections');
    expect(longestMatchingPath('/collections/orphaned', paths)).toBe('/collections');
    expect(longestMatchingPath('/collections/collection-1', paths)).toBe('/collections');
  });

  it('lights Review on a review and on the identity screen', () => {
    expect(longestMatchingPath('/review/identity', paths)).toBe('/review');
    expect(longestMatchingPath('/review/review-1', paths)).toBe('/review');
  });

  it('lights Home only on the exact root', () => {
    expect(longestMatchingPath('/', paths)).toBe('/');
    expect(longestMatchingPath('/search', paths)).toBeUndefined();
  });
});

describe('collections lane', () => {
  const allowAll = () => true;
  const readOnly = (action: string, subject: string) =>
    action === 'read' && subject === 'Collection';
  const typesToo = (action: string, subject: string) =>
    readOnly(action, subject) || (action === 'list' && subject === 'CollectionType');

  it('holds the list and the two administration pages', () => {
    expect(visibleLaneItemCount('collections', allowAll)).toBe(3);
  });

  it('gives no lane to a user who can only open the list', () => {
    expect(visibleLaneItemCount('collections', readOnly)).toBe(1);
    expect(laneSectionIdsFor(readOnly)).not.toContain('collections');
  });

  it('opens a lane as soon as a second page is visible', () => {
    expect(visibleLaneItemCount('collections', typesToo)).toBe(2);
    expect(laneSectionIdsFor(typesToo)).toContain('collections');
  });

  it('keeps a lane for every section an administrator had one for', () => {
    expect(laneSectionIdsFor(allowAll)).toEqual(
      expect.arrayContaining(['workflows', 'collections', 'settings', 'platform', 'metadata'])
    );
  });

  it('still reaches Types for someone who may list types but not read collections', () => {
    const typesOnly = (action: string, subject: string) =>
      action === 'list' && subject === 'CollectionType';
    const item = railItemsFor(typesOnly).find((candidate) => candidate.id === 'collections');
    expect(item).toMatchObject({
      labelKey: 'navigation:COLLECTIONS',
      path: '/collections/types',
      sectionPath: '/collections',
    });
    // One page, so no lane: the rail item is the way in.
    expect(laneSectionIdsFor(typesOnly)).not.toContain('collections');
  });

  it('still reaches Orphaned for a collections administrator who cannot read the list', () => {
    const adminOnly = (action: string, subject: string) =>
      action === 'admin' && subject === 'Collection';
    expect(railItemsFor(adminOnly).find((item) => item.id === 'collections')?.path).toBe(
      '/collections/orphaned'
    );
  });

  it('hides Collections from someone who can open none of its pages', () => {
    const none = () => false;
    expect(railItemsFor(none).map((item) => item.id)).not.toContain('collections');
  });

  it('counts nothing for a section with no lane', () => {
    expect(visibleLaneItemCount('review', allowAll)).toBe(0);
    expect(laneSectionIdsFor(allowAll)).not.toContain('review');
  });
});

describe('metadata section', () => {
  const allowAll = () => true;
  const entitiesOnly = (action: string, subject: string) =>
    action === 'read' && subject === 'Entity';
  const schemaOnly = (action: string, subject: string) => action === 'read' && subject === 'Schema';
  const neither = (action: string, subject: string) => action === 'read' && subject === 'Asset';
  const rail = (can: (action: string, subject: string) => boolean) =>
    railItemsFor(can).find((item) => item.id === 'metadata');

  it('is one rail item, not Entities and Schema side by side', () => {
    const ids = railItemsFor(allowAll).map((item) => item.id);
    expect(ids).toContain('metadata');
    expect(ids).not.toContain('entities');
    expect(ids).not.toContain('schema');
  });

  it('opens a lane with Entities and the two schema pages for someone who has both', () => {
    expect(visibleLaneItemCount('metadata', allowAll)).toBe(3);
    expect(laneSectionIdsFor(allowAll)).toContain('metadata');
    expect(rail(allowAll)).toMatchObject({
      labelKey: 'navigation:METADATA',
      path: '/metadata/entities',
      sectionPath: '/metadata',
    });
  });

  it('is the Entities item, with no lane, for someone who can only read entities', () => {
    expect(laneSectionIdsFor(entitiesOnly)).not.toContain('metadata');
    expect(rail(entitiesOnly)).toMatchObject({
      labelKey: 'navigation:SECONDARY.ENTITIES',
      path: '/metadata/entities',
    });
  });

  it('keeps its own name and a schema-only lane for someone who can only read schema', () => {
    expect(visibleLaneItemCount('metadata', schemaOnly)).toBe(2);
    expect(laneSectionIdsFor(schemaOnly)).toContain('metadata');
    expect(rail(schemaOnly)?.labelKey).toBe('navigation:METADATA');
  });

  it('links a schema-only user to Fields, never to the entities they cannot open', () => {
    expect(rail(schemaOnly)?.path).toBe('/metadata/schema/fields');
  });

  it('is hidden from someone who can read neither', () => {
    expect(rail(neither)).toBeUndefined();
  });

  it('leaves permission-gated items as they were', () => {
    const ids = railItemsFor(neither).map((item) => item.id);
    expect(ids).toEqual(['home', 'assets']);
    // Collections keeps its own name with one visible lane item: it does not take over.
    const readCollections = (action: string, subject: string) =>
      action === 'read' && subject === 'Collection';
    expect(railItemsFor(readCollections).find((item) => item.id === 'collections')).toMatchObject({
      labelKey: 'navigation:COLLECTIONS',
      path: '/collections',
      sectionPath: '/collections',
    });
  });

  it('lights Fields on the schema landing page, which no item path matches', () => {
    const items = [
      { path: '/metadata/entities' },
      { path: '/metadata/schema/fields', sectionDefault: true },
      { path: '/metadata/schema/blocks' },
    ];
    expect(activeLaneItemPath('/metadata/schema', items)).toBe('/metadata/schema/fields');
    expect(activeLaneItemPath('/metadata/entities/entity-1', items)).toBe('/metadata/entities');
    expect(activeLaneItemPath('/metadata/schema/blocks/b-1', items)).toBe(
      '/metadata/schema/blocks'
    );
  });
});

describe('lane active item', () => {
  const items = [
    { path: '/collections', sectionDefault: true },
    { path: '/collections/types' },
    { path: '/collections/orphaned' },
  ];

  it('lights the page a route is on', () => {
    // Types and Orphaned sit under the list's own address; the longer path wins.
    expect(activeLaneItemPath('/collections/types', items)).toBe('/collections/types');
    expect(activeLaneItemPath('/collections/orphaned', items)).toBe('/collections/orphaned');
    expect(activeLaneItemPath('/collections', items)).toBe('/collections');
  });

  it('lights the list on a collection page', () => {
    expect(activeLaneItemPath('/collections/collection-1', items)).toBe('/collections');
  });

  it('lights nothing when no item matches and none is the default', () => {
    expect(
      activeLaneItemPath('/settings/unknown', [{ path: '/settings/general' }])
    ).toBeUndefined();
  });

  it('still picks the most specific path over a section root', () => {
    const settings = [{ path: '/settings' }, { path: '/settings/users' }];
    expect(activeLaneItemPath('/settings/users', settings)).toBe('/settings/users');
    expect(activeLaneItemPath('/settings', settings)).toBe('/settings');
  });
});

describe('API keys entry while the tenant has API keys off', () => {
  const everything = () => true;

  it('drops one settings lane item, the API keys page', () => {
    const on = visibleLaneItemCount('settings', gateApiKeys(everything, true));
    const off = visibleLaneItemCount('settings', gateApiKeys(everything, false));
    expect(off).toBe(on - 1);
  });
});
