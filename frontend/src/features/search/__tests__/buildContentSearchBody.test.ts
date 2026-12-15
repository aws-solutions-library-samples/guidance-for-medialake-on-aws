/**
 * buildContentSearchBody — the whole ``POST /search`` request contract.
 *
 * Tested as a pure function because a request body is the one thing a component test
 * cannot see: a key this builder omits is indistinguishable, from the UI's side, from a
 * server that ignored it. Both look like "the filter did nothing".
 *
 * Two properties matter most here and neither is visible on screen:
 *
 * 1. **Facets serialize generically, keyed by logical field ID.** Nothing hardcodes a
 *    facet list — the profile decides which facets exist, and the query builder resolves
 *    each id through the projection's activated bindings.
 * 2. **``mergeMoments`` is defeat-only.** A request may switch merging OFF (that is what
 *    makes the merge falsifiable), and must never claim to switch it on: a profile with
 *    merging disabled never had its span validated at publish.
 */
import { describe, it, expect } from 'vitest';
import { buildContentSearchBody, RAIL_TYPES } from '../api';
import type { SearchFilters, SearchSort } from '../types';

const sort: SearchSort = { field: 'relevance', order: 'desc' };

describe('buildContentSearchBody', () => {
  it('sends the query, sort, order and pageSize', () => {
    const body = buildContentSearchBody({ query: 'sunset' }, sort, 24);
    expect(body).toMatchObject({ q: 'sunset', sort: 'relevance', order: 'desc', pageSize: 24 });
  });

  it('trims the query and omits it entirely when blank', () => {
    expect(buildContentSearchBody({ query: '  sunset  ' }, sort, 24).q).toBe('sunset');
    // An omitted `q` is a browse. Sending `q: ""` would be a match-nothing term query on
    // some builders and a match-all on others — the absence has to be unambiguous.
    expect(buildContentSearchBody({ query: '   ' }, sort, 24)).not.toHaveProperty('q');
  });

  it('serializes every multiselect facet generically under filters.values', () => {
    const filters: SearchFilters = {
      query: '',
      facetValues: {
        'asset.assetType': ['video'],
        'content.documentKind': ['asset', 'segment'],
        // A minted field id nobody wrote code for: it must travel verbatim.
        'fld-tenant-shoot-day': ['day-3'],
      },
    };
    const body = buildContentSearchBody(filters, sort, 24);
    expect(body.filters?.values).toEqual({
      'asset.assetType': ['video'],
      'content.documentKind': ['asset', 'segment'],
      'fld-tenant-shoot-day': ['day-3'],
    });
  });

  it('keeps multi-value selections as an array, not a joined string', () => {
    // The legacy GET route comma-joined them, which made a value containing a comma
    // unrepresentable. A JSON body has no such constraint and must not reintroduce one.
    const body = buildContentSearchBody(
      { query: '', facetValues: { 'asset.tags': ['a,b', 'c'] } },
      sort,
      24
    );
    expect(body.filters?.values?.['asset.tags']).toEqual(['a,b', 'c']);
  });

  it('serializes range facets as gte/lte bounds', () => {
    const filters: SearchFilters = {
      query: '',
      facetRanges: {
        'asset.createdAt': { min: '2026-01-01', max: '2026-02-01' },
        'segment.startMs': { min: '10' },
      },
    };
    const body = buildContentSearchBody(filters, sort, 24);
    expect(body.filters?.ranges).toEqual({
      'asset.createdAt': { gte: '2026-01-01', lte: '2026-02-01' },
      // A one-sided bound stays one-sided: `lte: undefined` would serialize as a null
      // upper bound and exclude everything.
      'segment.startMs': { gte: '10' },
    });
  });

  it('drops empty selections instead of sending empty containers', () => {
    const body = buildContentSearchBody(
      { query: '', facetValues: { 'asset.tags': [] }, facetRanges: { 'segment.startMs': {} } },
      sort,
      24
    );
    // `filters: { values: {}, ranges: {} }` would read as "filter to nothing" to a reader
    // and costs a round of query-builder work for no effect.
    expect(body).not.toHaveProperty('filters');
  });

  it('passes the cursor through opaquely', () => {
    const body = buildContentSearchBody({ query: '' }, sort, 24, { cursor: 'cur-123' });
    expect(body.cursor).toBe('cur-123');
    expect(buildContentSearchBody({ query: '' }, sort, 24)).not.toHaveProperty('cursor');
  });

  it('sends mergeMoments only to defeat merging, never to enable it', () => {
    // OFF is expressible — the falsifiability check needs it.
    expect(buildContentSearchBody({ query: '' }, sort, 24, { mergeMoments: false })).toMatchObject({
      mergeMoments: false,
    });
    // ON is not sent, because the route refuses to honour it and a key that is ignored
    // reads as a feature the client controls.
    expect(
      buildContentSearchBody({ query: '' }, sort, 24, { mergeMoments: true })
    ).not.toHaveProperty('mergeMoments');
    expect(buildContentSearchBody({ query: '' }, sort, 24)).not.toHaveProperty('mergeMoments');
  });

  it('never sends a page-size field the route does not read', () => {
    // The route reads `pageSize` and caps it at 100 server-side. A `limit`/`size` alias
    // would be silently dropped and the client would page 24 at a time forever.
    const body = buildContentSearchBody({ query: '' }, sort, 100);
    expect(Object.keys(body).filter((k) => /size|limit|per/i.test(k))).toEqual(['pageSize']);
  });
});

