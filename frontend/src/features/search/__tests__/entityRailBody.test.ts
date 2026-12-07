/**
 * The entity rail's request body.
 *
 * The rail used to OR the reader's words by comma-joining them, which split quoted phrases,
 * overran `maxOrGroups` and turned a typed `OR` into a word. The search plan moved the OR-ing
 * to the entity channel's own grammar on the server, so the rail now sends the query as typed.
 */
import { describe, expect, it } from 'vitest';
import { buildEntityRailBody, entityRailFilterValues } from '../lens/EntityRail';

const body = (query: string, over: Partial<Parameters<typeof buildEntityRailBody>[0]> = {}) =>
  buildEntityRailBody({ query, entityValues: {}, selectedEntityIds: [], ...over });

describe('buildEntityRailBody', () => {
  it('scopes the rail to entity documents with types, not a facet, and turns semantic off', () => {
    const b = body('dana');
    expect(b).toMatchObject({ q: 'dana', semantic: false, types: ['entity'] });
    // No filter at all when nothing narrows: the kind is scope, not a facet value.
    expect(b).not.toHaveProperty('filters');
  });

  it('sends the query as typed: the entity channel ORs the words server-side', () => {
    expect(body('  ellery interview ').q).toBe('ellery interview');
  });

  it('selects named entities by id rather than matching their names', () => {
    expect(body('', { selectedEntityIds: ['entity-1'] }).filters?.values['entity.id']).toEqual([
      'entity-1',
    ]);
  });

  it('carries #type filters and the profile', () => {
    const b = body('x', { entityValues: { 'entity.type': ['person'] }, profileId: 'sp' });
    expect(b.filters?.values['entity.type']).toEqual(['person']);
    expect(b.profileId).toBe('sp');
  });

  describe('the old client-side OR rewriting is gone', () => {
    it('keeps a quoted phrase as one phrase', () => {
      expect(body('"Dana Rivers"').q).toBe('"Dana Rivers"');
    });

    it('does not split a long query into comma groups', () => {
      expect(body('a b c d e f g h i j k l').q).not.toContain(',');
    });

    it('leaves a typed OR as an operator, not a word', () => {
      expect(body('dana OR rivers').q).toBe('dana OR rivers');
    });
  });
});

describe('entityRailFilterValues', () => {
  it('passes the entity-field facets, such as the live filter, to the rail', () => {
    // Found on a dev deployment: the Entities view showed the live filter's chip and ignored it.
    expect(
      entityRailFilterValues(
        { 'entity.analysisStatus': ['live'], 'asset.status': ['active'] },
        { 'entity.type': ['interview'] }
      )
    ).toEqual({ 'entity.analysisStatus': ['live'], 'entity.type': ['interview'] });
  });

  it('merges a facet and a token on the same field without repeating a value', () => {
    expect(
      entityRailFilterValues(
        { 'entity.type': ['person', 'interview'] },
        { 'entity.type': ['person'] }
      )
    ).toEqual({ 'entity.type': ['person', 'interview'] });
  });
});
