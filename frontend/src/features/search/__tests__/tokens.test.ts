import { describe, expect, it } from 'vitest';
import {
  compileValueTokens,
  detectActiveValueToken,
  parseValueToken,
  replaceActiveToken,
  resolveBareValue,
  fieldTokenName,
  resolveFieldName,
  scanValueTokens,
  serializeValueToken,
  type TokenResolver,
} from '../tokens';

const FORMAT = 'fld-system-asset-format';
const SHOT = 'fld-system-segment-shot-type';

/** Resolve as the hook does: qualified by name, bare by cached suggestion values. */
const resolver = (
  fields: { fieldId: string; label?: string | null }[],
  groups: { fieldId: string; values: string[] }[]
): TokenResolver => {
  return (parts) => {
    if (parts.field) {
      const fieldId = resolveFieldName(parts.field, fields);
      return fieldId ? { fieldId, value: parts.value } : null;
    }
    return resolveBareValue(parts.value, groups);
  };
};

const FIELDS = [
  { fieldId: FORMAT, label: 'Format' },
  { fieldId: SHOT, label: 'Shot Type' },
];
const GROUPS = [
  { fieldId: FORMAT, values: ['mp4', 'mov'] },
  { fieldId: SHOT, values: ['wide', 'mp4'] },
];

describe('parseValueToken', () => {
  it('reads the bare value form', () => {
    expect(parseValueToken('@mp4')).toEqual({ value: 'mp4' });
  });

  it('reads the field-qualified form', () => {
    expect(parseValueToken('@format:mp4')).toEqual({ field: 'format', value: 'mp4' });
  });

  it('leaves the value empty while it is still pending', () => {
    // `@format:` has chosen a field but not a value — a different picker state, not an error.
    expect(parseValueToken('@format:')).toEqual({ field: 'format', value: '' });
  });

  it('is not fooled by an email address', () => {
    expect(parseValueToken('user@example.com')).toBeNull();
  });

  it('accepts a dotted bare value', () => {
    // Truncating this to `sunset` would filter on a value the user never typed.
    expect(parseValueToken('@sunset.jpg')).toEqual({ value: 'sunset.jpg' });
  });
});

describe('scanValueTokens', () => {
  it('finds tokens with offsets and leaves prose alone', () => {
    const tokens = scanValueTokens('@mp4 sunset over @format:mov bay');
    expect(tokens.map((t) => [t.start, t.raw, t.parts])).toEqual([
      [0, '@mp4', { value: 'mp4' }],
      [17, '@format:mov', { field: 'format', value: 'mov' }],
    ]);
  });

  it('ignores an @ inside a word', () => {
    expect(scanValueTokens('mail me at a@b.com')).toEqual([]);
  });
});

describe('serializeValueToken', () => {
  it('quotes a multi-word value', () => {
    expect(serializeValueToken({ field: 'shot-type', value: 'extreme wide' })).toBe(
      '@shot-type:"extreme wide"'
    );
  });

  it('round-trips through the parser', () => {
    const parts = { field: 'title', value: 'a: b' };
    expect(parseValueToken(serializeValueToken(parts))).toEqual(parts);
  });
});

describe('detectActiveValueToken', () => {
  it('reports the bare value stage with no field', () => {
    expect(detectActiveValueToken('@mp', 3)).toEqual({ start: 0, end: 3, fragment: 'mp' });
  });

  it('reports the field once one is named', () => {
    expect(detectActiveValueToken('@format:mp', 10)).toEqual({
      start: 0,
      end: 10,
      field: 'format',
      fragment: 'mp',
    });
  });

  it('opens unfiltered on a lone sigil', () => {
    expect(detectActiveValueToken('sunset @', 8)).toMatchObject({ start: 7, fragment: '' });
  });

  it('reads a DOTTED field id, which is the shape most of them have', () => {
    // `asset.format`, `asset.status`, `content.documentKind` — the profile's own ids. The shared
    // grammar excludes `.` from an identifier by default, so search widens it; without that
    // these tokens did not parse at all and reached the server as literal query text.
    expect(detectActiveValueToken('@asset.format:', 14)).toEqual({
      start: 0,
      end: 14,
      field: 'asset.format',
      fragment: '',
    });
    expect(scanValueTokens('@asset.format:mp4')[0]?.parts).toEqual({
      field: 'asset.format',
      value: 'mp4',
    });
  });

  it('closes once the token is behind the caret', () => {
    expect(detectActiveValueToken('@mp4 sunset', 11)).toBeNull();
  });
});

