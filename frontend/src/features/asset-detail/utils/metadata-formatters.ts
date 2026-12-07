/**
 * Metadata Formatters
 *
 * Utility functions for formatting metadata values for display.
 * All formatters support internationalization via browser locale or i18next.
 */

import i18n from '@/i18n/i18n';
import type { TranslateFn } from '@/i18n';
import {
  formatDate as sharedFormatDate,
  formatDateTime as sharedFormatDateTime,
} from '@/shared/utils/format';
import {
  formatBitrate as sharedFormatBitrate,
  formatBytes as sharedFormatBytes,
  formatSampleRate as sharedFormatSampleRate,
} from '@/shared/utils/fieldValue';

/**
 * Typed translation function bound to i18n instance.
 * Avoids `as any` casts when calling i18n.t() with dynamic keys.
 */
const t: TranslateFn = (key: string, options?: Record<string, unknown>) =>
  String(i18n.t(key, options as never));

/**
 * Format duration in seconds to human-readable time string.
 * Returns HH:MM:SS for durations >= 1 hour, MM:SS otherwise.
 *
 * @param seconds - Duration in seconds
 * @returns Formatted time string (e.g., "1:23:45" or "5:30")
 */
export function formatDuration(seconds: number): string {
  const totalSeconds = Math.floor(seconds);
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const secs = totalSeconds % 60;

  const paddedMinutes = minutes.toString().padStart(2, '0');
  const paddedSeconds = secs.toString().padStart(2, '0');

  if (hours > 0) {
    return `${hours}:${paddedMinutes}:${paddedSeconds}`;
  }

  return `${minutes}:${paddedSeconds}`;
}

/**
 * Format file size in bytes to human-readable string.
 * Uses binary units (1 KB = 1024 bytes).
 *
 * @param bytes - File size in bytes
 * @returns Formatted size string (e.g., "1.5 MB", "256 KB")
 */
export function formatFileSize(bytes: number): string {
  // Delegate to the shared implementation (single source of truth), which the
  // untyped field-value formatter also uses so a `*_bytes` field anywhere in the
  // app renders identically to a size shown here.
  return sharedFormatBytes(bytes);
}

/**
 * Get the current locale from i18next or fallback to browser locale
 */
function getCurrentLocale(): string {
  return i18n.language || navigator.language || 'en';
}

/**
 * Format ISO date string to localized date string.
 *
 * @param isoDate - ISO 8601 date string
 * @param options - Intl.DateTimeFormat options
 * @returns Formatted date string
 */
export function formatDate(isoDate: string, options?: Intl.DateTimeFormatOptions): string {
  // Delegate to the canonical locale-aware formatter (single source of truth).
  return sharedFormatDate(isoDate, options);
}

/**
 * Format ISO date string to localized date and time string.
 *
 * @param isoDate - ISO 8601 date string
 * @returns Formatted date and time string
 */
export function formatDateTime(isoDate: string): string {
  return sharedFormatDateTime(isoDate);
}

/**
 * Relative time units for calculation
 */
const RELATIVE_TIME_UNITS: Array<{
  unit: Intl.RelativeTimeFormatUnit;
  ms: number;
  i18nKey: string;
}> = [
  { unit: 'year', ms: 365 * 24 * 60 * 60 * 1000, i18nKey: 'TIME.YEARS_AGO' },
  { unit: 'month', ms: 30 * 24 * 60 * 60 * 1000, i18nKey: 'TIME.MONTHS_AGO' },
  { unit: 'week', ms: 7 * 24 * 60 * 60 * 1000, i18nKey: 'TIME.WEEKS_AGO' },
  { unit: 'day', ms: 24 * 60 * 60 * 1000, i18nKey: 'TIME.DAYS_AGO' },
  { unit: 'hour', ms: 60 * 60 * 1000, i18nKey: 'TIME.HOURS_AGO' },
  { unit: 'minute', ms: 60 * 1000, i18nKey: 'TIME.MINUTES_AGO' },
  { unit: 'second', ms: 1000, i18nKey: 'TIME.SECONDS_AGO' },
];

