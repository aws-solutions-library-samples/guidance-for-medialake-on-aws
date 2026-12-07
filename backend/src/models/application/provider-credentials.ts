/**
 * Resolve the stored credential for a key-authenticated provider.
 *
 * The same three steps `executeInvocation` performs inline (provider record →
 * `credentialRef` → Integration Service), extracted for the paths that do not
 * run through it: the embed route and the async embed processor. Kept as one
 * function so every path refuses a missing credential with the same typed
 * error, rather than one path answering 422 and another failing inside a fetch.
 */

import type { ProviderCredentials } from '../domain/models.js';
import { getProvider } from '../infra/catalog-repository.js';
import { getIntegration, resolveProviderCredentials } from '../infra/integration-client.js';
import { MissingCredentialsError } from './errors.js';

export async function resolveKeyedProviderCredentials(
    tenantId: string,
    providerId: string,
): Promise<ProviderCredentials> {
    const provider = await getProvider(tenantId, providerId);
    if (!provider?.credentialRef) {
        throw new MissingCredentialsError(providerId);
    }
    const resolved = await resolveProviderCredentials(provider.credentialRef, tenantId);
    return resolved.credentials;
}

/** Why a provider's `credentialRef` cannot be used; rendered by the route as a 422. */
export interface IntegrationRefusal {
    code:
        | 'INTEGRATION_NOT_ACTIVE'
        | 'INTEGRATION_TYPE_MISMATCH'
        | 'INTEGRATION_PROVIDER_MISMATCH'
        | 'INTEGRATION_VALIDATION_FAILED';
    message: string;
}

/**
 * Check that `credentialRef` names an integration a `providerType` provider can use:
 * active, an `inference_provider`, and (when it declares one) for that provider.
 *
 * The one check behind both create and update. Only create used to run it, so a
 * PATCH could repoint a working provider at a disabled integration or another
 * vendor's key, and the fault surfaced on the next invocation as a provider auth
 * failure instead of at the request that caused it.
 *
 * Returns null when the integration is usable. A lookup that fails is a refusal,
 * never a pass: an integration that cannot be read has not been shown to be valid.
 */
export async function validateProviderIntegration(
    credentialRef: string,
    providerType: string,
    tenantId: string,
): Promise<IntegrationRefusal | null> {
    let integration: Awaited<ReturnType<typeof getIntegration>>;
    try {
        integration = await getIntegration(credentialRef, tenantId);
    } catch (error) {
        const errMsg = error instanceof Error ? error.message : String(error);
        return {
            code: 'INTEGRATION_VALIDATION_FAILED',
            message: `Failed to validate integration '${credentialRef}': ${errMsg}`,
        };
    }

    if (integration.status !== 'active') {
        return {
            code: 'INTEGRATION_NOT_ACTIVE',
            message: `Integration '${credentialRef}' is not active (status: ${integration.status})`,
        };
    }
    if (integration.type !== 'inference_provider') {
        return {
            code: 'INTEGRATION_TYPE_MISMATCH',
            message: `Integration '${credentialRef}' is type '${integration.type}', expected 'inference_provider'`,
        };
    }
    if (integration.provider && integration.provider !== providerType) {
        return {
            code: 'INTEGRATION_PROVIDER_MISMATCH',
            message: `Integration '${credentialRef}' is for provider '${integration.provider}', expected '${providerType}'`,
        };
    }
    return null;
}