describe('resolveFieldName', () => {
  it('matches the exact minted id', () => {
    expect(resolveFieldName(FORMAT, FIELDS)).toBe(FORMAT);
  });

  it('matches the label case-insensitively', () => {
    expect(resolveFieldName('format', FIELDS)).toBe(FORMAT);
    expect(resolveFieldName('FORMAT', FIELDS)).toBe(FORMAT);
  });

  it('matches a slug regardless of the punctuation either side carries', () => {
    // What lets the picker write the label the user just read. `fieldTokenName` turns any label
    // into something the identifier position accepts, and both sides normalise the same way — so a
    // label with a dot, a space or an apostrophe still has a typeable form.
    const fields = [
      { fieldId: 'asset.assetType', label: 'Asset type' },
      { fieldId: 'x.y', label: "Type d'actif" },
    ];
    expect(fieldTokenName('Asset type')).toBe('Asset-type');
    expect(resolveFieldName('Asset-type', fields)).toBe('asset.assetType');
    expect(resolveFieldName('asset-type', fields)).toBe('asset.assetType');
    expect(resolveFieldName(fieldTokenName("Type d'actif"), fields)).toBe('x.y');
  });

  it('matches a hyphen-slug of a multi-word label', () => {
    // The grammar's identifier position rejects spaces, so the slug is the only typeable form.
    expect(resolveFieldName('shot-type', FIELDS)).toBe(SHOT);
  });

  it('returns null for an unknown name rather than guessing', () => {
    expect(resolveFieldName('nonsense', FIELDS)).toBeNull();
  });

  it('prefers an exact id over a label that shadows it', () => {
    const shadowed = [
      { fieldId: 'fld-a', label: 'fld-b' },
      { fieldId: 'fld-b', label: 'B' },
    ];
    expect(resolveFieldName('fld-b', shadowed)).toBe('fld-b');
  });
});

describe('resolveBareValue', () => {
  it('finds the owning field from cached suggestion values', () => {
    expect(resolveBareValue('mov', GROUPS)).toEqual({ fieldId: FORMAT, value: 'mov' });
  });

  it('returns the corpus casing, not the typed casing', () => {
    // A `keyword` field indexes the exact term; sending `MP4` would match nothing.
    expect(resolveBareValue('MP4', GROUPS)).toEqual({ fieldId: FORMAT, value: 'mp4' });
  });

  it('takes the first field in profile order when a value is ambiguous', () => {
    // `mp4` is in both groups. Declaration order is the profile's own priority.
    expect(resolveBareValue('mp4', GROUPS)).toEqual({ fieldId: FORMAT, value: 'mp4' });
    expect(resolveBareValue('mp4', [...GROUPS].reverse())).toEqual({
      fieldId: SHOT,
      value: 'mp4',
    });
  });

  it('returns null when no field holds the value', () => {
    expect(resolveBareValue('nonsense', GROUPS)).toBeNull();
  });
});

