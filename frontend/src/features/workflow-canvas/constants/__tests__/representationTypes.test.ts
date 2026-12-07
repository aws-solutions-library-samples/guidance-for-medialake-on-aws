import { describe, it, expect } from 'vitest';
import {
  REPRESENTATION_TYPE_OPTIONS,
  TYPES_REQUIRING_DERIVE,
  selectionRequiresDerive,
} from '../representationTypes';

describe('representationTypes', () => {
  it('exposes the agreed vocabulary as {value,label} options', () => {
    const values = REPRESENTATION_TYPE_OPTIONS.map((o) => o.value);
    // Must match PURPOSE_LABELS in shared/utils/purpose.ts, which must in turn
    // match the backend registry in assets/domain/purposes.py. An option the
    // resolver has never heard of deploys fine and fails at the first resolve.
    expect(values).toEqual([
      'source/original',
      'master/preservation',
      'master/mezzanine',
      'master/audio',
      'proxy/viewing',
      'proxy/editing',
      'proxy/web',
      'proxy/audio',
      'proxy/reframe',
      'stem/audio',
      'still/poster',
      'still/thumbnail',
      'still/filmstrip',
      'text/caption',
      'text/transcript',
      'analysis/speech',
      'analysis/audio',
    ]);
    expect(
      REPRESENTATION_TYPE_OPTIONS.every((o) => typeof o.label === 'string' && o.label.length > 0)
    ).toBe(true);
  });

  it('flags the master TYPE as derive-only, not each subtype', () => {
    // Type-level, so a new master subtype is covered the day the backend registers
    // it rather than the day someone remembers to add it here. That is the whole
    // reason purposes gained a type.
    expect([...TYPES_REQUIRING_DERIVE].sort()).toEqual(['master']);
  });

  it('selectionRequiresDerive is true only when a derive-only type is present', () => {
    expect(selectionRequiresDerive(['proxy/viewing'])).toBe(false);
    expect(selectionRequiresDerive(['proxy/viewing', 'master/preservation'])).toBe(true);
    expect(selectionRequiresDerive(['master/mezzanine'])).toBe(true);
    expect(selectionRequiresDerive([])).toBe(false);
  });

  it('every master subtype requires derive, including ones added later', () => {
    // The guard reads the TYPE, so a subtype this file has never heard of is
    // covered without an edit here.
    expect(selectionRequiresDerive(['master/some-future-grade'])).toBe(true);
  });

  it('a subtype that merely CONTAINS a derive-only word does not trip it', () => {
    // A substring match would have flagged this; splitting on '/' does not.
    expect(selectionRequiresDerive(['proxy/remaster'])).toBe(false);
  });
});
