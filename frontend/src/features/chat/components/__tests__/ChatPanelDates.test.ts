import { describe, expect, it } from 'vitest';
import { dateLabelOrNull } from '../../utils/chatTime';

const relativeDateOrNull = (t: unknown) => dateLabelOrNull(t, (at) => `date:${at}`);

describe('the date label the Console chat panel shows for a chat time', () => {
  it.each([0, NaN, Infinity, -5, undefined, null, '2026-12-13', 1e20])(
    'shows no date for %s (not a usable time)',
    (bad) => {
      expect(relativeDateOrNull(bad)).toBeNull();
    }
  );

  it('shows a date for a usable time', () => {
    expect(relativeDateOrNull(1234)).toBe('date:1234');
  });
});
