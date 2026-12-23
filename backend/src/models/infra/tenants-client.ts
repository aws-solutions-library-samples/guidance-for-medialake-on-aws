/**
 * Tenants Service gateway: the per-run generation limit.
 *
 * Signed `GET /tenants/{id}/settings` as the `models-api` principal (ceiling:
 * `tenants.settings:read`). `models-api` is a platform service, so the authorizer
 * takes the call's tenant from `X-Tenant-ID`; the route then requires the path
 * tenant to equal it. Both are the invoking request's own tenant. No
 * `X-On-Behalf-Of-User`: the limit is the tenant's, not a person's read.
 *
 * Fails closed: a counted call whose limit cannot be read is refused (503), never
 * run against a guessed limit. A tenant row with no value gets the documented
 * default, as the node layer's `read_pipeline_guards` does.
 */

import { HttpRequest } from '@smithy/protocol-http';
import { signPlatformRequest } from './platform-signing.js';
import { ServicePaths, serviceUrl } from './service-urls.js';

const TIMEOUT_MS = 5000;
const CACHE_TTL_MS = 60_000;

/** `pipelines.maxGenerationsPerRun` when the tenant row carries none. */
export const DEFAULT_MAX_GENERATIONS_PER_RUN = 5;

/** The limit could not be read or is malformed (503, retryable). */
export class TenantSettingsUnavailableError extends Error {
    readonly code = 'TENANT_SETTINGS_UNAVAILABLE';
    readonly statusCode = 503;

    constructor(reason: string) {
        super(`Could not read the tenant's generation limit: ${reason}`);
        this.name = 'TenantSettingsUnavailableError';
    }
}

const cache = new Map<string, { limit: number; expiresAt: number }>();

/** Test hook: forget every cached limit. */
export function clearTenantSettingsCache(): void {
    cache.clear();
}

async function fetchSettings(tenantId: string): Promise<unknown> {
    const region = process.env.AWS_REGION || 'us-east-1';
    const url = new URL(serviceUrl(ServicePaths.TENANTS, `${encodeURIComponent(tenantId)}/settings`));
    const request = new HttpRequest({
        method: 'GET',
        protocol: url.protocol,
        hostname: url.hostname,
        port: url.port ? Number(url.port) : undefined,
        path: url.pathname,
        headers: {
            host: url.hostname,
            'X-Source-Service': 'models-api',
            'X-Tenant-ID': tenantId,
        },
    });
    const signed = await signPlatformRequest(request, region);
    let response: Response;
    try {
        response = await fetch(url.toString(), {
            method: 'GET',
            headers: signed.headers as Record<string, string>,
            signal: AbortSignal.timeout(TIMEOUT_MS),
        });
    } catch (error) {
        throw new TenantSettingsUnavailableError(error instanceof Error ? error.message : String(error));
    }
    if (!response.ok) {
        throw new TenantSettingsUnavailableError(`Tenants Service answered HTTP ${response.status}`);
    }
    return response.json();
}

/**
 * The tenant's `pipelines.maxGenerationsPerRun`, cached 60 s per tenant. A lowered limit
 * takes up to 60 s to apply.
 *
 * @throws TenantSettingsUnavailableError on a failed read or a value that is not
 *   an integer of at least 1.
 */
export async function getMaxGenerationsPerRun(tenantId: string): Promise<number> {
    const hit = cache.get(tenantId);
    if (hit && hit.expiresAt > Date.now()) return hit.limit;

    const payload = (await fetchSettings(tenantId)) as { data?: unknown } | null;
    const data = (payload && typeof payload === 'object' && 'data' in payload ? payload.data : payload) as
        | { pipelines?: Record<string, unknown> }
        | null;
    const value = data?.pipelines?.maxGenerationsPerRun;
    let limit: number;
    if (value === undefined || value === null) {
        limit = DEFAULT_MAX_GENERATIONS_PER_RUN;
    } else if (typeof value === 'number' && Number.isInteger(value) && value >= 1) {
        limit = value;
    } else {
        throw new TenantSettingsUnavailableError(
            `pipelines.maxGenerationsPerRun must be an integer of at least 1; got ${JSON.stringify(value)}`,
        );
    }
    cache.set(tenantId, { limit, expiresAt: Date.now() + CACHE_TTL_MS });
    return limit;
}
