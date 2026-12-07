/**
 * Time and date utilities for Media Lake Node.js Lambda functions.
 *
 * Mirrors the Python shared_utilities.time_utils module — same canonical
 * timestamp formatting, TTL calculation, and duration measurement.
 *
 * Usage:
 *   import { utcIso, ttlFromNow, reverseTimestamp } from '@medialake/utilities';
 *
 *   const timestamp = utcIso();              // "2025-01-15T10:30:00.123Z"
 *   const ttl = ttlFromNow({ days: 10 });   // epoch seconds for DynamoDB TTL
 *   const sortKey = reverseTimestamp();       // newest-first DynamoDB sort key
 */

/**
 * Get current UTC time as ISO 8601 string with Z suffix.
 */
export function utcIso(): string {
    return new Date().toISOString();
}

/**
 * Convert a Date to ISO 8601 string with Z suffix.
 */
export function toIso(dt: Date): string {
    return dt.toISOString();
}

/**
 * Parse an ISO 8601 string to a Date.
 */
export function fromIso(s: string): Date {
    const dt = new Date(s);
    if (isNaN(dt.getTime())) {
        throw new Error(`Invalid ISO timestamp: ${s}`);
    }
    return dt;
}

/**
 * Calculate a DynamoDB TTL epoch timestamp from now.
 */
export function ttlFromNow(options: {
    hours?: number;
    days?: number;
    minutes?: number;
}): number {
    const ms =
        (options.hours ?? 0) * 3_600_000 +
        (options.days ?? 0) * 86_400_000 +
        (options.minutes ?? 0) * 60_000;
    return Math.floor((Date.now() + ms) / 1000);
}

/**
 * Generate a reverse timestamp for newest-first DynamoDB sort keys.
 * Uses millisecond precision with zero-padding to 13 digits.
 */
export function reverseTimestamp(): string {
    const maxTs = 9_999_999_999_999;
    const currentTs = Date.now();
    return String(maxTs - currentTs).padStart(13, '0');
}

/**
 * Get current time as milliseconds since epoch.
 */
export function epochMs(): number {
    return Date.now();
}

/**
 * Calculate elapsed milliseconds since a performance.now() start.
 */
export function durationMs(startTime: number): number {
    return performance.now() - startTime;
}

/**
 * Check if a timestamp or TTL has passed.
 *
 * Accepts epoch seconds (number), ISO string, or Date.
 */
export function isExpired(expiry: number | string | Date): boolean {
    const now = Date.now();

    if (typeof expiry === 'number') {
        // Epoch seconds → milliseconds
        return expiry * 1000 < now;
    }
    if (typeof expiry === 'string') {
        return new Date(expiry).getTime() < now;
    }
    if (expiry instanceof Date) {
        return expiry.getTime() < now;
    }
    return false;
}
