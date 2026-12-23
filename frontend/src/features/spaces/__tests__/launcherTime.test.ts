import { describe, expect, it } from 'vitest';
import { newestFirst, shortTime, usableTime } from '../launcherTime';

const NOW = Date.UTC(2026, 11, 13, 12, 0, 0);
const H = 3600_000;

describe('shortTime', () => {
  it('reads minutes under an hour', () => {
    expect(shortTime(NOW, NOW - 5 * 60_000, 'en')).toMatch(/^5\s?m/);
  });
  it('reads hours under a day', () => {
    expect(shortTime(NOW, NOW - 2 * H, 'en')).toMatch(/^2\s?h/);
    expect(shortTime(NOW, NOW - 23 * H, 'en')).toMatch(/^23\s?h/);
  });
  it('reads a short date from a day on', () => {
    expect(shortTime(NOW, NOW - 24 * H, 'en')).toMatch(/Dec 12|Dec 11/);
    expect(shortTime(NOW, Date.UTC(2026, 8, 16, 12), 'en')).toBe('Sep 16');
  });
  it('speaks French', () => {
    expect(shortTime(NOW, NOW - 2 * H, 'fr')).toMatch(/2/);
    expect(shortTime(NOW, Date.UTC(2026, 8, 16, 12), 'fr')).toMatch(/16 sept/);
  });
  it('treats a time in the future, and one under a minute old, as now', () => {
    expect(shortTime(NOW, NOW + H, 'en')).toBe('now');
    expect(shortTime(NOW, NOW - 30_000, 'en')).toBe('now');
    expect(shortTime(NOW, NOW - 30_000, 'fr')).toBe('maintenant');
  });
  it('rounds minutes and hours down, never up', () => {
    expect(shortTime(NOW, NOW - 89_000, 'en')).toMatch(/^1\D+min/);
    expect(shortTime(NOW, NOW - 59 * 60_000 - 59_000, 'en')).toMatch(/^59\D+min/);
    expect(shortTime(NOW, NOW - (2 * H - 1000), 'en')).toMatch(/^1\D+hr/);
  });
  it('has no minus sign, in English or French', () => {
    for (const lang of ['en', 'fr']) {
      expect(shortTime(NOW, NOW - 2 * H, lang)).not.toMatch(/-/);
      expect(shortTime(NOW, NOW - 5 * 60_000, lang)).not.toMatch(/-/);
    }
    expect(shortTime(NOW, NOW - 2 * H, 'fr')).toMatch(/^il y a 2/);
    expect(shortTime(NOW, NOW - 2 * H, 'en')).toMatch(/^2\D+hr\.? ago$/);
  });
  it.each([undefined, null, NaN, Infinity, -Infinity, -5, 0, 1e20, '2026-12-13', {}])(
    'gives an empty string, not a throw, for %s',
    (bad) => {
      expect(shortTime(NOW, bad, 'en')).toBe('');
      expect(usableTime(bad)).toBeNull();
    }
  );
  it('sorts newest first and puts unusable times last, in their own order', () => {
    const rows = [
      { n: 'bad1', t: NaN },
      { n: 'old', t: 1000 },
      { n: 'bad2', t: undefined },
      { n: 'new', t: 5000 },
    ];
    const sorted = [...rows].sort((a, b) => newestFirst(a.t, b.t)).map((r) => r.n);
    expect(sorted).toEqual(['new', 'old', 'bad1', 'bad2']);
  });
});
