/**
 * The help line under Retries: when the fallback retrier will try again.
 *
 * Mirrors the compiled fallback retrier (`backend/src/pipelines/infra/sfn_generator.py`,
 * `_build_retry_block`): Step Functions waits `IntervalSeconds × BackoffRate^(n−1)`
 * before retry n, with the builder's clamps applied first (attempts 0–5, a rate of
 * at least 1, an interval of at least 1 s). It describes that fallback only: failures
 * a node classifies (throttled, timeout, transient) retry on their own schedule, which
 * the Retries control's own help says.
 *
 * The full form lists every wait ("Retries 3 times, after 30 s, 1 min, 2 min."). When
 * that would pass the 90-character help cap, the short form names the first and last
 * waits only.
 */

import type { TranslateFn } from '@/i18n';
import { HELP_CAP } from './firstSentence';

/** Today's builder defaults (`sfn_generator.py:136-138`). */
export const DEFAULT_RETRY_INTERVAL_SECONDS = 30;
export const DEFAULT_RETRY_BACKOFF_RATE = 2;
export const MAX_RETRY_ATTEMPTS = 5;

export interface RetrySchedule {
  attempts: number;
  intervalSeconds?: number;
  backoffRate?: number;
}

const KEY = 'NODE_PANEL.SETTINGS.SCHEDULE';

/** The wait before each retry, in whole seconds, after the builder's clamps. */
export function retryWaits({
  attempts,
  intervalSeconds = DEFAULT_RETRY_INTERVAL_SECONDS,
  backoffRate = DEFAULT_RETRY_BACKOFF_RATE,
}: RetrySchedule): number[] {
  const n = Math.min(Math.max(Math.trunc(attempts), 0), MAX_RETRY_ATTEMPTS);
  const interval = Math.max(intervalSeconds, 1);
  const rate = Math.max(backoffRate, 1);
  return Array.from({ length: n }, (_, i) => Math.round(interval * rate ** i));
}

/** A wait in the largest units that keep it exact to the minute: "45 s", "2 min 30 s", "1 h 30 min". */
export function formatWait(seconds: number, t: TranslateFn): string {
  const s = Math.max(Math.round(seconds), 0);
  if (s < 60) return t(`${KEY}.SECONDS`, { seconds: s });
  if (s < 3600) {
    const minutes = Math.floor(s / 60);
    const rest = s % 60;
    return rest === 0
      ? t(`${KEY}.MINUTES`, { minutes })
      : t(`${KEY}.MINUTES_SECONDS`, { minutes, seconds: rest });
  }
  // Hours are shown to the minute: a retry hours away is not timed to the second.
  const totalMinutes = Math.round(s / 60);
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  return minutes === 0
    ? t(`${KEY}.HOURS`, { hours })
    : t(`${KEY}.HOURS_MINUTES`, { hours, minutes });
}

/** The help line for a retry schedule, in the caller's language, at most `cap` characters. */
export function retryScheduleHelp(schedule: RetrySchedule, t: TranslateFn, cap = HELP_CAP): string {
  const waits = retryWaits(schedule);
  if (waits.length === 0) return t(`${KEY}.NONE`);

  const formatted = waits.map((w) => formatWait(w, t));
  const full = t(`${KEY}.FULL`, {
    count: waits.length,
    waits: formatted.join(t(`${KEY}.LIST_SEPARATOR`)),
  });
  if (full.length <= cap) return full;

  return t(`${KEY}.SHORT`, {
    count: waits.length,
    first: formatted[0],
    last: formatted[formatted.length - 1],
  });
}
