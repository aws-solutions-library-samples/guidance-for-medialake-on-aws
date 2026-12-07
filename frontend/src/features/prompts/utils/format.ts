/**
 * Prompt feature — small formatting helpers.
 *
 * Date/time formatting delegates to the canonical, locale-aware
 * `@/shared/utils/format` (single source of truth across the app); these
 * wrappers only add the prompts UI's em-dash placeholder for absent dates.
 */

import {
  formatDate as sharedFormatDate,
  formatDateTime as sharedFormatDateTime,
} from '@/shared/utils/format';

const EMPTY = '—';

/** Format an ISO timestamp as a localized date, or `—` when absent/invalid. */
export function formatDate(iso: string | undefined | null): string {
  return sharedFormatDate(iso) || EMPTY;
}

/** Format an ISO timestamp as localized date + short time, or `—` when absent. */
export function formatDateTime(iso: string | undefined | null): string {
  return sharedFormatDateTime(iso) || EMPTY;
}
