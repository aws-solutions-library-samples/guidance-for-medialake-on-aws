/**
 * Display helpers for review fields. Keeps semantic-token variant mapping and
 * i18n key resolution in one place so components stay lean. Mapping tracks the
 * canonical review enums.
 */

import type { BadgeVariant } from '@/shared/components/ui/primitives';
import type {
  ReviewDecision,
  ReviewPriority,
  ReviewStatus,
  SubjectDecision,
} from '../types/review';

/**
 * Map review status to a Badge variant backed by semantic status tokens.
 */
export function statusBadgeVariant(status: ReviewStatus): BadgeVariant {
  switch (status) {
    case 'pending':
      return 'warning';
    case 'in_progress':
      return 'primary';
    case 'approved':
      return 'success';
    case 'partially_approved':
      return 'primary';
    case 'changes_requested':
      return 'warning';
    case 'rejected':
      return 'danger';
    case 'timed_out':
      return 'danger';
    case 'cancelled':
      return 'default';
    default:
      return 'default';
  }
}

/**
 * Map priority to a Badge variant. Urgent/high carry semantic danger/warning;
 * normal is primary, low is neutral.
 */
export function priorityBadgeVariant(priority: ReviewPriority): BadgeVariant {
  switch (priority) {
    case 'urgent':
      return 'danger';
    case 'high':
      return 'warning';
    case 'normal':
      return 'primary';
    case 'low':
      return 'default';
    default:
      return 'default';
  }
}

/** i18n key for a status label under `review:STATUS.*`. */
export function statusKey(status: ReviewStatus): string {
  return `STATUS.${status.toUpperCase()}`;
}

/** i18n key for a priority label under `review:PRIORITY.*`. */
export function priorityKey(priority: ReviewPriority): string {
  return `PRIORITY.${priority.toUpperCase()}`;
}

/** i18n key for a creator-type label under `review:CREATOR_TYPE.*`.
 *
 * Tolerates a missing type (older projection documents may not carry
 * `createdByType`) by defaulting to `user` — a data gap must never crash
 * the whole review list (it did: `undefined.toUpperCase()`).
 */
export function creatorTypeKey(createdByType: string | undefined | null): string {
  return `CREATOR_TYPE.${(createdByType ?? 'user').toUpperCase()}`;
}

/** Short creator-type key (used in table tooltips). Missing type → `user`. */
export function creatorTypeShortKey(createdByType: string | undefined | null): string {
  return `CREATOR_TYPE.${(createdByType ?? 'user').toUpperCase()}_SHORT`;
}

/** Badge variant for a per-segment decision chip. */
export function segmentDecisionBadgeVariant(decision: SubjectDecision): BadgeVariant {
  switch (decision) {
    case 'approved':
      return 'success';
    case 'rejected':
      return 'danger';
    case 'undecided':
      return 'default';
    default:
      return 'default';
  }
}

/** i18n key for a per-segment decision label under `review:SEGMENT_DECISION.*`. */
export function segmentDecisionKey(decision: SubjectDecision): string {
  return `SEGMENT_DECISION.${decision.toUpperCase()}`;
}

/** i18n key for a decision-verb label under `review:DECISION.*`. */
export function decisionKey(decision: ReviewDecision): string {
  return `DECISION.${decision.toUpperCase()}`;
}

// Date / time / timecode formatting — localized to the user's locale + TZ

/** Localized date + time (e.g. "Jul 22, 2026, 3:45 PM"). Falls back to `—`. */
export function formatDateTime(iso: string | null | undefined, locale = 'en'): string {
  if (!iso) return '—';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short' }).format(date);
}

/** Localized date only (e.g. "Jul 22, 2026"). Falls back to `—`. */
export function formatDate(iso: string | null | undefined, locale = 'en'): string {
  if (!iso) return '—';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat(locale, { dateStyle: 'medium' }).format(date);
}

/**
 * Localized relative time (e.g. "in 2 days" / "3 hours ago") via
 * `Intl.RelativeTimeFormat`. Empty string for invalid input.
 */
export function formatRelativeTime(iso: string | null | undefined, locale = 'en'): string {
  if (!iso) return '';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  const diffMs = date.getTime() - Date.now();
  const rtf = new Intl.RelativeTimeFormat(locale, { numeric: 'auto' });
  const minutes = Math.round(diffMs / 60_000);
  if (Math.abs(minutes) < 60) return rtf.format(minutes, 'minute');
  const hours = Math.round(diffMs / 3_600_000);
  if (Math.abs(hours) < 24) return rtf.format(hours, 'hour');
  const days = Math.round(diffMs / 86_400_000);
  if (Math.abs(days) < 30) return rtf.format(days, 'day');
  const months = Math.round(days / 30);
  return rtf.format(months, 'month');
}

/**
 * Milliseconds → `HH:MM:SS` (or `MM:SS` under an hour) timecode.
 *
 * Re-exported from `shared/utils/format` so review's in/out points and search's moment
 * rows cannot drift apart: the two label the same kind of thing (a position in an
 * asset's timeline) and a reviewer comparing them needs the same digits.
 */
export { formatTimecode } from '@/shared/utils/format';
