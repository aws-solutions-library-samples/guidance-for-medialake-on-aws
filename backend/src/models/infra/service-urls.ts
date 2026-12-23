/**
 * The ONE place the Models service turns a service + path into a URL.
 *
 * Every internal call targets the same shared API Gateway on the same stage;
 * only the path differs. `PLATFORM_API_BASE_URL` carries the full invoke URL
 * including the `/v1` stage, so callers append a bare resource path.
 *
 * This replaces two separate normalizers (`integrationsBaseUrl` and
 * `getPromptServiceEndpoint`) that each read a different variable
 * (`API_GATEWAY_ENDPOINT`, `PROMPT_SERVICE_ENDPOINT`) holding the identical
 * value, and each stripped a trailing `/v1` only to re-append `/v1/...`. That
 * strip-then-re-append round trip is what produced `/v1//integrations/...` — a
 * doubled slash that changes both the request path and the SigV4 canonical
 * path, so the request fails signature verification rather than 404ing
 * obviously. Building from a base that already includes the stage removes the
 * round trip entirely.
 */

/** Single deployment variable carrying the shared API Gateway origin. */
export const BASE_URL_ENV = 'PLATFORM_API_BASE_URL';

/** Route prefixes this service calls behind the shared gateway. */
export const ServicePaths = {
    ASSETS: '/assets',
    INTEGRATIONS: '/integrations',
    PROMPTS: '/prompts',
    TENANTS: '/tenants',
    WEBHOOKS: '/webhooks',
} as const;

export type ServicePath = (typeof ServicePaths)[keyof typeof ServicePaths];

/**
 * Validated shared API base URL, with any trailing slash removed.
 *
 * Read on each call rather than cached at module scope: the tests set
 * `process.env` after import, and a module-scope constant would freeze an
 * unset value.
 *
 * @throws If the variable is unset.
 */
export function getBaseUrl(): string {
    const raw = process.env[BASE_URL_ENV] ?? '';
    if (!raw) {
        throw new Error(`${BASE_URL_ENV} environment variable is not set`);
    }
    return raw.trim().replace(/\/+$/, '');
}

/**
 * Build an absolute URL for a service route.
 *
 * @param servicePath A `ServicePaths` constant.
 * @param subPath Optional trailing path, with or without a leading `/`.
 */
export function serviceUrl(servicePath: string, subPath = ''): string {
    const base = getBaseUrl();
    let path = servicePath.startsWith('/') ? servicePath : `/${servicePath}`;
    if (subPath) {
        path = `${path.replace(/\/+$/, '')}/${subPath.replace(/^\/+/, '')}`;
    }
    return `${base}${path}`;
}
