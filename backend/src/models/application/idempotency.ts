/**
 * De-duplicating job submissions.
 *
 * A queued invocation can hold a model for up to fifteen minutes and bill for
 * every second of it, so a duplicate submission is not a cosmetic problem: it is
 * a second charge and a second set of side effects. Pipelines retry — Step
 * Functions retries a node, and the node middleware's own HTTP client retries a
 * timed-out request — so duplicates are the normal case, not the exceptional one.
 *
 * Two levels, in order of trust:
 *
 * 1. An explicit `Idempotency-Key` header. The caller knows which of its retries
 *    are the same logical request; nothing here can know that better. The node
 *    middleware derives one from `executionId:nodeId:callIndex`, which is stable
 *    across both a Step Functions node retry and its own internal retry loop.
 * 2. A derived key, for callers that send none. Hashes the tenant, the invocation
 *    type and the request body inside a short time window.
 *
 * The derived key is a BACKSTOP and is deliberately imperfect in a documented
 * direction: two genuinely-independent identical requests inside the same window
 * collapse into one job. That trade is chosen knowingly — silently paying twice
 * for a duplicate is worse than making a caller that really wants two identical
 * invocations send distinct keys, and the failure mode of the alternative is
 * invisible on a bill until someone reconciles it.
 */

import { createHash } from 'node:crypto';

/** Width of the derived-key window. */
const DERIVED_WINDOW_MS = 5 * 60 * 1000;

/** Header a caller uses to name its own retries. */
export const IDEMPOTENCY_HEADER = 'idempotency-key';

/** Longest key accepted; anything longer is a caller defect, not a key. */
const MAX_KEY_LENGTH = 256;

/**
 * Read an explicit idempotency key off request headers.
 *
 * Case-insensitive: API Gateway does not guarantee header casing.
 */
export function readIdempotencyKey(
    headers: Record<string, string | undefined> | undefined,
): string | null {
    for (const [name, value] of Object.entries(headers ?? {})) {
        if (name.toLowerCase() === IDEMPOTENCY_HEADER && typeof value === 'string') {
            const trimmed = value.trim().slice(0, MAX_KEY_LENGTH);
            return trimmed.length > 0 ? trimmed : null;
        }
    }
    return null;
}

/**
 * Derive a key for a caller that supplied none.
 *
 * `now` is injectable so a test can pin the window rather than sleep through it.
 */
export function deriveIdempotencyKey(args: {
    tenantId: string;
    invocationType: string;
    body: unknown;
    now?: number;
}): string {
    const window = Math.floor((args.now ?? Date.now()) / DERIVED_WINDOW_MS);
    // Key ordering must not change the hash: `JSON.stringify` preserves insertion
    // order, so two structurally identical bodies built in a different order would
    // otherwise hash differently and defeat the whole mechanism.
    const canonical = canonicalize(args.body);
    return createHash('sha256')
        .update(`derived:${args.tenantId}:${args.invocationType}:${window}:${canonical}`)
        .digest('hex');
}

/**
 * Turn an idempotency key into the job id it always maps to.
 *
 * The id IS the de-duplication: `createJob` writes it with
 * `attribute_not_exists(PK)`, so the second submission loses the conditional
 * write instead of racing a read-then-check. Scoped by tenant so one tenant's key
 * can never collide with another's.
 */
export function jobIdForKey(tenantId: string, key: string): string {
    return createHash('sha256').update(`${tenantId}:${key}`).digest('hex').slice(0, 32);
}

/** Stable stringification: object keys sorted at every depth. */
function canonicalize(value: unknown): string {
    if (value === null || typeof value !== 'object') return JSON.stringify(value) ?? 'null';
    if (Array.isArray(value)) return `[${value.map(canonicalize).join(',')}]`;
    const entries = Object.entries(value as Record<string, unknown>)
        .filter(([, v]) => v !== undefined)
        .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
    return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${canonicalize(v)}`).join(',')}}`;
}
