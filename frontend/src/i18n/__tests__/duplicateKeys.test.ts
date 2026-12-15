/**
 * No locale JSON file may repeat a key inside one object.
 *
 * `JSON.parse` silently keeps the last value, so a repeated key hides a stale or
 * conflicting translation. This reads the raw text, which the parsed `resources`
 * object cannot show.
 */

import { describe, expect, it } from 'vitest';

const files = import.meta.glob('../locales/**/*.json', {
  query: '?raw',
  import: 'default',
  eager: true,
}) as Record<string, string>;

/** Dotted paths of keys that appear twice in the same object. */
function duplicateKeys(text: string): string[] {
  const dups: string[] = [];
  const stack: Array<Set<string> | null> = [];
  const path: string[] = [];
  const token = /"((?:[^"\\]|\\.)*)"\s*(:)?|([{}[\]])/g;
  let pendingKey: string | null = null;
  for (const m of text.matchAll(token)) {
    if (m[3] === '{') {
      stack.push(new Set());
      path.push(pendingKey ?? '');
      pendingKey = null;
    } else if (m[3] === '[') {
      stack.push(null);
      path.push(pendingKey ?? '');
      pendingKey = null;
    } else if (m[3]) {
      stack.pop();
      path.pop();
      pendingKey = null;
    } else if (m[2]) {
      const keys = stack[stack.length - 1];
      if (keys) {
        if (keys.has(m[1])) dups.push([...path, m[1]].filter(Boolean).join('.'));
        keys.add(m[1]);
      }
      pendingKey = m[1];
    } else {
      pendingKey = null;
    }
  }
  return dups;
}

describe('locale files', () => {
  it('finds the locale files', () => {
    expect(Object.keys(files).length).toBeGreaterThan(0);
  });

  it('detects a repeated key', () => {
    expect(duplicateKeys('{"A":{"X":"1","X":"1"}}')).toEqual(['A.X']);
  });

  it.each(Object.entries(files))('%s has no duplicate keys', (_name, text) => {
    expect(duplicateKeys(text)).toEqual([]);
  });
});
