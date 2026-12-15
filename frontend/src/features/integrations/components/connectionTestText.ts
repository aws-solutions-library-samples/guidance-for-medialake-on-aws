/**
 * Words for a connection test result: the probe, check and reason codes the
 * integrations service reports, translated when known.
 */

import type { ConnectionTestResult } from '../types';

// The closed sets the integrations service reports (domain/probes.py). A value outside
// them (a newer server) is shown as the server sent it rather than as a raw key.
export const KNOWN_PROBES = new Set(['default', 'tams', 'box']);
export const KNOWN_CHECKS = new Set([
  'credential_readable',
  'credential_complete',
  'urls_allowed',
  'same_endpoint',
  'configured_scopes',
  'token_granted',
  'granted_scopes',
  'service_reachable',
]);
export const KNOWN_REASONS = new Set([
  'OK',
  'CREDENTIAL_UNREADABLE',
  'CREDENTIAL_INCOMPLETE',
  'NOT_SIGNED_IN',
  'URL_NOT_ALLOWED',
  'EXPECTATION_UNSUPPORTED',
  'ENDPOINT_MISMATCH',
  'SAME_ENDPOINT_UNRESOLVED',
  'SCOPE_MISSING',
  'WEBHOOK_KEY_MISSING',
  'ADMIN_GRANTED',
  'AUTH_REFUSED',
  'UNREACHABLE',
  'NOT_A_TAMS_STORE',
  'UPSTREAM_ERROR',
  'PROBE_ERROR',
]);

type Translate = (key: string, options?: Record<string, unknown>) => string;

/** The translated reason for a probe result, or the server's own message. */
export function connectionReasonText(
  t: Translate,
  result: Pick<ConnectionTestResult, 'reason' | 'message'>
): string {
  return result.reason && KNOWN_REASONS.has(result.reason)
    ? t(`CONNECTION_TEST.REASONS.${result.reason}`)
    : result.message;
}
