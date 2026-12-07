/**
 * Service URL resolution for pipeline node Lambdas (TypeScript runtime).
 *
 * A node reaches other Media Lake services through the **same** shared API
 * Gateway that everything else uses; only the path differs. This is the
 * TypeScript twin of `medialake_node_core/service_urls.py`, kept in step with it.
 *
 * A node should never read `ASSET_SERVICE_URL` / `MODELS_SERVICE_URL` out of
 * `process.env` itself. Those names all carried the identical value, and each
 * node inventing its own fallback chain is how a node ends up reaching the right
 * gateway for the wrong reason.
 *
 * Usage inside a node handler:
 *
 * ```ts
 * import { ServicePaths, serviceUrl } from "./service_urls.ts";
 *
 * const url = serviceUrl(ServicePaths.ASSETS, `/${assetId}/metadata`);
 * ```
 */

/**
 * Single deployment variable carrying the shared API Gateway origin. Injected
 * into every node Lambda by the pipelines deploy worker.
 */
export const BASE_URL_ENV = "PLATFORM_API_BASE_URL";

/**
 * Legacy per-service variables, still injected by the deploy worker so that
 * already-published node versions under `extensions/**` keep working. Consulted
 * only as an ordered fallback. New node versions must not depend on these.
 */
const LEGACY_BASE_URL_ENVS = [
    "ASSET_SERVICE_URL",
    "MODELS_SERVICE_URL",
    "INDEXES_SERVICE_URL",
    "INTEGRATIONS_SERVICE_URL",
    "NODES_SERVICE_URL",
] as const;

/** Route prefixes a node may target behind the shared gateway. */
export const ServicePaths = {
    AGENTS: "/agents",
    ASSETS: "/assets",
    CONNECTORS: "/connectors",
    ENTITIES: "/entities",
    INDEXES: "/indexes",
    INTEGRATIONS: "/integrations",
    MODELS: "/models",
    NODES: "/nodes",
    NOTIFICATIONS: "/notifications",
    PIPELINES: "/pipelines",
    PROMPTS: "/prompts",
    REVIEWS: "/reviews",
    SCHEMAS: "/schemas",
    SEARCH: "/search",
} as const;

export type ServicePath = (typeof ServicePaths)[keyof typeof ServicePaths];

let resolvedBaseUrl = "";

/**
 * Normalise and validate a base URL.
 *
 * The deployment wires the endpoint SSM parameter, whose value carries a
 * trailing slash — joining a path onto that directly yields a doubled slash,
 * which changes both the request path and the SigV4 canonical path. Stripping it
 * here is why callers cannot get that wrong.
 */
function validate(url: string): string {
    const trimmed = (url ?? "").trim().replace(/\/+$/, "");
    if (!trimmed) {
        throw new Error(
            `${BASE_URL_ENV} is not configured; this node cannot reach other Media Lake services.`,
        );
    }
    let parsed: URL;
    try {
        parsed = new URL(trimmed);
    } catch {
        throw new Error(`${BASE_URL_ENV} is not a valid URL: ${trimmed}`);
    }
    if (parsed.protocol !== "https:") {
        throw new Error(`${BASE_URL_ENV} must be an https:// URL, got: ${trimmed}`);
    }
    if (!parsed.hostname) {
        throw new Error(`${BASE_URL_ENV} has no host: ${trimmed}`);
    }
    return trimmed;
}

/**
 * Return the validated shared API base URL for this node.
 *
 * Prefers `PLATFORM_API_BASE_URL`; falls back to the legacy per-service
 * variables so a node running under an older provisioned environment still
 * resolves. Cached after the first successful resolution.
 *
 * @throws If no usable base URL is present in the environment.
 */
export function getBaseUrl(): string {
    if (resolvedBaseUrl) {
        return resolvedBaseUrl;
    }

    let candidate = process.env[BASE_URL_ENV] ?? "";
    if (!candidate) {
        for (const legacy of LEGACY_BASE_URL_ENVS) {
            candidate = process.env[legacy] ?? "";
            if (candidate) {
                break;
            }
        }
    }

    resolvedBaseUrl = validate(candidate);
    return resolvedBaseUrl;
}

/** Whether a usable base URL is present, without throwing. */
export function baseUrlConfigured(): boolean {
    try {
        getBaseUrl();
        return true;
    } catch {
        return false;
    }
}

/**
 * Build an absolute URL for a service route.
 *
 * @param servicePath A `ServicePaths` constant.
 * @param subPath Optional trailing path, with or without a leading `/`.
 * @returns Absolute https URL with no duplicated or trailing slashes.
 */
export function serviceUrl(servicePath: string, subPath = ""): string {
    const base = getBaseUrl();
    let path = servicePath.startsWith("/") ? servicePath : `/${servicePath}`;
    if (subPath) {
        path = `${path.replace(/\/+$/, "")}/${subPath.replace(/^\/+/, "")}`;
    }
    return `${base}${path}`;
}

/** Clear the cached base URL. For tests that patch `process.env`. */
export function resetCache(): void {
    resolvedBaseUrl = "";
}
