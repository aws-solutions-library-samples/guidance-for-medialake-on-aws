/**
 * Shared tokenizer tests.
 *
 * Two grammars are exercised side by side on purpose. The point of this module is that one
 * segmentation serves both surfaces, so a test that only ran the `#` spec would not notice a
 * change that broke `@` — and chat's own suite, which covers `#` thoroughly through
 * `readMentionAt`, already exists. What is unique here is the *pair*.
 */

import { describe, expect, it } from 'vitest';
import { createTokenGrammar, needsQuoting, quoteIfNeeded } from '../grammar';

/** Chat's spec: identity tokens, separator required, 3 segments. */
const ENTITY = createTokenGrammar({ sigil: '#', requireSeparator: true, maxSegments: 3 });

/** Search's spec: value tokens, bare form allowed, 2 segments. */
const VALUE = createTokenGrammar({ sigil: '@', requireSeparator: false, maxSegments: 2 });

describe('readTokenAt', () => {
  it('cuts the full 3-segment entity form', () => {
    const scan = ENTITY.readTokenAt('#person:name:"Ted Calder"', 0);
    expect(scan).toEqual({
      segments: ['person', 'name', 'Ted Calder'],
      trailingSeparator: false,
      end: 25,
    });
  });

  it('cuts the bare value form, which the entity grammar rejects', () => {
    expect(VALUE.readTokenAt('@mp4', 0)).toEqual({
      segments: ['mp4'],
      trailingSeparator: false,
      end: 4,
    });
    // Same shape, `#` spec: no separator, so it is prose.
    expect(ENTITY.readTokenAt('#mp4', 0)).toBeNull();
  });

  it('cuts the field-qualified value form', () => {
    expect(VALUE.readTokenAt('@format:mp4', 0)).toEqual({
      segments: ['format', 'mp4'],
      trailingSeparator: false,
      end: 11,
    });
  });

  it('reports a pending final segment rather than an empty value', () => {
    // The distinction the composer needs: "not typed yet" vs "the empty string".
    expect(VALUE.readTokenAt('@format:', 0)).toEqual({
      segments: ['format', ''],
      trailingSeparator: true,
      end: 8,
    });
    expect(VALUE.readTokenAt('@format:""', 0)).toEqual({
      segments: ['format', ''],
      trailingSeparator: false,
      end: 10,
    });
  });

  it('returns null for a lone sigil', () => {
    expect(VALUE.readTokenAt('@', 0)).toBeNull();
    expect(VALUE.readTokenAt('@ mp4', 0)).toBeNull();
    expect(ENTITY.readTokenAt('#', 0)).toBeNull();
  });

  it('returns null when an identifier position holds a non-identifier', () => {
    // A separator follows, so segment 0 is a FIELD ID / TYPE position and must be an
    // identifier. Half-parsing `a.b` as a field would filter on something the user never
    // named while looking like it understood the input.
    //
    // This is the DEFAULT alphabet. A surface whose ids really are dotted widens it with
    // `identRe` — see the test below.
    expect(VALUE.readTokenAt('@a.b:c', 0)).toBeNull();
    expect(ENTITY.readTokenAt('#a.b:c', 0)).toBeNull();
  });

  it('admits a dotted identifier when the surface widens identRe', () => {
    // Search's real spec. Its field ids ARE dotted (`asset.format`, `content.documentKind`), so
    // the default alphabet made those fields unnameable: `@asset.format:mp4` produced no token
    // and went to the server as literal query text.
    //
    // Per-surface rather than global because the cost of a false positive differs. Chat keeps
    // the strict alphabet: there an unknown type BLOCKS message send, so `#see fig.2: here`
    // tokenizing would turn an ordinary message into one the user cannot send.
    const DOTTED = createTokenGrammar({
      sigil: '@',
      requireSeparator: false,
      maxSegments: 2,
      identRe: /[A-Za-z0-9_.-]/,
    });
    expect(DOTTED.readTokenAt('@asset.format:mp4', 0)).toMatchObject({
      segments: ['asset.format', 'mp4'],
    });
    // The bare value form is untouched — that position was always permissive.
    expect(DOTTED.readTokenAt('@sunset.jpg', 0)).toMatchObject({ segments: ['sunset.jpg'] });
  });

  it('allows a free value in segment 0 when no separator follows', () => {
    // `@sunset.jpg` is the bare VALUE form. An identifier-only scan truncated it to `sunset`.
    expect(VALUE.readTokenAt('@sunset.jpg', 0)).toEqual({
      segments: ['sunset.jpg'],
      trailingSeparator: false,
      end: 11,
    });
  });

  it('accepts a quoted bare value but not a quoted field id', () => {
    expect(VALUE.readTokenAt('@"sunset over bay"', 0)).toEqual({
      segments: ['sunset over bay'],
      trailingSeparator: false,
      end: 18,
    });
    expect(VALUE.readTokenAt('@"format":mp4', 0)).toBeNull();
  });

  it('stops at maxSegments and leaves the rest to the caller', () => {
    const scan = VALUE.readTokenAt('@format:mp4:extra', 0);
    // 2-segment grammar: `:extra` is trailing text, not a third segment.
    expect(scan).toEqual({ segments: ['format', 'mp4'], trailingSeparator: false, end: 11 });

    const entityScan = ENTITY.readTokenAt('#a:b:c:d', 0);
    expect(entityScan).toEqual({ segments: ['a', 'b', 'c'], trailingSeparator: false, end: 6 });
  });

  it('lets a quoted segment carry spaces and colons', () => {
    expect(VALUE.readTokenAt('@title:"a: b c"', 0)).toEqual({
      segments: ['title', 'a: b c'],
      trailingSeparator: false,
      end: 15,
    });
  });

  it('tolerates an unclosed quote by consuming to end of text', () => {
    // Mid-typing state. The alternative — returning null — would make the token vanish and
    // reappear as the closing quote is typed.
    expect(VALUE.readTokenAt('@title:"a b', 0)).toEqual({
      segments: ['title', 'a b'],
      trailingSeparator: false,
      end: 11,
    });
  });
});

