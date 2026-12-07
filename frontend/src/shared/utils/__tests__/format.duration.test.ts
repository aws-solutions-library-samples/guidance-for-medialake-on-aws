/**
 * The duration/compact-number formatters added for the observability surface.
 *
 * Two behaviours are pinned because their absence was the bug: two-unit durations
 * (a single-unit formatter rendered 90 minutes as "2h" — rounding up past the point
 * where an operator would escalate), and locale-derived units (the previous
 * formatters hardcoded English `s`/`m`/`h`/`d` letters that appeared in no locale
 * file and could never be French).
 */

import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n/i18n', () => ({ default: { language: 'en' } }));

import {
  formatCompactNumber,
  formatDuration,
  formatMilliseconds,
  resolvedTimeZone,
} from '../format';

describe('formatDuration', () => {
  it('renders two units so 90 minutes is not "2h"', () => {
    // 1h 30m — the single-unit rounding hid the half hour that decides escalation.
    expect(formatDuration(5400)).toBe('1h 30m');
  });

  it('drops zero middle units rather than padding', () => {
    // 1 day and 5 seconds: the interesting units are the largest two non-zero ones.
    expect(formatDuration(86405)).toBe('1d 5s');
  });

  it('renders sub-minute values in seconds', () => {
    expect(formatDuration(42)).toBe('42s');
  });

  it('renders zero as a real answer, not an absence', () => {
    expect(formatDuration(0)).toBe('0s');
  });

  it('returns empty for the unreadable, distinct from zero', () => {
    // null means "we could not read this queue"; rendering it as 0s would assert
    // an empty queue nobody ever looked at.
    expect(formatDuration(null)).toBe('');
    expect(formatDuration(undefined)).toBe('');
    expect(formatDuration(Number.NaN)).toBe('');
  });
});

describe('formatMilliseconds', () => {
  it('keeps sub-second values in milliseconds', () => {
    expect(formatMilliseconds(340)).toBe('340ms');
  });

  it('rolls over to seconds at one second', () => {
    expect(formatMilliseconds(1234)).toBe('1.2s');
  });

  it('returns empty for the unreadable', () => {
    expect(formatMilliseconds(null)).toBe('');
  });
});

describe('formatCompactNumber', () => {
  it('keeps small counts exact — 47 failed messages is an actionable number', () => {
    expect(formatCompactNumber(47)).toBe('47');
  });

  it('groups below the threshold using the locale separators', () => {
    expect(formatCompactNumber(4321)).toBe('4,321');
  });

  it('compacts once magnitude beats precision', () => {
    expect(formatCompactNumber(1_204_837)).toBe('1.2M');
  });
});

describe('resolvedTimeZone', () => {
  it('returns an IANA zone name', () => {
    // The exact zone is the runner's; the contract is "non-empty and IANA-shaped",
    // which is what the timezone note interpolates.
    expect(resolvedTimeZone()).toMatch(/^[A-Za-z]+([_/][A-Za-z_]+)*$/);
  });
});
