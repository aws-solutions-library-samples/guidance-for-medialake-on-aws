/**
 * The status an endpoint should be shown with — lifecycle status, or `expired`.
 */

import type { WebhookEndpoint, WebhookEndpointStatus } from '../types';

type Variant = 'default' | 'primary' | 'success' | 'warning' | 'danger';

/** What the badge shows: the lifecycle status, or `expired` when the clock has won. */
export type WebhookDisplayStatus = WebhookEndpointStatus | 'expired';

export const STATUS_VARIANT: Record<WebhookDisplayStatus, Variant> = {
  active: 'success',
  inactive: 'default',
  paused: 'warning',
  disabled: 'warning',
  revoked: 'danger',
  expired: 'default',
};

/**
 * The status a user should see. An expired endpoint is refused by the hooks API
 * (404) whatever its stored status says, so showing "Active — accepting requests"
 * for it was a lie; the server flags it, and the client clock is the fallback for
 * a response that predates the flag.
 */
export function displayStatus(endpoint: WebhookEndpoint, nowSeconds = Date.now() / 1000) {
  const expired =
    endpoint.expired ?? (endpoint.expiresAt !== null && endpoint.expiresAt <= nowSeconds);
  return expired && endpoint.status !== 'revoked' ? 'expired' : endpoint.status;
}
