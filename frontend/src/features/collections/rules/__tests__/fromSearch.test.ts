import { describe, expect, it } from 'vitest';
import type { SearchFilters } from '@/features/search/types';
import type { RuleFieldCatalog } from '../../types';
import { convertSearchToRule } from '../fromSearch';

const catalog: RuleFieldCatalog = {
  target: 'asset',
  schemaVersion: 1,
  limits: { maxDepth: 5, maxLeafClauses: 20 },
  fields: [
    { fieldId: 'media_type', type: 'keyword', operators: ['exists', 'in'] },
    { fieldId: 'duration', type: 'float', operators: ['exists', 'range'] },
    { fieldId: 'width', type: 'integer', operators: ['exists', 'in', 'range'] },
  ],
};

const filters = (overrides: Partial<SearchFilters>): SearchFilters => ({ query: '', ...overrides });

describe('convertSearchToRule', () => {
  it('converts values, ranges and presence on catalog fields', () => {
    const { document, unconverted } = convertSearchToRule(
      filters({
        facetValues: { media_type: ['video', 'audio'], width: ['1920'] },
        facetRanges: { duration: { min: '10', max: '60' } },
        facetPresence: { media_type: 'missing' },
      }),
      catalog
    );
    expect(unconverted).toEqual([]);
    expect(document).toEqual({
      schemaVersion: 1,
      target: 'asset',
      match: {
        op: 'and',
        clauses: [
          { field: 'media_type', op: 'in', value: ['video', 'audio'] },
          { field: 'width', op: 'in', value: [1920] },
          { field: 'duration', op: 'range', gte: 10, lte: 60 },
          { op: 'not', clause: { field: 'media_type', op: 'exists' } },
        ],
      },
    });
  });

  it('lists what a rule cannot hold instead of dropping it silently', () => {
    const { document, unconverted } = convertSearchToRule(
      filters({
        query: 'sunset',
        semantic: true,
        entities: { ids: ['e-1'] },
        types: ['asset', 'segment'],
        facetValues: { speaker: ['ana'], width: ['wide'] },
        facetRanges: { speaker: { min: '1' } },
        facetPresence: { speaker: 'exists' },
      }),
      catalog
    );
    expect(unconverted.map((p) => p.kind)).toEqual([
      'QUERY',
      'SEMANTIC',
      'ENTITIES',
      'SCOPE',
      'FIELD',
      'VALUE',
      'FIELD',
      'PRESENCE',
    ]);
    expect(unconverted[0].detail).toBe('sunset');
    expect(unconverted[3].detail).toBe('segment');
    expect(document.match).toEqual({ op: 'and', clauses: [] });
  });

  it('ignores empty selections', () => {
    const { document, unconverted } = convertSearchToRule(
      filters({ facetValues: { media_type: [] }, facetRanges: { duration: {} } }),
      catalog
    );
    expect(unconverted).toEqual([]);
    expect(document.match).toEqual({ op: 'and', clauses: [] });
  });
});
