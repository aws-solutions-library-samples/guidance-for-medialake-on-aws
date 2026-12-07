import { describe, it, expect } from 'vitest';
import {
  MENTION_SIGIL,
  parseMention,
  serializeMention,
  scanMentions,
  validateParts,
  detectActiveMention,
  effectiveKey,
} from '../grammar';
import type { CapabilitiesDocument } from '../types';

const DOC: CapabilitiesDocument = {
  resolvableTypes: {
    person: {
      kind: 'entityType',
      displayName: 'Person',
      displayField: 'fullName',
      defaultKeyPolicy: ['slug', 'name'],
      resolver: { service: 'entity', endpointTemplate: 'entities?type=person&{key}={value}' },
      keys: {
        id: { match: ['exact'], type: 'string' },
        slug: { match: ['exact', 'prefix'], type: 'string' },
        name: { match: ['exact', 'prefix'], searchable: true, type: 'string' },
      },
    },
    asset: {
      kind: 'resourceFamily',
      displayField: 'title',
      defaultKeyPolicy: ['title'],
      resolver: { service: 'search', endpointTemplate: 'search?type=asset&{key}={value}' },
      keys: {
        title: { match: ['prefix'], searchable: true, type: 'string' },
        filename: { match: ['exact'], searchable: true, type: 'string' },
      },
    },
  },
  grammar: { sigil: '#', pattern: '#{type}:{key}:{value}' },
};

describe('MENTION_SIGIL', () => {
  /**
   * The parser constant is authoritative (it runs before capabilities load), so
   * the contract's `grammar.sigil` cannot be read at runtime. This asserts the
   * two agree instead. `GRAMMAR_BLOCK` in
   * `backend/src/schema/domain/capabilities.py` is the server-side declaration;
   * DOC below mirrors it.
   */
  it('matches the sigil the capabilities contract declares', () => {
    expect(MENTION_SIGIL).toBe(DOC.grammar?.sigil);
  });

  it('is `#` — entity identity, distinct from `@` for metadata values', () => {
    expect(MENTION_SIGIL).toBe('#');
  });
});

describe('parseMention', () => {
  it('parses the full 3-part grammar', () => {
    expect(parseMention('#person:name:Ted')).toEqual({ type: 'person', key: 'name', value: 'Ted' });
  });

  it('parses a quoted value with spaces', () => {
    expect(parseMention('#person:name:"Ted Calder"')).toEqual({
      type: 'person',
      key: 'name',
      value: 'Ted Calder',
    });
  });

  it('parses a mention with the key omitted (2-part)', () => {
    expect(parseMention('#asset:launch-master.mov')).toEqual({
      type: 'asset',
      value: 'launch-master.mov',
    });
  });

  it('treats a trailing separator as a pending value', () => {
    expect(parseMention('#person:')).toEqual({ type: 'person', value: '' });
    expect(parseMention('#person:name:')).toEqual({ type: 'person', key: 'name', value: '' });
  });

  it('returns null for a lone sigil (malformed)', () => {
    expect(parseMention('#')).toBeNull();
    expect(parseMention('# ')).toBeNull();
  });

  it('requires a separator, so ordinary #-prefixed prose is not a mention', () => {
    // The reason this rule exists: without it every `#word` tokenizes as a
    // zero-segment mention, which validateParts calls `unknown-type` and the
    // composer treats as a grammar error that blocks send.
    expect(parseMention('#launch')).toBeNull();
    expect(parseMention('#1')).toBeNull();
    expect(parseMention('#fff')).toBeNull();
  });
});

describe('serializeMention', () => {
  it('round-trips a plain value', () => {
    const parts = { type: 'person', key: 'name', value: 'Ted' };
    expect(serializeMention(parts)).toBe('#person:name:Ted');
    expect(parseMention(serializeMention(parts))).toEqual(parts);
  });

  it('quotes values with spaces and round-trips them', () => {
    const parts = { type: 'person', key: 'name', value: 'Ted Calder' };
    expect(serializeMention(parts)).toBe('#person:name:"Ted Calder"');
    expect(parseMention(serializeMention(parts))).toEqual(parts);
  });

  it('omits the key when absent', () => {
    expect(serializeMention({ type: 'asset', value: 'foo.mov' })).toBe('#asset:foo.mov');
  });

  it('quotes values containing a colon', () => {
    const parts = { type: 'asset', key: 'title', value: 'a:b' };
    expect(serializeMention(parts)).toBe('#asset:title:"a:b"');
    expect(parseMention(serializeMention(parts))).toEqual(parts);
  });
});