describe('compileValueTokens', () => {
  const resolve = resolver(FIELDS, GROUPS);

  it('strips a resolved bare token and filters on it', () => {
    expect(compileValueTokens({ text: '@mp4 sunset', resolve })).toEqual({
      query: 'sunset',
      values: { [FORMAT]: ['mp4'] },
      unresolved: [],
    });
  });

  it('strips a resolved qualified token', () => {
    expect(compileValueTokens({ text: 'sunset @shot-type:wide', resolve })).toEqual({
      query: 'sunset',
      values: { [SHOT]: ['wide'] },
      unresolved: [],
    });
  });

  it('leaves an unresolvable token as literal query text', () => {
    // The rule that makes the syntax safe to type into: no error, no silent disappearance.
    expect(compileValueTokens({ text: '@nonsense sunset', resolve })).toEqual({
      query: '@nonsense sunset',
      values: {},
      unresolved: ['@nonsense'],
    });
  });

  it('leaves a token naming an unknown field literal', () => {
    expect(compileValueTokens({ text: '@bogus:mp4', resolve }).query).toBe('@bogus:mp4');
  });

  it('collapses the whitespace the cut leaves behind', () => {
    expect(compileValueTokens({ text: 'a @mp4 b', resolve }).query).toBe('a b');
    expect(compileValueTokens({ text: '@mp4', resolve }).query).toBe('');
  });

  it('merges two tokens on one field into a match-any array', () => {
    expect(compileValueTokens({ text: '@mp4 @mov', resolve }).values).toEqual({
      [FORMAT]: ['mp4', 'mov'],
    });
  });

  it('de-duplicates a repeated value', () => {
    expect(compileValueTokens({ text: '@mp4 @format:mp4', resolve }).values).toEqual({
      [FORMAT]: ['mp4'],
    });
  });

  it('keeps two fields apart', () => {
    expect(compileValueTokens({ text: '@mp4 @shot-type:wide', resolve }).values).toEqual({
      [FORMAT]: ['mp4'],
      [SHOT]: ['wide'],
    });
  });

  it('drops a half-typed token without filtering or searching for it', () => {
    // `@format:` must not be sent as query text, and must not narrow anything either.
    expect(compileValueTokens({ text: 'sunset @format:', resolve })).toEqual({
      query: 'sunset',
      values: {},
      unresolved: [],
    });
  });

  it('is a no-op on input with no tokens', () => {
    expect(compileValueTokens({ text: 'sunset over the bay', resolve })).toEqual({
      query: 'sunset over the bay',
      values: {},
      unresolved: [],
    });
  });
});

describe('replaceActiveToken', () => {
  it('rewrites the caret token to the canonical qualified form', () => {
    const active = detectActiveValueToken('@mp', 3)!;
    expect(replaceActiveToken('@mp', active, { field: 'format', value: 'mp4' })).toEqual({
      text: '@format:mp4 ',
      caret: 12,
    });
  });

  it('preserves text on both sides', () => {
    const text = 'sunset @wi over';
    const active = detectActiveValueToken(text, 10)!;
    const next = replaceActiveToken(text, active, { field: 'shot-type', value: 'wide' });
    expect(next.text).toBe('sunset @shot-type:wide  over');
    expect(next.caret).toBe(23);
  });

  it('quotes a multi-word selection so it survives re-parsing', () => {
    const active = detectActiveValueToken('@ex', 3)!;
    const next = replaceActiveToken('@ex', active, { field: 'shot-type', value: 'extreme wide' });
    expect(next.text).toBe('@shot-type:"extreme wide" ');
    expect(parseValueToken(next.text.trim())).toEqual({
      field: 'shot-type',
      value: 'extreme wide',
    });
  });
});

describe('entity tokens share the @ sigil', () => {
  const resolve = (parts: { field?: string; value: string }) =>
    parts.field === 'format' || parts.value === 'mp4'
      ? { fieldId: 'fld-format', value: parts.value }
      : null;
  const isEntityToken = (parts: { field?: string; value: string }) =>
    ['topic', 'person'].includes(parts.field ?? parts.value);

  it('leaves @<type> and @<type>:<name> in the text for the results route', () => {
    const out = compileValueTokens({
      text: '@topic:Politics @format:mp4 @person election',
      resolve,
      isEntityToken,
    });
    expect(out.values).toEqual({ 'fld-format': ['mp4'] });
    expect(out.query).toBe('@topic:Politics @person election');
    // Not unresolved either: they are another grammar's tokens, not failures of this one.
    expect(out.unresolved).toEqual([]);
  });

  it('a type that also names a facet is read as the entity (the type wins)', () => {
    const out = compileValueTokens({
      text: '@topic:x',
      resolve: () => ({ fieldId: 'fld-topic-facet', value: 'x' }),
      isEntityToken,
    });
    expect(out.values).toEqual({});
    expect(out.query).toBe('@topic:x');
  });

  it('without the predicate every token is a facet candidate, as before', () => {
    const out = compileValueTokens({ text: '@topic:Politics @mp4', resolve });
    expect(out.values).toEqual({ 'fld-format': ['mp4'] });
    expect(out.unresolved).toEqual(['@topic:Politics']);
  });
});
