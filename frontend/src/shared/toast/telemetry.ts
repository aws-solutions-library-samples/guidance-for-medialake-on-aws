/**
 * Toast telemetry — emits operational/analytics events for the shared toast
 * system (shown, action-clicked, dismissed, timed-out, errored).
 *
 * Kept intentionally light: routes through the app logger so events land in the
 * standard log/telemetry pipeline without coupling the toast layer to a
 * specific analytics SDK. Swap the sink here if a dedicated analytics client is
 * adopted.
 */

import { logger } from '@/utils/logger';
import type { ToastSeverity } from './policy';

export type ToastEvent = 'shown' | 'action_clicked' | 'dismissed' | 'timed_out' | 'errored';

export interface ToastTelemetryPayload {
  severity: ToastSeverity;
  /** Stable id when present (dedupe/update flows). */
  id?: string | number;
  /** Whether the toast carried an action. */
  hasAction?: boolean;
}

/** Emit a toast lifecycle event. Never throws (telemetry must not break UX). */
export function emitToastEvent(event: ToastEvent, payload: ToastTelemetryPayload): void {
  try {
    logger.info('[toast]', { event, ...payload });
  } catch {
    // Telemetry is best-effort; swallow.
  }
}
