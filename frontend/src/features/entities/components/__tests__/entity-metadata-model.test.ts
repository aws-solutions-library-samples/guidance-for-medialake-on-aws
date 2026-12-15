/**
 * Pure view-model tests for entity namespace metadata.
 *
 * Regression anchor: the entity detail page rendered namespace payloads with
 * `String(value)`, printing `[object Object]` for every workflow-written
 * namespace. These pin the formatting + partitioning contract that replaced it.
 */

import { describe, expect, it } from 'vitest';
import {
  entityCardDisplayFields,
  formatMetadataValue,
  humanizeFieldName,
  isNamespacePayload,
  relationshipCounterpart,
  relationshipTypeLabel,
  shortRef,
} from '../entity-metadata-model';

describe('formatMetadataValue', () => {
  it('passes strings through unchanged', () => {
    expect(formatMetadataValue('Lead')).toBe('Lead');
  });

  it('renders numbers and booleans', () => {
    expect(formatMetadataValue(0)).toBe('0');
    expect(formatMetadataValue(12345)).toBe('12345');
    expect(formatMetadataValue(false)).toBe('false');
  });

  it('renders an em dash for null/undefined', () => {
    expect(formatMetadataValue(null)).toBe('—');
    expect(formatMetadataValue(undefined)).toBe('—');
  });

  it('JSON-stringifies objects instead of coercing to [object Object]', () => {
    const out = formatMetadataValue({ role: 'Lead' });
    expect(out).toBe('{"role":"Lead"}');
    expect(out).not.toContain('[object Object]');
  });

  it('renders a list of plain values as a list, not as JSON', () => {
    expect(formatMetadataValue(['a', 'b'])).toBe('a, b');
    expect(formatMetadataValue([1, true])).toBe('1, true');
  });

  it('renders an empty list as unset, like a missing value', () => {
    expect(formatMetadataValue([])).toBe('—');
  });

  it('JSON-stringifies a nested array', () => {
    expect(formatMetadataValue([{ role: 'Lead' }])).toBe('[{"role":"Lead"}]');
  });

  it('falls back to String() on a circular value rather than throwing', () => {
    const circular: Record<string, unknown> = {};
    circular.self = circular;
    expect(() => formatMetadataValue(circular)).not.toThrow();
  });
});

describe('isNamespacePayload', () => {
  it('accepts a plain object of fields', () => {
    expect(isNamespacePayload({ role: 'Lead', firstAppearance: 'Casablanca' })).toBe(true);
  });

  it('rejects scalars, null and arrays (loose V1 metadata)', () => {
    expect(isNamespacePayload('Lead')).toBe(false);
    expect(isNamespacePayload(7)).toBe(false);
    expect(isNamespacePayload(null)).toBe(false);
    expect(isNamespacePayload(['a'])).toBe(false);
  });

  it('partitions a mixed metadata map exhaustively', () => {
    const metadata: Record<string, unknown> = {
      'sch-abc': { role: 'Lead' },
      legacyNote: 'set on create',
    };
    const namespaces = Object.entries(metadata).filter(([, v]) => isNamespacePayload(v));
    const loose = Object.entries(metadata).filter(([, v]) => !isNamespacePayload(v));
    expect(namespaces.map(([k]) => k)).toEqual(['sch-abc']);
    expect(loose.map(([k]) => k)).toEqual(['legacyNote']);
    expect(namespaces.length + loose.length).toBe(Object.keys(metadata).length);
  });
});

describe('entityCardDisplayFields', () => {
  it('flattens a namespace payload into its own fields (no [object Object])', () => {
    const fields = entityCardDisplayFields({
      'sch-bc65a642': { role: 'Lead', firstAppearance: 'Casablanca' },
    });
    expect(fields.map((f) => f.value)).toEqual(['Lead', 'Casablanca']);
    expect(fields.some((f) => f.value.includes('[object Object]'))).toBe(false);
  });

  it('namespace-qualifies keys so identical field names cannot collide', () => {
    const fields = entityCardDisplayFields({
      'sch-a': { role: 'Lead' },
      'sch-b': { role: 'Support' },
    });
    expect(fields.map((f) => f.key)).toEqual(['sch-a.role', 'sch-b.role']);
    expect(new Set(fields.map((f) => f.key)).size).toBe(2);
  });

  it('keeps loose scalar metadata as its own row', () => {
    const fields = entityCardDisplayFields({ legacyNote: 'set on create' });
    expect(fields).toEqual([
      { key: 'legacyNote', label: 'Legacy note', value: 'set on create', fieldType: 'text' },
    ]);
  });

  it('returns nothing for absent metadata', () => {
    expect(entityCardDisplayFields(undefined)).toEqual([]);
    expect(entityCardDisplayFields({})).toEqual([]);
  });
});

