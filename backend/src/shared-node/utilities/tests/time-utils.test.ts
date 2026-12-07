import { describe, it, expect } from 'vitest';
import {
    utcIso,
    fromIso,
    ttlFromNow,
    reverseTimestamp,
    isExpired,
} from '../src/time-utils.js';

describe('utcIso', () => {
    it('returns an ISO 8601 string ending with Z', () => {
        const ts = utcIso();

        expect(ts).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/);
    });

    it('is parseable as a Date', () => {
        const ts = utcIso();
        const dt = new Date(ts);

        expect(dt.getTime()).not.toBeNaN();
    });
});

describe('fromIso', () => {
    it('parses a valid ISO string', () => {
        const dt = fromIso('2025-01-15T10:30:00.000Z');

        expect(dt).toBeInstanceOf(Date);
        expect(dt.getUTCFullYear()).toBe(2025);
        expect(dt.getUTCMonth()).toBe(0); // January
        expect(dt.getUTCDate()).toBe(15);
    });

    it('throws on invalid string', () => {
        expect(() => fromIso('not-a-date')).toThrow(/Invalid ISO timestamp/);
    });
});

describe('ttlFromNow', () => {
    it('returns epoch seconds in the future', () => {
        const nowSec = Math.floor(Date.now() / 1000);
        const ttl = ttlFromNow({ hours: 1 });

        // Should be roughly 3600 seconds from now
        expect(ttl).toBeGreaterThan(nowSec);
        expect(ttl - nowSec).toBeGreaterThanOrEqual(3599);
        expect(ttl - nowSec).toBeLessThanOrEqual(3601);
    });

    it('supports days', () => {
        const nowSec = Math.floor(Date.now() / 1000);
        const ttl = ttlFromNow({ days: 1 });

        const diff = ttl - nowSec;
        expect(diff).toBeGreaterThanOrEqual(86399);
        expect(diff).toBeLessThanOrEqual(86401);
    });

    it('supports minutes', () => {
        const nowSec = Math.floor(Date.now() / 1000);
        const ttl = ttlFromNow({ minutes: 30 });

        const diff = ttl - nowSec;
        expect(diff).toBeGreaterThanOrEqual(1799);
        expect(diff).toBeLessThanOrEqual(1801);
    });

    it('combines hours, days, and minutes', () => {
        const nowSec = Math.floor(Date.now() / 1000);
        const ttl = ttlFromNow({ days: 1, hours: 2, minutes: 30 });

        const expectedSeconds = 86400 + 7200 + 1800;
        const diff = ttl - nowSec;
        expect(diff).toBeGreaterThanOrEqual(expectedSeconds - 1);
        expect(diff).toBeLessThanOrEqual(expectedSeconds + 1);
    });
});

describe('reverseTimestamp', () => {
    it('returns a 13-character zero-padded string', () => {
        const rt = reverseTimestamp();

        expect(rt).toMatch(/^\d{13}$/);
    });

    it('produces newer-first ordering (earlier call > later call)', () => {
        const first = reverseTimestamp();
        const second = reverseTimestamp();

        // first was generated at an earlier (or equal) time, so its reverse
        // timestamp should be >= second's
        expect(first >= second).toBe(true);
    });
});

describe('isExpired', () => {
    it('returns true for epoch seconds in the past', () => {
        const pastEpoch = Math.floor(Date.now() / 1000) - 3600;
        expect(isExpired(pastEpoch)).toBe(true);
    });

    it('returns false for epoch seconds in the future', () => {
        const futureEpoch = Math.floor(Date.now() / 1000) + 3600;
        expect(isExpired(futureEpoch)).toBe(false);
    });

    it('returns true for ISO string in the past', () => {
        expect(isExpired('2020-01-01T00:00:00.000Z')).toBe(true);
    });

    it('returns false for ISO string in the future', () => {
        expect(isExpired('2099-01-01T00:00:00.000Z')).toBe(false);
    });

    it('returns true for Date object in the past', () => {
        expect(isExpired(new Date('2020-01-01'))).toBe(true);
    });

    it('returns false for Date object in the future', () => {
        expect(isExpired(new Date('2099-01-01'))).toBe(false);
    });
});
