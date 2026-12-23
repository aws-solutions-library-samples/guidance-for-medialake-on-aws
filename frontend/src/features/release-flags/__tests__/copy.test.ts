/**
 * Release flags page copy, in every locale.
 *
 * The help line explains what the reset button does, so it must call the button by
 * the label the button carries. A translation that names it differently sends the
 * reader looking for a control that is not on the page.
 */
import { describe, expect, it } from 'vitest';
import en from '@/i18n/locales/en/settings.json';
import fr from '@/i18n/locales/fr/settings.json';

describe.each([
  ['en', en],
  ['fr', fr],
])('release flags copy (%s)', (_locale, settings) => {
  const copy = settings.RELEASE_FLAGS;

  it('names the reset button by its label in the help line', () => {
    expect(copy.LIST_HELP).toContain(copy.RESET);
  });
});
