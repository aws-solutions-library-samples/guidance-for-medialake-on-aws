import { describe, it, expect } from 'vitest';
import {
  getTypeSuggestions,
  getKeySuggestions,
  getDefaultKeyPolicy,
  isKeySearchable,
  isDormant,
  buildResolverPath,
} from '../contract';
import type { CapabilitiesDocument } from '../types';

const DOC: CapabilitiesDocument = {
  resolvableTypes: {
    person: {
      kind: 'entityType',
      displayName: 'Person',
      pluralDisplayName: 'People',
      displayField: 'fullName',
      defaultKeyPolicy: ['slug', 'name'],
      resolver: { service: 'entity', endpointTemplate: 'entities?type=person&q={value}' },
      keys: {
        id: { match: ['exact'], type: 'string' },
        name: { match: ['exact'], searchable: true, type: 'string' },
        slug: { match: ['exact'], type: 'string' },
      },
    },
    asset: {
      kind: 'resourceFamily',
      displayName: 'Asset',
      displayField: 'title',
      defaultKeyPolicy: ['title'],
      resolver: { service: 'search', endpointTemplate: 'search?q={value}' },
      keys: { title: { searchable: true, type: 'string' } },
    },
    location: {
      kind: 'entityType',
      displayName: 'Location',
      deprecated: true,
      resolver: { service: 'entity', endpointTemplate: 'entities?type=location&q={value}' },
      keys: { name: { type: 'string' } },
    },
    collection: {
      kind: 'resourceFamily',
      displayName: 'Collection',
      resolver: { service: 'search', endpointTemplate: null },
      keys: {},
    },
  },
};

describe('getTypeSuggestions', () => {
  it('groups entity types vs resource families and flags selectability', () => {
    const all = getTypeSuggestions(DOC);
    const person = all.find((s) => s.token === 'person')!;
    const asset = all.find((s) => s.token === 'asset')!;
    const location = all.find((s) => s.token === 'location')!;
    const collection = all.find((s) => s.token === 'collection')!;

    expect(person.group).toBe('entityType');
    expect(asset.group).toBe('resourceFamily');
    expect(person.selectable).toBe(true);

    // Deprecated type is listed but not selectable.
    expect(location.deprecated).toBe(true);
    expect(location.selectable).toBe(false);

    // Dormant type (resolver endpointTemplate=null) listed, not selectable.
    expect(collection.dormant).toBe(true);
    expect(collection.selectable).toBe(false);
  });

  it('filters by query fragment on token or display name', () => {
    const matches = getTypeSuggestions(DOC, 'per');
    expect(matches.map((s) => s.token)).toEqual(['person']);
  });

  it('returns nothing without a document (no hardcoded fallback)', () => {
    expect(getTypeSuggestions(undefined)).toEqual([]);
  });
});

describe('getKeySuggestions', () => {
  it('lists keys from the type keys map and flags defaults + searchable', () => {
    const keys = getKeySuggestions(DOC, 'person');
    const name = keys.find((k) => k.key === 'name')!;
    const slug = keys.find((k) => k.key === 'slug')!;
    expect(name.searchable).toBe(true);
    expect(slug.isDefault).toBe(true); // slug is defaultKeyPolicy[0]
    expect(name.isDefault).toBe(true); // name is defaultKeyPolicy[1]
  });

  it('filters by fragment', () => {
    expect(getKeySuggestions(DOC, 'person', 'sl').map((k) => k.key)).toEqual(['slug']);
  });
});

describe('getDefaultKeyPolicy / isKeySearchable / isDormant', () => {
  it('returns the ordered default-key policy', () => {
    expect(getDefaultKeyPolicy(DOC, 'person')).toEqual(['slug', 'name']);
  });

  it('reports key searchability', () => {
    expect(isKeySearchable(DOC, 'person', 'name')).toBe(true);
    expect(isKeySearchable(DOC, 'person', 'slug')).toBe(false);
  });

  it('treats a null resolver template as dormant', () => {
    expect(isDormant(DOC.resolvableTypes!.collection)).toBe(true);
    expect(isDormant(DOC.resolvableTypes!.person)).toBe(false);
  });
});

describe('buildResolverPath', () => {
  it('fills {type}/{value} url-encoded from the endpoint template (no hardcoded route)', () => {
    const path = buildResolverPath(DOC.resolvableTypes!.person.resolver, {
      type: 'person',
      key: 'name',
      value: 'Ted Calder',
    });
    expect(path).toBe('entities?type=person&q=Ted%20Calder');
  });

  it('builds the free-text search path for the asset resource family', () => {
    const path = buildResolverPath(DOC.resolvableTypes!.asset.resolver, {
      type: 'asset',
      key: 'title',
      value: 'launch master',
    });
    expect(path).toBe('search?q=launch%20master');
  });

  it('still fills a {key} placeholder when a template reintroduces one', () => {
    const path = buildResolverPath(
      { endpointTemplate: 'resolve/{type}?{key}={value}' },
      { type: 'asset', key: 'title', value: 'a b' }
    );
    expect(path).toBe('resolve/asset?title=a%20b');
  });

  it('returns null for a dormant resolver', () => {
    expect(
      buildResolverPath(DOC.resolvableTypes!.collection.resolver, {
        type: 'collection',
        key: 'id',
        value: 'x',
      })
    ).toBeNull();
  });
});
