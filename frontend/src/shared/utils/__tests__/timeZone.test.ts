/**
 * The user's time zone: applied by every date formatter, kept in localStorage, and
 * announced to react-i18next so rendered dates refresh.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import i18n from '@/i18n/i18n';
import {
  TIME_ZONE_CHANGED_EVENT,
  isValidTimeZone,
  listTimeZones,
  preferredTimeZone,
  setPreferredTimeZone,
} from '../timeZone';
import { formatDateTime, formatReleaseDate, formatTime, resolvedTimeZone } from '../format';

// 2026-03-10 23:30 UTC: still the 10th in New York, already the 11th in Tokyo.
const INSTANT = '2026-03-10T23:30:00Z';

beforeEach(() => setPreferredTimeZone(null));
afterEach(() => setPreferredTimeZone(null));

describe('setPreferredTimeZone', () => {
  it('stores the zone locally and announces the change', () => {
    const listener = vi.fn();
    i18n.on(TIME_ZONE_CHANGED_EVENT, listener);
    setPreferredTimeZone('Asia/Tokyo');
    i18n.off(TIME_ZONE_CHANGED_EVENT, listener);

    expect(preferredTimeZone()).toBe('Asia/Tokyo');
    expect(localStorage.getItem('mlake-timezone')).toBe('Asia/Tokyo');
    expect(listener).toHaveBeenCalledWith('Asia/Tokyo');
  });

  it('treats an unknown zone as the device zone', () => {
    setPreferredTimeZone('Asia/Tokyo');
    setPreferredTimeZone('Mars/Olympus');
    expect(preferredTimeZone()).toBeNull();
    expect(localStorage.getItem('mlake-timezone')).toBeNull();
  });

  it('does not announce a no-op', () => {
    const listener = vi.fn();
    i18n.on(TIME_ZONE_CHANGED_EVENT, listener);
    setPreferredTimeZone(null);
    i18n.off(TIME_ZONE_CHANGED_EVENT, listener);
    expect(listener).not.toHaveBeenCalled();
  });
});

describe('formatters', () => {
  it('show times in the chosen zone', () => {
    setPreferredTimeZone('Asia/Tokyo');
    expect(formatTime(INSTANT, { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })).toBe(
      '08:30'
    );
    expect(formatDateTime(INSTANT, { day: 'numeric' })).toBe('11');

    setPreferredTimeZone('America/New_York');
    expect(formatDateTime(INSTANT, { day: 'numeric' })).toBe('10');
  });

  it('leave a caller-pinned zone alone', () => {
    setPreferredTimeZone('Asia/Tokyo');
    expect(formatTime(INSTANT, { hour: '2-digit', hourCycle: 'h23', timeZone: 'UTC' })).toBe('23');
    // Release dates are calendar days and stay pinned to UTC.
    expect(formatReleaseDate('2026-03-10')).toContain('10');
  });

  it('name the chosen zone, else the device zone', () => {
    setPreferredTimeZone('Asia/Tokyo');
    expect(resolvedTimeZone()).toBe('Asia/Tokyo');
    setPreferredTimeZone(null);
    expect(resolvedTimeZone()).toBe(Intl.DateTimeFormat().resolvedOptions().timeZone);
  });
});

describe('zone helpers', () => {
  it('validates IANA names', () => {
    expect(isValidTimeZone('Europe/Paris')).toBe(true);
    expect(isValidTimeZone('Mars/Olympus')).toBe(false);
    expect(isValidTimeZone(null)).toBe(false);
  });

  it('lists UTC and real zones', () => {
    const zones = listTimeZones();
    expect(zones).toContain('UTC');
    expect(zones.every(isValidTimeZone)).toBe(true);
  });
});
