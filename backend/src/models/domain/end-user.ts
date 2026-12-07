/**
 * Pseudonymous end-user identifiers for providers that do per-user abuse enforcement.
 *
 * Some providers accept a stable identifier for the person behind a request so that
 * their safety enforcement targets that person rather than the whole account:
 * Meta's `user` (images) / `safety_identifier` (Responses, Chat Completions), and the
 * OpenAI-compatible `user` field. Without it, one tenant's abusive prompts are
 * attributed to the platform's provider account — shared by every tenant — and a
 * provider-side block lands on everyone.
 *
 * What is sent is never a raw id. It is `mlu_` + the first 32 hex characters of
 * SHA-256 over a domain-separated `tenant:user` string, keyed by a per-deployment
 * salt. The salt is a Secrets Manager secret generated at deploy time and loaded by
 * the Lambda entry points (infra/end-user-salt.ts) into {@link configureEndUserSalt};
 * the domain never reads it itself. Properties:
 *
 * - **Stable** for a (tenant, user) pair, so the provider can count repeat behaviour.
 * - **Tenant-scoped**: the same user id in two tenants hashes differently.
 * - **Not reversible by the provider** without the ids (and, with a salt, the salt).
 *   It is pseudonymous, not anonymous: Media Lake can recompute it to answer a
 *   provider's abuse report.
 *
 * Which field each provider takes, and on which surface, is declared here once, so
 * adding a provider is a table entry rather than a new hashing call at a call site.
 */

import { createHash } from 'node:crypto';

export type EndUserSurface = 'chat' | 'images' | 'responses';

/** Field name a provider accepts per surface. Absent = do not send anything. */
export const END_USER_FIELD: Readonly<Record<string, Partial<Record<EndUserSurface, string>>>> = {
    // dev.meta.ai: `user` on /v1/images/*; `safety_identifier` on /v1/responses and
    // /v1/chat/completions (`user` is deprecated there).
    meta: { images: 'user', responses: 'safety_identifier', chat: 'safety_identifier' },
    // OpenAI-compatible chat: the standard `user` field.
    fireworks: { chat: 'user' },
};

const DOMAIN = 'medialake:end-user:v1';

/**
 * The deployment's salt.
 *
 * `''` (the default) hashes unsalted — what a local run or a test gets. `null` means a
 * salt is configured for this deployment but could not be loaded: no id is sent at
 * all, rather than an unsalted one the provider would then see change once the salt
 * loads (splitting one person's history in two).
 */
let configuredSalt: string | null = '';

/** Set the salt (from the entry point), or `null` when it is configured but unavailable. */
export function configureEndUserSalt(salt: string | null): void {
    configuredSalt = salt;
}

/** The pseudonymous identifier for (tenant, user), or `null` without a user or salt. */
export function endUserId(
    tenantId: string,
    userId: string | null | undefined,
    salt: string | null = configuredSalt,
): string | null {
    const user = (userId ?? '').trim();
    if (!user || !tenantId || salt === null) return null;
    const digest = createHash('sha256')
        .update(`${DOMAIN}\u0000${salt}\u0000${tenantId}\u0000${user}`)
        .digest('hex');
    return `mlu_${digest.slice(0, 32)}`;
}

/**
 * `{ <field>: <id> }` for a provider surface that supports it, else `{}` —
 * spread straight into a request body.
 */
export function endUserFields(
    providerId: string,
    surface: EndUserSurface,
    tenantId: string,
    userId: string | null | undefined,
): Record<string, string> {
    const field = END_USER_FIELD[providerId]?.[surface];
    const id = field ? endUserId(tenantId, userId) : null;
    return field && id ? { [field]: id } : {};
}
