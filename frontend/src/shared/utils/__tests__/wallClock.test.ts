import { afterEach, describe, expect, it } from 'vitest';
import { setPreferredTimeZone } from '../timeZone';
import {
  assetTimeFormatter,
  formatIsoWithOffset,
  formatWallTime,
  TAI_UTC_OFFSET_SECONDS,
  wallOriginMs,
} from '../wallClock';

// 2026-12-14T22:09:07Z as Unix nanoseconds.
const UTC_MS = Date.UTC(2026, 11, 14, 22, 9, 7);
const utcNs = (ms: number) => (BigInt(ms) * 1_000_000n).toString();

describe('wallOriginMs', () => {
  it('reads an epoch_utc start as Unix time', () => {
    expect(wallOriginMs({ start: utcNs(UTC_MS), clock: { kind: 'epoch_utc' } })).toBe(UTC_MS);
  });

  it('takes TAI − UTC off an epoch_tai start', () => {
    const tai = utcNs(UTC_MS + TAI_UTC_OFFSET_SECONDS * 1000);
    expect(wallOriginMs({ start: tai, clock: { kind: 'epoch_tai' } })).toBe(UTC_MS);
  });

  it('adds a declared offset', () => {
    expect(
      wallOriginMs({ start: utcNs(UTC_MS), clock: { kind: 'epoch_utc', offsetSeconds: 1.5 } })
    ).toBe(UTC_MS + 1500);
  });

  it('keeps nanosecond starts exact past a double', () => {
    const ns = `${utcNs(UTC_MS).slice(0, -6)}123456`;
    expect(wallOriginMs({ start: ns, clock: { kind: 'epoch_utc' } })).toBe(UTC_MS);
  });

  it('has no wall time for an unknown clock, no clock or a bad start', () => {
    expect(wallOriginMs({ start: utcNs(UTC_MS), clock: { kind: 'unknown' } })).toBeNull();
    expect(wallOriginMs({ start: utcNs(UTC_MS) })).toBeNull();
    expect(wallOriginMs({ start: '1.5', clock: { kind: 'epoch_utc' } })).toBeNull();
    expect(wallOriginMs(null)).toBeNull();
  });
});

describe('formatting', () => {
  afterEach(() => setPreferredTimeZone(null));

  it('shows time of day and ISO with the zone offset', () => {
    expect(formatWallTime(UTC_MS, 'America/New_York')).toBe('17:09:07');
    expect(formatIsoWithOffset(UTC_MS, 'America/New_York')).toBe('2026-12-14T17:09:07-05:00');
    expect(formatIsoWithOffset(UTC_MS, 'Asia/Kolkata')).toBe('2026-12-15T03:39:07+05:30');
  });

  it('writes +00:00 at UTC', () => {
    expect(formatIsoWithOffset(UTC_MS, 'UTC')).toBe('2026-12-14T22:09:07+00:00');
    expect(formatWallTime(Date.UTC(2026, 11, 14, 0, 0, 1), 'UTC')).toBe('00:00:01');
  });

  it("uses the user's chosen zone by default", () => {
    setPreferredTimeZone('Europe/Paris');
    expect(formatIsoWithOffset(UTC_MS)).toBe('2026-12-14T23:09:07+01:00');
  });

  it('formats asset time from the origin, or falls back', () => {
    const fallback = (ms: number) => `asset ${ms}`;
    expect(assetTimeFormatter(null, fallback)).toBe(fallback);
    setPreferredTimeZone('America/New_York');
    expect(assetTimeFormatter(UTC_MS, fallback)(61_000)).toBe('17:10:08');
  });
});
