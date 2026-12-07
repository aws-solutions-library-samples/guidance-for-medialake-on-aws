/**
 * formatReleaseDate — release dates are calendar days, rendered as the UTC day.
 *
 * `2026-09-19T00:00:00Z` shown in a UTC-7 zone via the instant formatters reads
 * "Sep 18" — the wrong day. The release-date formatter must show Sep 19 no matter
 * where the viewer is, and must keep behaving like a local date for a genuine
 * instant (an in-app publish stamped `now`).
 */
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { formatDate, formatReleaseDate } from '../format';

// A zone west of UTC, where the bug shows: midnight UTC is the previous evening.
const env = (globalThis as unknown as { process: { env: Record<string, string | undefined> } })
  .process.env;

describe('formatReleaseDate', () => {
  const originalTZ = env.TZ;
  beforeEach(() => {
    env.TZ = 'America/Los_Angeles';
  });
  afterEach(() => {
    env.TZ = originalTZ;
  });

  it('renders a midnight-UTC release day as that day, not the viewer-local evening before', () => {
    expect(formatReleaseDate('2026-09-19T00:00:00Z')).toMatch(/Sep(tember)? 19, 2026/);
  });

  it('accepts the bare on-disk form', () => {
    expect(formatReleaseDate('2026-09-19')).toMatch(/Sep(tember)? 19, 2026/);
  });

  it('carries no time of day', () => {
    expect(formatReleaseDate('2026-09-19T00:00:00Z')).not.toMatch(/\d:\d\d/);
  });

  it('formats a genuine instant like a local date', () => {
    const instant = '2026-09-19T23:30:00Z';
    expect(formatReleaseDate(instant)).toBe(formatDate(instant));
  });

  it('is empty for absent or unreadable input', () => {
    expect(formatReleaseDate(undefined)).toBe('');
    expect(formatReleaseDate(null)).toBe('');
    expect(formatReleaseDate('')).toBe('');
    expect(formatReleaseDate('not a date')).toBe('');
  });
});
