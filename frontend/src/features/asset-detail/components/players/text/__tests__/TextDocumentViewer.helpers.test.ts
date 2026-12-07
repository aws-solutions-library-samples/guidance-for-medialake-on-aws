/**
 * TextDocumentViewer pure-helper tests: format classification, the CSV
 * parser, and JSON pretty-printing. The component's fetch/render path is
 * exercised by the type system + the registry routing tests; these cover the
 * logic that decides WHAT gets rendered.
 */

import { describe, it, expect } from 'vitest';
import {
  textKindForFormat,
  parseCsv,
  prettyJson,
} from '@/features/asset-detail/components/players/text/textFormats';

describe('textKindForFormat', () => {
  it.each([
    ['md', 'markdown'],
    ['markdown', 'markdown'],
    ['json', 'json'],
    ['jsonl', 'json'],
    ['ndjson', 'json'],
    ['csv', 'csv'],
    ['txt', 'plain'],
    ['vtt', 'plain'],
    // html/xml are deliberately SOURCE views (never injected markup).
    ['html', 'plain'],
    ['xml', 'plain'],
    ['weirdext', 'plain'],
  ])('%s → %s', (format, kind) => {
    expect(textKindForFormat(format)).toBe(kind);
  });

  it('is case-insensitive', () => {
    expect(textKindForFormat('MD')).toBe('markdown');
  });
});

describe('parseCsv', () => {
  it('parses simple rows', () => {
    const { rows, truncated } = parseCsv('a,b,c\n1,2,3\n', 100);
    expect(rows).toEqual([
      ['a', 'b', 'c'],
      ['1', '2', '3'],
    ]);
    expect(truncated).toBe(false);
  });

  it('handles quoted fields with commas, escaped quotes and embedded newlines', () => {
    const { rows } = parseCsv('name,note\n"Smith, Jane","said ""hi""\nand left"\n', 100);
    expect(rows).toEqual([
      ['name', 'note'],
      ['Smith, Jane', 'said "hi"\nand left'],
    ]);
  });

  it('handles CRLF line endings', () => {
    const { rows } = parseCsv('a,b\r\n1,2\r\n', 100);
    expect(rows).toEqual([
      ['a', 'b'],
      ['1', '2'],
    ]);
  });

  it('truncates at the row cap and says so', () => {
    const text = Array.from({ length: 10 }, (_, i) => `r${i}`).join('\n');
    const { rows, truncated } = parseCsv(text, 5);
    expect(rows).toHaveLength(5);
    expect(truncated).toBe(true);
  });

  it('keeps a final unterminated row', () => {
    const { rows } = parseCsv('a,b\n1,2', 100);
    expect(rows).toEqual([
      ['a', 'b'],
      ['1', '2'],
    ]);
  });
});

describe('prettyJson', () => {
  it('pretty-prints an object', () => {
    expect(prettyJson('{"a":1}', 'json')).toBe('{\n  "a": 1\n}');
  });

  it('pretty-prints JSONL line by line', () => {
    expect(prettyJson('{"a":1}\n{"b":2}\n', 'jsonl')).toBe('{\n  "a": 1\n}\n{\n  "b": 2\n}');
  });

  it('returns null for malformed input (the viewer falls back to raw text)', () => {
    expect(prettyJson('{not json', 'json')).toBeNull();
  });
});
