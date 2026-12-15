/**
 * Tests for the endpoint-pair mirror (`toEndpointPairs`, `pairedEndpointTypes`) and the
 * ontology-ref narrowing.
 *
 * The server stays the authority (SCHEMA-023 on a pair it does not list); what has to
 * hold here is that client and server AGREE on which pairings are offerable, and that
 * the wire's nested snake_case keys (`edge_values`, from `convert_case=False`) are read.
 */

import { describe, expect, it } from 'vitest';
import {
  pairedEndpointTypes,
  toEndpointPairs,
  toOntologyRefs,
  type RelationshipTypeOption,
} from './index';

function relationshipType(
  endpointPairs?: RelationshipTypeOption['endpointPairs']
): RelationshipTypeOption {
  return {
    id: 'depicts',
    displayName: 'Depicts',
    reverseLabel: 'depictedBy',
    sourceTypes: ['location', 'person', 'asset'],
    targetTypes: ['narrative-location', 'character'],
    cardinality: 'many_to_many',
    allowCircular: false,
    endpointConstraints: {},
    origin: 'system',
    ...(endpointPairs ? { endpointPairs } : {}),
  };
}

const DEPICTS = relationshipType([
  { source: 'location', target: 'narrative-location', edgeValues: {} },
  { source: 'person', target: 'character', edgeValues: { depictionType: 'portrayal' } },
  { source: 'asset', target: 'character', edgeValues: { depictionType: 'portrayal' } },
]);

describe('toEndpointPairs', () => {
  it('reads the nested snake_case `edge_values` the list route actually sends', () => {
    // `convert_case=False`: the top-level key is camelCased by the response model, the
    // keys inside each pair are not — the same shape `endpointConstraints` has.
    expect(
      toEndpointPairs([
        { source: 'person', target: 'character', edge_values: { depictionType: 'portrayal' } },
      ])
    ).toEqual([
      { source: 'person', target: 'character', edgeValues: { depictionType: 'portrayal' } },
    ]);
  });

  it('reads a camelCased `edgeValues` too, so a route that converts changes nothing', () => {
    expect(
      toEndpointPairs([{ source: 'a', target: 'b', edgeValues: { kind: 'x' } }])[0].edgeValues
    ).toEqual({ kind: 'x' });
  });

  it('drops an entry without a string source and target — never trusts a half pair', () => {
    expect(
      toEndpointPairs([
        { source: 'location' },
        { target: 'narrative-location' },
        { source: '', target: 'x' },
        null,
        'location→narrative-location',
        { source: 'location', target: 'narrative-location' },
      ])
    ).toEqual([{ source: 'location', target: 'narrative-location', edgeValues: {} }]);
  });

  it('is empty for anything that is not a list', () => {
    expect(toEndpointPairs(undefined)).toEqual([]);
    expect(toEndpointPairs({ source: 'a', target: 'b' })).toEqual([]);
  });
});

describe('pairedEndpointTypes', () => {
  it('returns the pair TARGETS for a source type, not the targetTypes union', () => {
    expect(pairedEndpointTypes(DEPICTS, 'target', 'location')).toEqual(['narrative-location']);
    expect(pairedEndpointTypes(DEPICTS, 'target', 'person')).toEqual(['character']);
  });

  it('returns the pair SOURCES for a target type (the reverse direction)', () => {
    expect(pairedEndpointTypes(DEPICTS, 'source', 'character')).toEqual(['person', 'asset']);
    expect(pairedEndpointTypes(DEPICTS, 'source', 'narrative-location')).toEqual(['location']);
  });

  it('returns [] — nothing linkable — for a type no declared pair starts from', () => {
    expect(pairedEndpointTypes(DEPICTS, 'target', 'organization')).toEqual([]);
  });

  it('returns null — no pair restriction — for a contract that declares none', () => {
    // `null` and `[]` are different answers: `null` means "fall back to the raw lists".
    expect(pairedEndpointTypes(relationshipType(), 'target', 'location')).toBeNull();
    expect(pairedEndpointTypes(relationshipType([]), 'target', 'location')).toBeNull();
  });
});

describe('toOntologyRefs', () => {
  it('keeps the CURIE strings and drops blanks and non-strings', () => {
    expect(toOntologyRefs(['omc:NarrativeLocation', '', '  ', 7, null])).toEqual([
      'omc:NarrativeLocation',
    ]);
    expect(toOntologyRefs(undefined)).toEqual([]);
  });
});