describe('scanTokens', () => {
  it('finds only word-boundary tokens', () => {
    // An email address is the case that matters: `@` mid-word is not a token.
    expect(VALUE.scanTokens('mail user@example.com now')).toEqual([]);
    expect(VALUE.scanTokens('a @mp4 b').map((t) => t.raw)).toEqual(['@mp4']);
  });

  it('does not treat a bracketed token as a token', () => {
    // `(@format:mp4)` is far likelier to be prose ABOUT the syntax than a use of it.
    expect(VALUE.scanTokens('see (@format:mp4)')).toEqual([]);
  });

  it('finds several non-overlapping tokens with their offsets', () => {
    const tokens = VALUE.scanTokens('@mp4 sunset @approved');
    expect(tokens.map((t) => [t.start, t.end, t.raw])).toEqual([
      [0, 4, '@mp4'],
      [12, 21, '@approved'],
    ]);
  });

  it('finds no token in a doubled sigil, leaving it as literal text', () => {
    // Verified rather than assumed: `@@format:mp4` yields nothing. At index 0 segment 0 reads
    // `@format`, which fails the identifier check before the separator; index 1 is not a word
    // boundary. A typo becomes literal query text, which is the safe default here.
    expect(VALUE.scanTokens('@@format:mp4')).toEqual([]);
  });

  it('skips near-misses without swallowing following tokens', () => {
    expect(ENTITY.scanTokens('#fff and #person:name:Ted').map((t) => t.raw)).toEqual([
      '#person:name:Ted',
    ]);
  });
});

