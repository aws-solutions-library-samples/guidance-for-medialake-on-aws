/**
 * Summary and help fallbacks for node versions that predate `summary` and `help`.
 */

import { describe, it, expect } from 'vitest';
import { readFileSync, readdirSync, existsSync, statSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { HELP_CAP, firstSentence, flattenWhitespace, helpFallback } from '../firstSentence';

describe('firstSentence', () => {
  it.each([
    [
      'ends at a full stop',
      'Turns an asset into vectors. It needs a model.',
      'Turns an asset into vectors.',
    ],
    ['ends at ! and ?', 'Stop here! Then go.', 'Stop here!'],
    [
      'the whole text when there is one sentence',
      'Turns an asset into vectors',
      'Turns an asset into vectors',
    ],
    [
      'skips e.g.',
      'Where the list is, e.g. speakers or segments. More.',
      'Where the list is, e.g. speakers or segments.',
    ],
    [
      'skips i.e.',
      'The tail, i.e. the last part, is kept. More.',
      'The tail, i.e. the last part, is kept.',
    ],
    [
      'skips a capitalised E.g.',
      'E.g. a speaker list is fine. More.',
      'E.g. a speaker list is fine.',
    ],
    ['skips a decimal', 'Default 0.03 of turns. More.', 'Default 0.03 of turns.'],
    [
      'skips a version number',
      "face-name 1.2.0's clusters stay. More.",
      "face-name 1.2.0's clusters stay.",
    ],
    [
      'skips a dot inside backticks',
      'Reads `model.kind` first. Then the rest.',
      'Reads `model.kind` first.',
    ],
    ['skips a full stop inside backticks', 'Use `a. b` here. Next.', 'Use `a. b` here.'],
    [
      'skips a dotted path',
      'Reads inputs.data.asset_id when set. Otherwise none.',
      'Reads inputs.data.asset_id when set.',
    ],
    [
      'skips an ellipsis',
      'Supports {{...}} references. Private ones are refused.',
      'Supports {{...}} references.',
    ],
    ['keeps a closing bracket', 'WebP quality (1-100.) Higher is larger.', 'WebP quality (1-100.)'],
    [
      'keeps a closing quote',
      "Defaults to 'Who is this?' Then more.",
      "Defaults to 'Who is this?'",
    ],
    ['flattens whitespace first', 'Line one\n  continues.   Second.', 'Line one continues.'],
    [
      'leaves an i18n key whole',
      'WORKFLOWS.CONDITIONAL_BRANCH.FIELD.DESCRIPTION',
      'WORKFLOWS.CONDITIONAL_BRANCH.FIELD.DESCRIPTION',
    ],
  ])('%s', (_name, input, expected) => {
    expect(firstSentence(input)).toBe(expected);
  });

  it('returns an empty string for empty, null and undefined', () => {
    expect(firstSentence('')).toBe('');
    expect(firstSentence(null)).toBe('');
    expect(firstSentence(undefined)).toBe('');
  });

  it('does not treat a word ending in "e.g." as the abbreviation', () => {
    expect(firstSentence('Use the.g. Then more.')).toBe('Use the.g.');
  });
});

describe('helpFallback', () => {
  it('shows a short first sentence whole, with More when there is more text', () => {
    expect(helpFallback('Explicit asset id. Normally carried by the upstream output.')).toEqual({
      text: 'Explicit asset id.',
      hasMore: true,
    });
  });

  it('has no More when the description is the sentence', () => {
    expect(helpFallback('Tile height in pixels.')).toEqual({
      text: 'Tile height in pixels.',
      hasMore: false,
    });
  });

  it('cuts a long first sentence at a word boundary with an ellipsis, within the cap', () => {
    const long =
      'Minimum share of joinable aligned words that must receive Whisper probability before output is accepted by the gate.';
    const { text, hasMore } = helpFallback(long);
    expect(text.length).toBeLessThanOrEqual(HELP_CAP);
    expect(text.endsWith('…')).toBe(true);
    expect(hasMore).toBe(true);
    // The cut lands between words: the text before the ellipsis is a prefix ending at a word.
    const body = text.slice(0, -1);
    expect(long.startsWith(body)).toBe(true);
    expect(long[body.length]).toBe(' ');
  });

  it('drops trailing punctuation before the ellipsis', () => {
    const text = helpFallback(
      `${'word '.repeat(17)}tail, more words follow here and here and here.`
    ).text;
    expect(text).not.toMatch(/[,;:]…$/);
  });

  it('cuts a single unbroken word hard rather than overrunning the cap', () => {
    const { text } = helpFallback('x'.repeat(200));
    expect(text.length).toBe(HELP_CAP);
  });

  it('honours a custom cap', () => {
    expect(helpFallback('One two three four five six.', 12).text.length).toBeLessThanOrEqual(12);
  });
});

describe('fallbacks over the node corpus', () => {
  // Every node version that predates `help` falls back to its descriptions, so every
  // fallback line in the tree must fit the cap.
  const here = dirname(fileURLToPath(import.meta.url));
  const nodesRoot = resolve(here, '../../../../../../extensions/nodes');

  const descriptions: string[] = [];
  for (const node of readdirSync(nodesRoot)) {
    const dir = resolve(nodesRoot, node);
    // Shared files (AUTHORING.md, retired.yaml) sit beside the node directories.
    if (!statSync(dir).isDirectory()) continue;
    const versions = readdirSync(dir).filter((v) =>
      existsSync(resolve(dir, v, 'node-manifest.json'))
    );
    for (const version of versions) {
      const manifest = JSON.parse(
        readFileSync(resolve(dir, version, 'node-manifest.json'), 'utf8')
      );
      for (const p of manifest.parameters ?? []) {
        if (typeof p.description === 'string' && p.description) descriptions.push(p.description);
        for (const c of p.children ?? []) {
          if (typeof c.description === 'string' && c.description) descriptions.push(c.description);
        }
      }
    }
  }

  it('finds the corpus', () => {
    expect(descriptions.length).toBeGreaterThan(1000);
  });

  it('every fallback help line fits the cap and is never empty', () => {
    const over = descriptions
      .map((d) => helpFallback(d).text)
      .filter((t) => t.length > HELP_CAP || t.length === 0);
    expect(over).toEqual([]);
  });

  it('every first sentence is a prefix of its flattened description', () => {
    const broken = descriptions.filter((d) => !flattenWhitespace(d).startsWith(firstSentence(d)));
    expect(broken).toEqual([]);
  });
});