describe('the semantic flag', () => {
  it('is sent only when the caller turned it on', () => {
    expect(buildContentSearchBody({ query: 'sunset', semantic: true }, sort, 24).semantic).toBe(
      true
    );
  });

  it('is omitted when off, so it never reads as an explicit opt-out', () => {
    // `semantic: false` and "no semantic key" mean the same thing to the route, and
    // sending the key would put a control in every body that no request exercises.
    expect(buildContentSearchBody({ query: 'sunset' }, sort, 24)).not.toHaveProperty('semantic');
    expect(
      buildContentSearchBody({ query: 'sunset', semantic: false }, sort, 24)
    ).not.toHaveProperty('semantic');
  });
});

describe('buildContentSearchBody — types and fields', () => {
  it('sends types and fields when given', () => {
    const body = buildContentSearchBody({ query: '' }, sort, 24, {
      types: ['asset'],
      fields: ['title', 'metadata.technical.video'],
    });
    expect(body.types).toEqual(['asset']);
    expect(body.fields).toEqual(['title', 'metadata.technical.video']);
  });

  it('omits them when absent or empty, so the blended search is unchanged', () => {
    const body = buildContentSearchBody({ query: 'x' }, sort, 24, { types: [], fields: [] });
    expect(body).not.toHaveProperty('types');
    expect(body).not.toHaveProperty('fields');
    expect(buildContentSearchBody({ query: 'x' }, sort, 24)).not.toHaveProperty('types');
  });
});

describe('types — rail scope', () => {
  it('sends the filters types canonically: sorted and de-duplicated', () => {
    const body = buildContentSearchBody(
      { query: 'x', types: ['segment', 'asset', 'segment'] },
      sort,
      24
    );
    expect(body.types).toEqual(['asset', 'segment']);
  });

  it('omits types when empty, so it never reads as "return nothing"', () => {
    expect(buildContentSearchBody({ query: 'x', types: [] }, sort, 24)).not.toHaveProperty('types');
    expect(buildContentSearchBody({ query: 'x' }, sort, 24)).not.toHaveProperty('types');
  });

  it('never pins the kind through a content.documentKind facet', () => {
    const body = buildContentSearchBody({ query: 'x', types: ['asset', 'segment'] }, sort, 24);
    expect(body.filters?.values?.['content.documentKind']).toBeUndefined();
  });

  it('exports the two rail scopes', () => {
    expect(RAIL_TYPES.assets).toEqual(['asset', 'segment']);
    expect(RAIL_TYPES.entities).toEqual(['entity']);
  });
});

describe('the entity selection', () => {
  const base = { query: 'x' };
  const sort = { field: 'relevance', order: 'desc' } as const;

  it('travels as filters.entities, never as facet values', () => {
    const body = buildContentSearchBody(
      { ...base, entities: { ids: ['e-2', 'e-1', 'e-1'], typeIds: ['person'] } },
      sort,
      24
    );
    expect(body.filters?.entities).toEqual({ ids: ['e-1', 'e-2'], typeIds: ['person'] });
    expect(body.filters?.values).toEqual({});
    expect(JSON.stringify(body.filters?.values)).not.toContain('asset.entities');
  });

  it('omits an empty member and the whole block when nothing is selected', () => {
    expect(
      buildContentSearchBody({ ...base, entities: { ids: ['e-1'] } }, sort, 24).filters?.entities
    ).toEqual({ ids: ['e-1'] });
    expect(
      buildContentSearchBody({ ...base, entities: { ids: [], typeIds: [] } }, sort, 24).filters
    ).toBeUndefined();
  });

  it('is canonical: the same selection in another order is the same body', () => {
    const a = buildContentSearchBody({ ...base, entities: { ids: ['b', 'a'] } }, sort, 24);
    const b = buildContentSearchBody({ ...base, entities: { ids: ['a', 'b', 'a'] } }, sort, 24);
    expect(JSON.stringify(a)).toEqual(JSON.stringify(b));
  });
});

describe('buildContentSearchBody collection scope', () => {
  it('sends filters.collectionId when a collection is named', () => {
    const body = buildContentSearchBody({ query: '', collectionId: 'col-1' }, sort, 24);
    expect(body.filters).toMatchObject({ collectionId: 'col-1' });
  });

  it('composes with the other filters', () => {
    const body = buildContentSearchBody(
      { query: 'x', collectionId: 'col-1', facetValues: { tags: ['a'] } },
      sort,
      24
    );
    expect(body.filters).toMatchObject({ collectionId: 'col-1', values: { tags: ['a'] } });
  });

  it('sends no filters block without a collection or any other filter', () => {
    expect(buildContentSearchBody({ query: 'x' }, sort, 24)).not.toHaveProperty('filters');
  });
});
