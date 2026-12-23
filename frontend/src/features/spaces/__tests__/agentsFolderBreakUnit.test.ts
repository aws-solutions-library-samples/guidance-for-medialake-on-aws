/** Hostile tests for the folder rules (names). Each `it` is one attack. */
import { describe, expect, it } from 'vitest';
import { addFolder, cleanName, type Folder } from '@/spaces/agents/src/sessionFolders';

const f = (id: string, name: string, chats: string[] = []): Folder => ({ id, name, chats });

describe('names are plain text with no hidden characters', () => {
  it('keeps markup as text and counts 40 code points', () => {
    expect(cleanName('<img src=x onerror=alert(1)>')).toBe('<img src=x onerror=alert(1)>');
    expect(cleanName('a'.repeat(40))).toBe('a'.repeat(40));
    expect(cleanName('a'.repeat(41))).toBeNull();
  });

  it.each([
    ['Arabic letter mark U+061C (a bidi control)', 'ab\u061Cc'],
    ['soft hyphen U+00AD', 'ab\u00ADc'],
    ['combining grapheme joiner U+034F', 'ab\u034Fc'],
    ['Mongolian vowel separator U+180E', 'ab\u180Ec'],
    ['tag character U+E0041', 'ab\u{E0041}c'],
    ['invisible times/separator U+2062', 'ab\u2062c'],
    ['hangul filler U+3164', 'ab\u3164c'],
  ])('strips %s so it cannot hide or spoof', (_label, raw) => {
    expect(cleanName(raw)).toBe('abc');
  });

  it('a name that is only an invisible character is empty, not accepted', () => {
    expect(cleanName('\u061C')).toBeNull();
    expect(cleanName('\u3164')).toBeNull();
  });
});

describe('duplicate names are found ignoring case and look-alike spellings', () => {
  it('composed and decomposed é count as the same name', () => {
    const base = [f('f-1', 'Caf\u00e9')];
    const decomposed = addFolder(base, 'f-2', 'Cafe\u0301');
    expect(decomposed.ok).toBe(false);
  });

  // Not fixed (the builder's call): "\u0130stanbul" and "istanbul" stay two names. Matching them
  // would also make "Cafe" and "Caf\u00e9" one name, which is more than "ignoring case".
  it('keeps names that differ by an accent or a dotted capital I apart', () => {
    expect(addFolder([f('f-1', 'istanbul')], 'f-2', '\u0130stanbul').ok).toBe(true);
  });
});
