/**
 * ElevenLabs error codes whose meaning the HTTP status does not carry.
 *
 * Kept in the domain, with no imports, because two layers read it: the adapter
 * (`infra/elevenlabs-adapter.ts`) decides from it whether to retry, and the error
 * classifier (`application/error-outcome.ts`) decides what to call the failure. The
 * classifier must not import the adapter (suites mock it; see that module's header),
 * so the set lives where both can reach it without that coupling.
 */

/**
 * Codes meaning the account's usage allowance is spent, whatever status they arrive
 * with: ElevenLabs answers an exhausted character quota with 401 `quota_exceeded`,
 * the same status as a revoked key. A quota does not refill within a retry window,
 * so these are never retried.
 */
export const ELEVENLABS_QUOTA_CODES: ReadonlySet<string> = new Set(['quota_exceeded']);
