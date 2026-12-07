/** "1 steps" showed in the chat on dev: the steps summary needs a singular form. */
import { describe, expect, it } from 'vitest';
import en from '@/i18n/locales/en/chat.json';
import fr from '@/i18n/locales/fr/chat.json';

describe('the steps summary', () => {
  it('has one and other forms in every locale', () => {
    for (const locale of [en, fr] as Array<{ STEPS: Record<string, string> }>) {
      expect(locale.STEPS.SUMMARY_one).toMatch(/\{\{count\}\}/);
      expect(locale.STEPS.SUMMARY_other).toMatch(/\{\{count\}\}/);
      expect(locale.STEPS.SUMMARY_one).not.toBe(locale.STEPS.SUMMARY_other);
    }
  });
});
