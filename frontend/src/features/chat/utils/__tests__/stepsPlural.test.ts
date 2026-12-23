/** "1 steps" showed in the chat on dev: the turn summary needs a singular form. */
import { describe, expect, it } from 'vitest';
import en from '@/i18n/locales/en/chat.json';
import fr from '@/i18n/locales/fr/chat.json';

describe('the turn summary', () => {
  it('has one and other forms in every locale', () => {
    for (const locale of [en, fr] as Array<{ TURN: Record<string, string> }>) {
      for (const base of ['WORKING', 'WORKED', 'WORKED_FOR']) {
        expect(locale.TURN[`${base}_one`]).toMatch(/\{\{count\}\}/);
        expect(locale.TURN[`${base}_other`]).toMatch(/\{\{count\}\}/);
        expect(locale.TURN[`${base}_one`]).not.toBe(locale.TURN[`${base}_other`]);
      }
    }
  });
});
