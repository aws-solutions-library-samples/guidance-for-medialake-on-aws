import { describe, expect, it } from 'vitest';
import { typeaheadName } from '../nameNormalization';
import {
  absorbKnownNames,
  canonicalEntityType,
  entityNameRunAt,
  nameRunEnd,
  entityValueTokenAt,
  splitEntityValueTokens,
  withEntityTokens,
} from '../entityValueTokens';

const TYPES = ['person', 'topic'];

describe('canonicalEntityType', () => {
  it('matches without regard to case and returns the tenant id', () => {
    expect(canonicalEntityType('Person', TYPES)).toBe('person');
    expect(canonicalEntityType('TOPIC', TYPES)).toBe('topic');
    expect(canonicalEntityType('format', TYPES)).toBeNull();
    expect(canonicalEntityType('', TYPES)).toBeNull();
  });
});

describe('splitEntityValueTokens', () => {
  it('takes # and @ entity value tokens out and leaves facet tokens and words', () => {
    const split = splitEntityValueTokens(
      'election #Person:Kessler @format:mp4 @topic:Politics night',
      TYPES
    );
    expect(split.text).toBe('election @format:mp4 night');
    expect(split.tokens.map((t) => t.raw)).toEqual(['#person:Kessler', '@topic:Politics']);
  });

  it('keeps quoted names whole, and leaves bare types alone', () => {
    const split = splitEntityValueTokens('#person:"RT Kessler" @topic x', TYPES);
    expect(split.tokens.map((t) => t.value)).toEqual(['RT Kessler']);
    expect(split.tokens[0].raw).toBe('#person:"RT Kessler"');
    expect(split.text).toBe('@topic x');
  });

  it('leaves a token whose type the tenant does not define', () => {
    expect(splitEntityValueTokens('#nonsense:x', TYPES)).toEqual({
      text: '#nonsense:x',
      tokens: [],
    });
  });
});

describe('entityValueTokenAt', () => {
  it('finds the token the caret is in or right after, not one it has left', () => {
    const text = 'sunset @Topic:Politics';
    expect(entityValueTokenAt(text, text.length, TYPES)?.raw).toBe('@topic:Politics');
    expect(entityValueTokenAt(`${text} `, text.length + 1, TYPES)).toBeNull();
    expect(entityValueTokenAt(text, 2, TYPES)).toBeNull();
  });
});

describe('withEntityTokens', () => {
  it('appends each token once after the words', () => {
    const t = { sigil: '@' as const, typeId: 'topic', value: 'Politics', raw: '@topic:Politics' };
    expect(withEntityTokens('election', [t, t])).toBe('election @topic:Politics');
    expect(withEntityTokens('', [t])).toBe('@topic:Politics');
  });
});

describe('names with spaces', () => {
  const known = new Set(['rt kessler', 'marguerite okoye']);
  const isKnown = (name: string) => known.has(name.toLowerCase().replace(/\./g, ''));

  it('entityNameRunAt covers the token and the name words typed after it', () => {
    const text = 'sunset #person:RT Ke';
    expect(entityNameRunAt(text, text.length, TYPES)).toEqual({
      sigil: '#',
      typeId: 'person',
      start: 7,
      end: text.length,
      fragment: 'RT Ke',
    });
    // A space just typed keeps the run open, so the picker does not close mid-name.
    expect(entityNameRunAt('#person:RT ', 11, TYPES)?.fragment).toBe('RT ');
  });

  it('entityNameRunAt is null inside the token, after a quoted name, or across other tokens', () => {
    expect(entityNameRunAt('#person:RT', 10, TYPES)).toBeNull();
    expect(entityNameRunAt('#person:"RT Kessler" x', 20, TYPES)).toBeNull();
    expect(entityNameRunAt('#person:RT @format:mp4', 22, TYPES)).toBeNull();
  });

  it('absorbKnownNames joins the longest known name and leaves the rest as text', () => {
    expect(absorbKnownNames('#person:RT Kessler election', TYPES, isKnown)).toBe(
      '#person:"RT Kessler" election'
    );
    expect(absorbKnownNames('@person:Marguerite Okoye rally @format:mp4', TYPES, isKnown)).toBe(
      '@person:"Marguerite Okoye" rally @format:mp4'
    );
    // Nothing longer is known: unchanged.
    expect(absorbKnownNames('#person:Wendt election', TYPES, isKnown)).toBe(
      '#person:Wendt election'
    );
  });

  it('nameRunEnd keeps the words that are not part of the picked name', () => {
    const text = '#person:Wendt election';
    const run = entityNameRunAt(text, text.length, TYPES)!;
    expect(text.slice(0, nameRunEnd(text, run, 'Wendt'))).toBe('#person:Wendt');
    const typed = '#person:RT Kessler';
    const kessler = entityNameRunAt(typed, typed.length, TYPES)!;
    expect(nameRunEnd(typed, kessler, 'R.T. Kessler')).toBe(typed.length);
    // A prefix still being typed takes the whole run.
    const partial = '#person:Van';
    expect(nameRunEnd(partial, { ...kessler, end: partial.length }, 'R.T. Kessler')).toBe(
      partial.length
    );
  });
});

describe('typeaheadName', () => {
  it.each([
    ['R.T', 'RT'],
    ['R.T.', 'RT'],
    ['R.T. K', 'RT K'],
    ['rt kessler', 'rt kessler'],
    ['aws.com', 'aws.com'],
    ['3.5', '3.5'],
  ])('%s → %s', (input, out) => {
    expect(typeaheadName(input)).toBe(out);
  });
});