describe('humanizeFieldName', () => {
  it('splits camelCase', () => {
    expect(humanizeFieldName('firstAppearance')).toBe('First appearance');
  });

  it('splits snake_case and kebab-case', () => {
    expect(humanizeFieldName('review_note')).toBe('Review note');
    expect(humanizeFieldName('review-note')).toBe('Review note');
  });

  it('capitalizes a single word and passes through empties', () => {
    expect(humanizeFieldName('role')).toBe('Role');
    expect(humanizeFieldName('')).toBe('');
  });
});

describe('shortRef', () => {
  it('takes the last 8 characters of a long id', () => {
    expect(shortRef('d43c1971-d9ad-4886-a8be-5f0174272dad')).toBe('74272dad');
  });

  it('returns short ids unchanged and empty for nullish', () => {
    expect(shortRef('abc')).toBe('abc');
    expect(shortRef(undefined)).toBe('');
    expect(shortRef(null)).toBe('');
  });
});

describe('relationshipCounterpart', () => {
  // Shapes taken from a live `GET /entities/{id}/relationships` response.
  const outgoingToEntity = {
    sourceId: 'entity-cb69df79',
    targetId: 'entity-0ebdab55',
    sourceType: 'character-115232',
    targetType: 'character-115232',
    direction: 'outgoing',
  };
  const incomingFromAsset = {
    sourceId: '019f9aa16f99_096a723da267',
    targetId: 'entity-cb69df79',
    sourceType: 'asset',
    targetType: 'character-115232',
    direction: 'incoming',
  };

  it('takes the target for an outgoing row', () => {
    expect(relationshipCounterpart(outgoingToEntity)).toEqual({
      id: 'entity-0ebdab55',
      kind: 'entity',
    });
  });

  it('takes the source for an incoming row', () => {
    expect(relationshipCounterpart(incomingFromAsset)).toEqual({
      id: '019f9aa16f99_096a723da267',
      kind: 'asset',
    });
  });

  it('classifies an asset endpoint by its endpoint type, not its id shape', () => {
    // An asset id carries no prefix, so only sourceType/targetType can tell the
    // two services apart.
    expect(relationshipCounterpart({ ...incomingFromAsset, sourceType: undefined }).kind).toBe(
      'entity'
    );
    expect(relationshipCounterpart(incomingFromAsset).kind).toBe('asset');
  });

  it('treats a missing direction as outgoing', () => {
    expect(relationshipCounterpart({ ...outgoingToEntity, direction: undefined }).id).toBe(
      'entity-0ebdab55'
    );
  });
});

describe('relationshipTypeLabel', () => {
  it('uses the type display name, never the row slug', () => {
    expect(
      relationshipTypeLabel('appears-with2-115232', {
        displayName: 'Appears With v2 115232',
        reverseLabel: 'appears with',
      })
    ).toBe('Appears With v2 115232');
  });

  it('is direction-neutral (the row renders from/to separately)', () => {
    const type = { displayName: 'Depicts v2 115232', reverseLabel: 'depicted in' };
    expect(relationshipTypeLabel('depicts2-115232', type)).toBe('Depicts v2 115232');
  });

  it('falls back to the reverse label when no display name was authored', () => {
    expect(
      relationshipTypeLabel('depicts2-115232', { displayName: '  ', reverseLabel: 'depicted in' })
    ).toBe('depicted in');
  });

  it('falls back to the raw slug when the type cannot be resolved', () => {
    expect(relationshipTypeLabel('appears-with2-115232', undefined)).toBe('appears-with2-115232');
    expect(relationshipTypeLabel('appears-with2-115232', {})).toBe('appears-with2-115232');
  });
});
