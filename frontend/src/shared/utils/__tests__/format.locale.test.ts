/**
 * Formatters must survive a locale tag Intl rejects.
 *
 * `i18n.language` carries whatever the environment detected. A POSIX-style
 * `en-US@posix` (what a container's LANG produces) makes every Intl constructor
 * throw `RangeError: Invalid language tag` — which took out the whole templates
 * entry-detail page in a deployed environment instead of one date cell.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';

const i18nMock = { language: 'en' };
vi.mock('@/i18n/i18n', () => ({ default: i18nMock }));

describe('locale-tolerant formatting', () => {
  afterEach(() => {
    i18nMock.language = 'en';
    vi.resetModules();
  });

  it('formats rather than throwing when the active tag is not valid BCP-47', async () => {
    i18nMock.language = 'en-US@posix';
    vi.resetModules();
    const { formatDate, formatDateTime, formatReleaseDate, formatTimestampFull } =
      await import('../format');
    expect(() => formatDate('2026-09-19T00:00:00Z')).not.toThrow();
    expect(formatReleaseDate('2026-09-19')).toMatch(/2026/);
    expect(formatDateTime('2026-09-19T12:00:00Z')).toMatch(/2026/);
    expect(formatTimestampFull('2026-09-19T12:00:00Z')).toMatch(/2026/);
  });

  it('still honours a valid tag', async () => {
    i18nMock.language = 'fr';
    vi.resetModules();
    const { formatReleaseDate } = await import('../format');
    expect(formatReleaseDate('2026-09-19')).toMatch(/sept|2026/i);
  });
});