describe('detectActiveToken', () => {
  it('reports segment 0 while the first segment is being typed', () => {
    expect(VALUE.detectActiveToken('@mp', 3)).toEqual({
      start: 0,
      end: 3,
      segmentIndex: 0,
      precedingSegments: [],
      fragment: 'mp',
      quoted: false,
    });
  });

  it('ignores requireSeparator, so a bare prefix still drives suggestions', () => {
    // `#per` is not a committed mention but IS the moment the type picker is needed.
    expect(ENTITY.readTokenAt('#per', 0)).toBeNull();
    expect(ENTITY.detectActiveToken('#per', 4)?.segmentIndex).toBe(0);
  });

  it('reports the later segment with its predecessors', () => {
    expect(VALUE.detectActiveToken('@format:mp', 10)).toEqual({
      start: 0,
      end: 10,
      segmentIndex: 1,
      precedingSegments: ['format'],
      fragment: 'mp',
      quoted: false,
    });
    expect(ENTITY.detectActiveToken('#person:name:To', 15)).toEqual({
      start: 0,
      end: 15,
      segmentIndex: 2,
      precedingSegments: ['person', 'name'],
      fragment: 'To',
      quoted: false,
    });
  });

  it('stays inside an unclosed quote across spaces', () => {
    // The regression this guards: a backward scan that stopped at the first whitespace would
    // close the picker exactly where multi-word completion is wanted.
    const active = ENTITY.detectActiveToken('#person:name:"Ted Cal', 21);
    expect(active).toMatchObject({ segmentIndex: 2, fragment: 'Ted Cal', quoted: true });
  });

  it('finds the token even when earlier text contains spaces', () => {
    const active = VALUE.detectActiveToken('sunset over bay @for', 20);
    expect(active).toMatchObject({ start: 16, segmentIndex: 0, fragment: 'for' });
  });

  it('returns null once the token has terminated before the caret', () => {
    expect(VALUE.detectActiveToken('@mp4 sunset', 11)).toBeNull();
    expect(ENTITY.detectActiveToken('#person:name:"Ted" and', 22)).toBeNull();
  });

  it('returns null past the last segment the grammar allows', () => {
    // `@a:b:c` — segment 2 does not exist in a 2-segment grammar.
    expect(VALUE.detectActiveToken('@a:b:c', 6)).toBeNull();
  });

  it('returns null when there is no sigil before the caret', () => {
    expect(VALUE.detectActiveToken('sunset', 6)).toBeNull();
    expect(VALUE.detectActiveToken('user@example', 12)).toBeNull();
  });

  it('returns the empty fragment right after the sigil', () => {
    // Typing `@` alone should open the picker unfiltered.
    expect(VALUE.detectActiveToken('@', 1)).toMatchObject({ segmentIndex: 0, fragment: '' });
  });
});

describe('serializeSegments', () => {
  it('round-trips through readTokenAt', () => {
    const segments = ['title', 'a: b c'];
    const raw = VALUE.serializeSegments(segments);
    expect(raw).toBe('@title:"a: b c"');
    expect(VALUE.readTokenAt(raw, 0)?.segments).toEqual(segments);
  });

  it('quotes only what would re-segment', () => {
    expect(VALUE.serializeSegments(['format', 'mp4'])).toBe('@format:mp4');
    expect(ENTITY.serializeSegments(['person', 'name', 'Ted Calder'])).toBe(
      '#person:name:"Ted Calder"'
    );
  });
});

describe('quoting helpers', () => {
  it('quotes on whitespace, colon or quote', () => {
    expect(needsQuoting('a b')).toBe(true);
    expect(needsQuoting('a:b')).toBe(true);
    expect(needsQuoting('a"b')).toBe(true);
    expect(needsQuoting('mp4')).toBe(false);
    expect(needsQuoting('launch-master.mov')).toBe(false);
  });

  it('leaves a safe value alone', () => {
    expect(quoteIfNeeded('mp4')).toBe('mp4');
    expect(quoteIfNeeded('a b')).toBe('"a b"');
  });
});

describe('the two grammars do not tokenize each other', () => {
  it('is why the sigil is bound at construction', () => {
    expect(ENTITY.scanTokens('@format:mp4')).toEqual([]);
    expect(VALUE.scanTokens('#person:name:Ted')).toEqual([]);
  });
});