describe('scanMentions', () => {
  it('finds multiple mentions in free text with correct offsets', () => {
    const text = 'ping #person:name:"Ted Calder" about #asset:foo.mov now';
    const found = scanMentions(text);
    expect(found).toHaveLength(2);
    expect(found[0].parts).toEqual({ type: 'person', key: 'name', value: 'Ted Calder' });
    expect(text.slice(found[0].start, found[0].end)).toBe('#person:name:"Ted Calder"');
    expect(found[1].parts).toEqual({ type: 'asset', value: 'foo.mov' });
  });

  it('ignores a sigil that is not at a word boundary (e.g. a CSS colour)', () => {
    expect(scanMentions('use color:#fff for that')).toHaveLength(0);
  });

  it('leaves #-prefixed prose alone so it cannot block send', () => {
    const text = 'this is #1 priority for #launch, ping #person:name:Ted';
    const found = scanMentions(text);
    expect(found).toHaveLength(1);
    expect(found[0].parts).toEqual({ type: 'person', key: 'name', value: 'Ted' });
  });
});

describe('validateParts', () => {
  it('accepts a resolvable type with a known key and value', () => {
    expect(validateParts({ type: 'person', key: 'name', value: 'Ted' }, DOC)).toBe('valid');
  });

  it('accepts an omitted key (resolves via defaultKeyPolicy)', () => {
    expect(validateParts({ type: 'asset', value: 'foo.mov' }, DOC)).toBe('valid');
  });

  it('flags an unknown type', () => {
    expect(validateParts({ type: 'widget', value: 'x' }, DOC)).toBe('unknown-type');
  });

  it('flags an unknown key', () => {
    expect(validateParts({ type: 'person', key: 'nope', value: 'x' }, DOC)).toBe('unknown-key');
  });

  it('flags an incomplete (valueless) mention', () => {
    expect(validateParts({ type: 'person', key: 'name', value: '' }, DOC)).toBe('incomplete');
  });
});

describe('effectiveKey', () => {
  it('uses the explicit key when present', () => {
    expect(
      effectiveKey({ type: 'person', key: 'slug', value: 'x' }, DOC.resolvableTypes!.person)
    ).toBe('slug');
  });

  it('falls back to the first defaultKeyPolicy entry', () => {
    expect(effectiveKey({ type: 'person', value: 'x' }, DOC.resolvableTypes!.person)).toBe('slug');
  });

  it('falls back to id when no policy is declared', () => {
    expect(effectiveKey({ type: 'x', value: 'y' }, undefined)).toBe('id');
  });
});

describe('detectActiveMention', () => {
  it('detects the type stage right after #', () => {
    const text = 'hi #per';
    const active = detectActiveMention(text, text.length);
    expect(active).toMatchObject({ stage: 'type', type: 'per', fragment: 'per' });
  });

  it('detects the key stage after #type:', () => {
    const text = '#person:na';
    const active = detectActiveMention(text, text.length);
    expect(active).toMatchObject({ stage: 'key', type: 'person', fragment: 'na' });
  });

  it('detects the value stage after #type:key:', () => {
    const text = '#person:name:Te';
    const active = detectActiveMention(text, text.length);
    expect(active).toMatchObject({ stage: 'value', type: 'person', key: 'name', fragment: 'Te' });
  });

  it('stays in the value stage inside an open quote across spaces', () => {
    const text = '#person:name:"Ted Ca';
    const active = detectActiveMention(text, text.length);
    expect(active).toMatchObject({ stage: 'value', key: 'name', fragment: 'Ted Ca' });
  });

  it('returns null once the mention has terminated at a space', () => {
    const text = '#person:name:Ted done';
    expect(detectActiveMention(text, text.length)).toBeNull();
  });
});
