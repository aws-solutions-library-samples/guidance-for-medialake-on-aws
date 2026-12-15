/**
 * The link dialog's edge-field draft → `metadata`.
 *
 * Mirrors the server's `validate_edge_metadata` so the dialog never submits a value the
 * contract refuses; the server stays the authority.
 */

import { describe, expect, it } from 'vitest';
import type { RelationshipEdgeField } from '../../api';
import { toEdgeFields, editableEdgeFields, type RelationshipTypeOption } from '../../api';
import { controlFor, edgeMetadataFromDraft, isIsoDate } from '../linkEdgeFieldsModel';

function field(overrides: Partial<RelationshipEdgeField>): RelationshipEdgeField {
  return {
    name: 'note',
    displayName: 'Note',
    type: 'string',
    allowedValues: null,
    required: false,
    editable: true,
    systemDefined: false,
    ...overrides,
  };
}

const scope = field({
  name: 'depictionScope',
  type: 'enum',
  allowedValues: ['exterior', 'interior'],
});
const startDate = field({ name: 'startDate', type: 'date' });
const take = field({ name: 'take', type: 'integer' });
const confidence = field({ name: 'confidence', type: 'number' });
const circled = field({ name: 'circled', type: 'boolean' });

describe('controlFor', () => {
  it('renders a closed vocabulary as a select whatever its declared type', () => {
    expect(controlFor(scope)).toBe('select');
    expect(controlFor(field({ type: 'string', allowedValues: ['a'] }))).toBe('select');
  });

  it('maps the scalar types', () => {
    expect(controlFor(startDate)).toBe('date');
    expect(controlFor(take)).toBe('number');
    expect(controlFor(circled)).toBe('boolean');
    expect(controlFor(field({}))).toBe('text');
  });
});

describe('isIsoDate', () => {
  it.each(['2009', '2009-04', '2009-04-17', '2024-02-29'])('accepts %s', (value) => {
    expect(isIsoDate(value)).toBe(true);
  });

  it.each(['last summer', '17/04/2009', '2009-13', '2023-02-29', '2009-4-1', ''])(
    'refuses %s',
    (value) => {
      expect(isIsoDate(value)).toBe(false);
    }
  );
});

describe('edgeMetadataFromDraft', () => {
  it('keeps only set values, in their declared types', () => {
    const result = edgeMetadataFromDraft([scope, startDate, take, confidence, circled], {
      depictionScope: 'interior',
      startDate: ' 2009-04 ',
      take: '3',
      confidence: '0.75',
      circled: true,
    });
    expect(result.errors).toEqual({});
    expect(result.metadata).toEqual({
      depictionScope: 'interior',
      startDate: '2009-04',
      take: 3,
      confidence: 0.75,
      circled: true,
    });
  });

  it('treats a blank input and an unticked box as NOT SET, never as an empty value', () => {
    const result = edgeMetadataFromDraft([scope, startDate, circled], {
      depictionScope: '',
      startDate: '   ',
      circled: false,
    });
    expect(result.metadata).toEqual({});
  });

  it('reports what cannot be sent', () => {
    const result = edgeMetadataFromDraft([startDate, take, confidence], {
      startDate: 'last summer',
      take: '3.5',
      confidence: 'high',
    });
    expect(result.errors).toEqual({ startDate: 'date', take: 'number', confidence: 'number' });
    expect(result.metadata).toEqual({});
  });

  it('drops a stale select value outside the vocabulary rather than sending it', () => {
    expect(edgeMetadataFromDraft([scope], { depictionScope: 'aerial' }).metadata).toEqual({});
  });

  it('ignores draft keys no field declares', () => {
    expect(edgeMetadataFromDraft([scope], { other: 'x' }).metadata).toEqual({});
  });
});

describe('the wire and the pairing', () => {
  it('narrows edgeFields from the wire, never offering a malformed entry', () => {
    expect(toEdgeFields(null)).toBeUndefined();
    expect(
      toEdgeFields([
        { name: 'depictionScope', type: 'enum', allowedValues: ['exterior', 7], editable: true },
        { name: '', type: 'string' },
        { name: 'note', type: 'string' },
      ])
    ).toEqual([
      {
        name: 'depictionScope',
        displayName: 'depictionScope',
        type: 'enum',
        allowedValues: ['exterior'],
        required: false,
        editable: true,
        systemDefined: false,
      },
      {
        name: 'note',
        displayName: 'note',
        type: 'string',
        allowedValues: null,
        required: false,
        // Not stated as editable, so not offered.
        editable: false,
        systemDefined: false,
      },
    ]);
  });

  it('withholds what the pair stamps and what is system-defined', () => {
    const contract: RelationshipTypeOption = {
      id: 'depicts',
      displayName: 'Depicts',
      reverseLabel: 'depictedBy',
      sourceTypes: ['location', 'person'],
      targetTypes: ['narrative-location', 'character'],
      cardinality: 'many_to_many',
      allowCircular: false,
      endpointConstraints: {},
      origin: 'system',
      endpointPairs: [
        {
          source: 'person',
          target: 'character',
          edgeValues: { depictionType: 'portrayal', creditedAs: 'x' },
        },
      ],
      edgeFields: [
        field({ name: 'depictionType', editable: false, systemDefined: true }),
        field({ name: 'creditedAs' }),
        field({ name: 'note' }),
      ],
    };
    expect(editableEdgeFields(contract, 'person', 'character').map((f) => f.name)).toEqual([
      'note',
    ]);
    expect(
      editableEdgeFields(contract, 'location', 'narrative-location').map((f) => f.name)
    ).toEqual(['creditedAs', 'note']);
  });
});
