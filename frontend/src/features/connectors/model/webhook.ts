/**
 * Rules the store-webhook status surface applies to the connector read's `webhook` block.
 */

import type { ConnectorWebhook, ConnectorWebhookState } from '../types';

/** The safety-check interval the template defaults to (`reconcileIntervalMinutes`). */
export const DEFAULT_RECONCILE_INTERVAL_MINUTES = 5;

/** States in which the worker runs in webhook mode and the key can be rotated. */
const EFFECTIVE_STATES: ReadonlySet<ConnectorWebhookState> = new Set([
  'active',
  'repairing',
  'degraded',
]);

/** States the connectors service moves on its own; the read is worth repeating. */
const TRANSITION_STATES: ReadonlySet<ConnectorWebhookState> = new Set([
  'activating',
  'deactivating',
]);

export function isEffectiveWebhookState(state: ConnectorWebhookState | undefined): boolean {
  return state !== undefined && EFFECTIVE_STATES.has(state);
}

export function isWebhookTransition(state: ConnectorWebhookState | undefined): boolean {
  return state !== undefined && TRANSITION_STATES.has(state);
}

/** The connector's safety-check interval, or the template default when unset or invalid. */
export function reconcileIntervalMinutes(config: Record<string, unknown> | undefined): number {
  const value = config?.reconcileIntervalMinutes;
  return typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= 60
    ? value
    : DEFAULT_RECONCILE_INTERVAL_MINUTES;
}

/**
 * Minutes until the old key stops working after a rotation: `ceil(G / 60)` where
 * `G = 90 + 2 × reconcileIntervalMinutes × 60 + 1800` seconds.
 */
export function rotationGraceMinutes(intervalMinutes: number): number {
  return Math.ceil((90 + 2 * intervalMinutes * 60 + 1800) / 60);
}

/** The code that says why the webhook is not working: the activation's reason first. */
export function webhookProblemCode(webhook: ConnectorWebhook): string | undefined {
  return webhook.lastError?.reason || webhook.lastError?.code || undefined;
}

/** The reason codes with their own copy under `settings:CONNECTORS.WEBHOOK.REASON`. */
export const WEBHOOK_REASON_CODES: ReadonlySet<string> = new Set([
  'WEBHOOK_GATE_UNVERIFIED',
  'WEBHOOK_REGISTRATION_MISMATCH',
  'WORKER_UPDATE_TIMEOUT',
  'ACTIVATION_TIMED_OUT',
  'DISPATCH_FAILED',
  'QUEUE_RECENTLY_DELETED',
  'WEBHOOK_KEY_NAME_IN_USE',
  'WEBHOOK_KEY_UNAVAILABLE',
  'WEBHOOK_TRANSITION_IN_PROGRESS',
  'WEBHOOK_WORKER_UNCONFIGURED',
  // A Box webhook: why it could not be set up, or why one folder is without its webhook.
  'WEBHOOK_INTEGRATION_UNAVAILABLE',
  'WEBHOOK_REFUSED',
  'WEBHOOK_CONFLICT',
  'SOURCE_NOT_FOUND',
  'BOX_SIGN_IN_LOST',
  'BOX_RATE_LIMITED',
  'BOX_UNAVAILABLE',
]);

/**
 * A reason code in the user's language (`settings:CONNECTORS.WEBHOOK.REASON.<code>`), or
 * `undefined` when the code has no copy, so the caller can fall back to the server text.
 * Only the codes of {@link WEBHOOK_REASON_CODES} are looked up, so any other refusal code
 * never reads as a missing translation.
 */
export function webhookReasonText(
  code: string | undefined,
  t: (key: string, options?: Record<string, unknown>) => string
): string | undefined {
  if (!code || !WEBHOOK_REASON_CODES.has(code)) return undefined;
  const key = `CONNECTORS.WEBHOOK.REASON.${code}`;
  const text = t(`settings:${key}`, { defaultValue: '' });
  return text && text !== key && text !== `settings:${key}` ? text : undefined;
}

/** Seconds since an ISO instant (never negative), or `null` when it is absent or unreadable. */
export function secondsSince(iso: string | undefined, now: number = Date.now()): number | null {
  const at = iso ? Date.parse(iso) : Number.NaN;
  return Number.isNaN(at) ? null : Math.max(0, (now - at) / 1000);
}
