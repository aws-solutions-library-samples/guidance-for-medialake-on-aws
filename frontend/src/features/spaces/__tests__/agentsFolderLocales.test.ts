/**
 * The words of folders, in English and French. Every text this work adds says "conversation",
 * never "chat" or "session" (the owner's answer Q38). Every key is in both languages, with the
 * same placeholders, and the French is not the English.
 */
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const HERE = dirname(fileURLToPath(import.meta.url));
const SOURCE = join(HERE, '../../../../../extensions/spaces/agents/1.0.0');
const read = (lang: string) =>
  JSON.parse(readFileSync(join(SOURCE, 'locales', `${lang}.json`), 'utf8')) as Record<
    string,
    Record<string, string>
  >;
const EN = read('en');
const FR = read('fr');

/** The SESSIONS keys that existed before folders. Three of them still say "session" (not ours). */
const BEFORE_FOLDERS = new Set([
  'DELETE',
  'DELETE_CONFIRM',
  'CANCEL',
  'DELETE_ACTION',
  'NEW_CONVERSATION',
  'NEW',
  'SEARCH_LABEL',
  'SEARCH_PLACEHOLDER',
  'GROUP_PINNED',
  'GROUP_TODAY',
  'GROUP_YESTERDAY',
  'GROUP_WEEK',
  'GROUP_OLDER',
  'SHOW_OLDER',
  'HIDE_OLDER',
  'EMPTY',
  'NO_MATCH',
  'COUNT',
  'EXPAND',
  'COLLAPSE',
  'CLOSE_LIST',
  'OPEN_LIST',
  'RESIZE',
  'RENAME',
  'RENAME_LABEL',
  'RENAME_ACTION',
  'PIN',
  'UNPIN',
  'PIN_FULL',
  'PIN_FAILED',
  'ACTIONS_NAMED',
  'MORE',
]);

const added = (lang: Record<string, Record<string, string>>): Record<string, string> => ({
  ...Object.fromEntries(
    Object.entries(lang.SESSIONS)
      .filter(([key]) => !BEFORE_FOLDERS.has(key))
      .map(([key, value]) => [`SESSIONS.${key}`, value])
  ),
  'START.IN_FOLDER': lang.START.IN_FOLDER,
  'START.IN_FOLDER_CLEAR': lang.START.IN_FOLDER_CLEAR,
});
const ENGLISH = added(EN);
const FRENCH = added(FR);
const placeholders = (text: string) =>
  [...text.matchAll(/{{\s*(\w+)\s*}}/g)].map((m) => m[1]).sort();

describe('folder texts', () => {
  it('finds the keys this work added (so the scans below are not empty)', () => {
    expect(Object.keys(ENGLISH).length).toBeGreaterThan(40);
    expect(ENGLISH['SESSIONS.NEW_FOLDER']).toBe('New folder');
  });

  it('never says chat or session in a new English text', () => {
    const bad = Object.entries(ENGLISH).filter(([, text]) => /\b(chat|session)s?\b/i.test(text));
    expect(bad).toEqual([]);
  });

  it('has every key in French, and no extra one', () => {
    expect(Object.keys(FRENCH).sort()).toEqual(Object.keys(ENGLISH).sort());
  });

  it('keeps the placeholders of every text', () => {
    for (const [key, text] of Object.entries(ENGLISH)) {
      expect(placeholders(FRENCH[key]), key).toEqual(placeholders(text));
    }
  });

  it('is French, not a copy of the English', () => {
    const same = Object.entries(ENGLISH).filter(([key, text]) => FRENCH[key] === text);
    expect(same).toEqual([]);
    for (const text of Object.values(FRENCH)) expect(text.trim()).not.toBe('');
  });

  it('says conversation (or dossier) in the French texts that name the things', () => {
    expect(FRENCH['SESSIONS.MOVED']).toMatch(/Conversation/);
    expect(FRENCH['SESSIONS.FOLDER_NEW_CONVERSATION']).toMatch(/conversation/i);
    expect(Object.values(FRENCH).some((t) => /\bsessions?\b|\bchats?\b/i.test(t))).toBe(false);
  });
});
