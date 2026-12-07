/**
 * Integration Service client — resolves credentials for non-Bedrock providers.
 *
 * Calls GET /integrations/{integrationId} via API Gateway (SigV4-signed)
 * to fetch the integration record, then calls Secrets Manager directly
 * to retrieve the actual credential values (API keys, etc.).
 *
 * This follows the same access pattern as external users — the only
 * difference is IAM SigV4 auth instead of JWT.
 *
 * AWS SDK imports are allowed in infra/ layer.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import {
    SecretsManagerClient,
    GetSecretValueCommand,
} from '@aws-sdk/client-secrets-manager';
import { HttpRequest } from '@smithy/protocol-http';
import type { ProviderCredentials } from '../domain/models.js';
import { signPlatformRequest } from './platform-signing.js';
import { ServicePaths, serviceUrl } from './service-urls.js';

const logger = new Logger({ serviceName: 'models-integration-client' });

// ─── Configuration ────────────────────────────────────────────────────

// `||`, not `??`: CI exports AWS_REGION as an EMPTY STRING when no region
// variable is configured, and `??` only falls back on null/undefined — so the
// empty value reached the SDK and every import of this module died with
// "Region is missing" before a single test could run.
const AWS_REGION = process.env.AWS_REGION || 'us-east-1';

/**
 * The service id this caller acts as.
 *
 * The custom authorizer identifies the caller from the signed identity proof
 * (`signPlatformRequest`) and accepts this id only because the Lambda's role is
 * bound to it; without the proof the IAM strategy fails closed, which surfaces to
 * the caller as a bare 401. Same value the prompt resolver sends, so every
 * models→internal call resolves to one `SERVICE#models-api` identity.
 */
const SOURCE_SERVICE = 'models-api';

// ─── Singleton Clients ────────────────────────────────────────────────

const secretsClient = new SecretsManagerClient({ region: AWS_REGION });

// ─── Types ────────────────────────────────────────────────────────────

/** Subset of the Integration record returned by GET /integrations/{id} */
export interface IntegrationRecord {
    integrationId: string;
    name: string;
    type: string;
    provider: string | null;
    authMethod: string;
    secretArn: string;
    status: string;
}

/** Resolved credentials ready for provider adapter consumption */
export interface ResolvedIntegrationCredentials {
    integrationId: string;
    provider: string | null;
    credentials: ProviderCredentials;
}

// ─── Fetch function (injectable for testing) ──────────────────────────

let fetchFn: typeof globalThis.fetch = globalThis.fetch;

/** Visible for testing — inject a mock fetch. */
export function _setFetchFn(fn: typeof globalThis.fetch): void {
    fetchFn = fn;
}

/** Reset to real fetch. */
export function _resetFetchFn(): void {
    fetchFn = globalThis.fetch;
}

// ─── Core Functions ───────────────────────────────────────────────────

/**
 * Fetch an integration record from the Integration Service API.
 *
 * Calls GET /integrations/{integrationId} with SigV4 signing.
 * Returns the integration metadata (including secretArn) but NOT
 * the actual credential values — those come from Secrets Manager.
 *
 * @param integrationId - The integration ID (stored as credentialRef on Provider)
 * @param tenantId - Tenant ID for the X-Tenant-ID header
 * @returns The integration record
 * @throws Error if the integration is not found or not active
 */
export async function getIntegration(
    integrationId: string,
    tenantId: string,
): Promise<IntegrationRecord> {
    const url = new URL(
        serviceUrl(ServicePaths.INTEGRATIONS, encodeURIComponent(integrationId)),
    );

    const request = new HttpRequest({
        method: 'GET',
        protocol: url.protocol,
        hostname: url.hostname,
        port: url.port ? Number(url.port) : undefined,
        path: url.pathname,
        headers: {
            host: url.hostname,
            'X-Tenant-ID': tenantId,
            'Content-Type': 'application/json',
            // Set BEFORE signing so the SigV4 signature covers it.
            'X-Source-Service': SOURCE_SERVICE,
        },
    });

    const signed = await signPlatformRequest(request, AWS_REGION);

    const response = await fetchFn(url.toString(), {
        method: 'GET',
        headers: signed.headers as Record<string, string>,
    });

    if (!response.ok) {
        const body = await response.text().catch(() => '');
        throw new Error(
            `Integration Service returned ${response.status} for integration '${integrationId}': ${body}`,
        );
    }

    const json = (await response.json()) as { data: IntegrationRecord };
    return json.data;
}

/**
 * Retrieve the actual credential values from Secrets Manager.
 *
 * @param secretArn - The Secrets Manager ARN from the integration record
 * @returns Parsed credential key-value pairs
 */
export async function getSecretValue(
    secretArn: string,
): Promise<Record<string, string>> {
    const result = await secretsClient.send(
        new GetSecretValueCommand({ SecretId: secretArn }),
    );

    if (!result.SecretString) {
        throw new Error(`Secret ${secretArn} has no string value`);
    }

    return JSON.parse(result.SecretString) as Record<string, string>;
}

/**
 * Resolve provider credentials for a non-Bedrock provider.
 *
 * 1. Calls GET /integrations/{credentialRef} to get the integration record
 * 2. Calls Secrets Manager to get the actual API key
 * 3. Returns a ProviderCredentials object ready for the provider adapter
 *
 * @param credentialRef - The integration ID (from Provider.credentialRef)
 * @param tenantId - Tenant ID for authorization
 * @returns Resolved credentials with apiKey and optional endpoint
 */
export async function resolveProviderCredentials(
    credentialRef: string,
    tenantId: string,
): Promise<ResolvedIntegrationCredentials> {
    logger.info('Resolving provider credentials', {
        credentialRef,
        tenantId,
    });

    // Fetch integration record
    const integration = await getIntegration(credentialRef, tenantId);

    if (integration.status !== 'active') {
        throw new Error(
            `Integration '${credentialRef}' is not active (status: ${integration.status})`,
        );
    }

    // Fetch actual credentials from Secrets Manager
    const secretValues = await getSecretValue(integration.secretArn);

    // Map to ProviderCredentials
    const credentials: ProviderCredentials = {
        apiKey: secretValues.apiKey ?? secretValues.api_key,
        endpoint: secretValues.endpoint ?? secretValues.baseUrl,
    };

    if (!credentials.apiKey) {
        throw new Error(
            `Integration '${credentialRef}' does not contain an apiKey in its credentials`,
        );
    }

    logger.info('Provider credentials resolved', {
        credentialRef,
        integrationId: integration.integrationId,
        provider: integration.provider,
    });

    return {
        integrationId: integration.integrationId,
        provider: integration.provider,
        credentials,
    };
}