/**
 * Format a timestamp to relative time using i18next translations.
 * Uses proper pluralization based on the current language.
 *
 * @param timestamp - Unix timestamp in milliseconds
 * @returns Localized relative time string (e.g., "2 minutes ago", "il y a 2 minutes")
 *
 * @example
 * ```ts
 * formatRelativeTime(Date.now() - 60000); // "1 minute ago" or "il y a 1 minute"
 * formatRelativeTime(Date.now() - 3600000); // "1 hour ago" or "il y a 1 heure"
 * ```
 */
export function formatRelativeTime(timestamp: number): string {
  const now = Date.now();
  const diff = now - timestamp;

  // Handle future dates (negative diff)
  if (diff < 0) {
    return formatRelativeTimeFuture(Math.abs(diff));
  }

  // Just now (less than 10 seconds ago)
  if (diff < 10000) {
    return t('TIME.JUST_NOW');
  }

  // Find the appropriate unit
  for (const { ms, i18nKey } of RELATIVE_TIME_UNITS) {
    const value = Math.floor(diff / ms);
    if (value >= 1) {
      return t(i18nKey, { count: value });
    }
  }

  return t('TIME.JUST_NOW');
}

/**
 * Format a future relative time.
 *
 * @param diff - Time difference in milliseconds (positive value)
 * @returns Localized future time string (e.g., "in 2 minutes")
 */
function formatRelativeTimeFuture(diff: number): string {
  const futureUnits: Array<{
    ms: number;
    i18nKey: string;
  }> = [
    { ms: 24 * 60 * 60 * 1000, i18nKey: 'TIME.IN_DAYS' },
    { ms: 60 * 60 * 1000, i18nKey: 'TIME.IN_HOURS' },
    { ms: 60 * 1000, i18nKey: 'TIME.IN_MINUTES' },
    { ms: 1000, i18nKey: 'TIME.IN_SECONDS' },
  ];

  for (const { ms, i18nKey } of futureUnits) {
    const value = Math.floor(diff / ms);
    if (value >= 1) {
      return t(i18nKey, { count: value });
    }
  }

  return t('TIME.JUST_NOW');
}

/**
 * Format a timestamp to relative time using browser's Intl.RelativeTimeFormat.
 * This is an alternative that uses native browser formatting instead of i18next.
 *
 * @param timestamp - Unix timestamp in milliseconds
 * @param locale - Optional locale override (defaults to i18next language)
 * @returns Localized relative time string
 */
export function formatRelativeTimeIntl(timestamp: number, locale?: string): string {
  const now = Date.now();
  const diff = now - timestamp;
  const resolvedLocale = locale || getCurrentLocale();

  try {
    const rtf = new Intl.RelativeTimeFormat(resolvedLocale, {
      numeric: 'auto',
    });

    // Find the appropriate unit
    for (const { unit, ms } of RELATIVE_TIME_UNITS) {
      if (Math.abs(diff) >= ms) {
        const value = Math.round(-diff / ms);
        return rtf.format(value, unit);
      }
    }

    return rtf.format(0, 'second');
  } catch {
    // Fallback to i18next if Intl.RelativeTimeFormat fails
    return formatRelativeTime(timestamp);
  }
}

/**
 * Format aspect ratio from width and height.
 *
 * @param width - Width in pixels
 * @param height - Height in pixels
 * @returns Aspect ratio string (e.g., "16:9", "4:3")
 */
export function formatAspectRatio(width: number, height: number): string {
  const gcd = (a: number, b: number): number => (b === 0 ? a : gcd(b, a % b));
  const divisor = gcd(width, height);
  return `${width / divisor}:${height / divisor}`;
}

/**
 * Format bitrate to human-readable string.
 *
 * @param bps - Bitrate in bits per second
 * @returns Formatted bitrate string (e.g., "5.2 Mbps", "320 kbps")
 */
export function formatBitrate(bps: number): string {
  return sharedFormatBitrate(bps);
}

/**
 * Format sample rate to human-readable string.
 *
 * @param hz - Sample rate in Hz
 * @returns Formatted sample rate string (e.g., "44.1 kHz", "48 kHz")
 */
export function formatSampleRate(hz: number): string {
  return sharedFormatSampleRate(hz);
}

/**
 * Format a number using the current locale.
 *
 * @param value - The number to format
 * @param options - Intl.NumberFormat options
 * @returns Formatted number string
 */
export function formatNumber(value: number, options?: Intl.NumberFormatOptions): string {
  return new Intl.NumberFormat(getCurrentLocale(), options).format(value);
}
