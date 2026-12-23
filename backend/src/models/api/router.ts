/**
 * HTTP method/path dispatcher for the Models API Lambda.
 *
 * Strips the `/v1/models` prefix from the incoming API Gateway path
 * and dispatches to the appropriate route handler based on method + path pattern.
 *
 * Every Models Service endpoint is registered here and implemented; the route
 * table below is the authoritative list. Order matters: literal paths are
 * registered before parameterised ones so nothing is shadowed.
 */

import type { APIGatewayProxyEvent, APIGatewayProxyResult } from 'aws-lambda';
import type { RequestContext } from '@medialake/utilities';
import { errorResponse } from '@medialake/utilities';
import { renderError } from './http/render-error.js';

// ── Route handler imports ─────────────────────────────────────────────
import { invoke } from './routes/invoke.js';
import { fit } from './routes/fit.js';
import { estimate } from './routes/estimate.js';
import { attachLibrary, getLibrary, prepareLibrary } from './routes/libraries.js';
import { embed } from './routes/embed.js';
import { rerank } from './routes/rerank.js';
import { decide } from './routes/decide.js';
import { vision } from './routes/vision.js';
import { searchModelsRoute as searchModels } from './routes/search.js';
import { createAlias } from './routes/create-alias.js';
import { getAliasRoute } from './routes/get-alias.js';
import { listAliasesRoute } from './routes/list-aliases.js';
import { updateAliasRoute } from './routes/update-alias.js';
import { deleteAliasRoute } from './routes/delete-alias.js';
import { selectable } from './routes/selectable.js';
import { listProviders } from './routes/list-providers.js';
import { getHuggingFaceSettings } from './routes/get-huggingface-settings.js';
import { createProvider } from './routes/create-provider.js';
import { getProvider } from './routes/get-provider.js';
import { updateProvider } from './routes/update-provider.js';
import { deleteProvider } from './routes/delete-provider.js';
import { syncProvider } from './routes/sync-provider.js';
import { listProviderModels } from './routes/list-provider-models.js';
import { listAllProviderModels } from './routes/list-all-provider-models.js';
import { providerModelFacets } from './routes/provider-model-facets.js';
import { testModel } from './routes/test-model.js';
import { listPolicies } from './routes/list-policies.js';
import { createPolicy } from './routes/create-policy.js';
import { getPolicy } from './routes/get-policy.js';
import { updatePolicy } from './routes/update-policy.js';
import { generateImage } from './routes/generate-image.js';
import { segment } from './routes/segment.js';
import { upscale } from './routes/upscale.js';
import { generateAudio } from './routes/generate-audio.js';
import { generateVideo } from './routes/generate-video.js';
import { batch } from './routes/batch.js';
import { listJobs } from './routes/list-jobs.js';
import { getJob } from './routes/get-job.js';
import { saveGeneratedMedia } from './routes/save-generated-media.js';
import { getUsage } from './routes/get-usage.js';
import { getModelUsage } from './routes/get-model-usage.js';
import { listInvocationHistory } from './routes/list-invocation-history.js';
import { getCost } from './routes/get-cost.js';
import { getRates } from './routes/get-rates.js';
import { health } from './routes/health.js';

// ── Types ─────────────────────────────────────────────────────────────

export type RouteHandler = (
    event: APIGatewayProxyEvent,
    ctx: RequestContext,
    params: Record<string, string>,
) => Promise<APIGatewayProxyResult>;

interface Route {
    method: string;
    pattern: RegExp;
    paramNames: string[];
    handler: RouteHandler;
}

// ── Route table ───────────────────────────────────────────────────────

/**
 * Build a Route entry from a method, path pattern, and handler.
 *
 * Path parameters like `{modelId}` are converted to named capture groups.
 * Static segments are matched literally.
 */
function route(method: string, path: string, handler: RouteHandler): Route {
    const paramNames: string[] = [];
    const regexParts = path.split('/').map((segment) => {
        const match = segment.match(/^\{(\w+)\}$/);
        if (match) {
            paramNames.push(match[1]);
            return '([^/]+)';
        }
        return escapeRegex(segment);
    });
    const pattern = new RegExp(`^${regexParts.join('/')}$`);
    return { method, pattern, paramNames, handler };
}

/** Escape special regex characters in a string literal. */
function escapeRegex(str: string): string {
    return str.replace(/[.*+?^${}()|[\]\\]/g, String.raw`\$&`);
}

/**
 * Route table — order matters for ambiguous paths.
 * More specific routes (e.g., /invoke, /aliases) are listed before
 * parameterized routes (e.g., /{modelId}).
 */
const routes: Route[] = [
    // ── Health ────────────────────────────────────────────────────
    // Registered FIRST and matched literally so no parameterised route can
    // shadow it. The platform console probes this per domain; before it existed,
    // this domain could not be scored at all and its queues — including the
    // async-jobs DLQ — were absent from the health page.
    route('GET', '/health', health),

    // ── Invocation & embedding ────────────────────────────────────
    route('POST', '/invoke', invoke),
    route('POST', '/fit', fit),
    route('POST', '/estimate', estimate),
    // Reference libraries: prepared provider resources per collection.
    route('GET', '/libraries/{collectionId}', getLibrary),
    route('POST', '/libraries/{collectionId}/prepare', prepareLibrary),
    route('POST', '/libraries/{collectionId}/attach', attachLibrary),
    route('POST', '/embed', embed),
    route('POST', '/rerank', rerank),
    route('POST', '/decide', decide),
    route('POST', '/vision', vision),

    // ── Search ────────────────────────────────────────────────────
    route('GET', '/search', searchModels),

    // ── Provider-model catalog (all providers) + model testing ───
    // Literal path registered BEFORE the plain list so it cannot be shadowed.
    route('GET', '/provider-models/facets', providerModelFacets),
    route('GET', '/provider-models', listAllProviderModels),
    route('POST', '/test', testModel),

    // ── Async jobs ────────────────────────────────────────────────
    route('POST', '/generate/image', generateImage),
    route('POST', '/segment', segment),
    route('POST', '/upscale', upscale),
    route('POST', '/generate/audio', generateAudio),
    route('POST', '/generate/video', generateVideo),
    route('POST', '/batch', batch),
    route('GET', '/jobs', listJobs),
    route('GET', '/jobs/{jobId}', getJob),
    route('POST', '/jobs/{jobId}/save', saveGeneratedMedia),

    // ── Usage ─────────────────────────────────────────────────────
    route('GET', '/usage', getUsage),
    route('GET', '/usage/cost', getCost),
    // The raw rows behind the aggregates above.
    // The tiered read facade. Distinct from the route above, which reads the hot
    // DynamoDB rows and is bounded by their TTL; this one reads the observability
    // tiers and reports which one answered.
    route('GET', '/invocations', listInvocationHistory),
    // Versioned rates, so any domain prices its own cost facts from one source.
    route('GET', '/pricing/rates', getRates),
    route('GET', '/usage/models/{modelId}', getModelUsage),

    // ── Aliases (unified router/alias) ────────────────────────────
    route('GET', '/aliases', listAliasesRoute),
    route('POST', '/aliases', createAlias),
    route('GET', '/aliases/{aliasId}', getAliasRoute),
    route('PATCH', '/aliases/{aliasId}', updateAliasRoute),
    route('DELETE', '/aliases/{aliasId}', deleteAliasRoute),

    // ── Selectable invoke targets (aliases ∪ provider models) ─────
    route('GET', '/selectable', selectable),

    // ── Providers ─────────────────────────────────────────────────
    route('GET', '/providers', listProviders),
    route('POST', '/providers', createProvider),
    route('GET', '/providers/{providerId}', getProvider),
    route('PATCH', '/providers/{providerId}', updateProvider),
    route('DELETE', '/providers/{providerId}', deleteProvider),
    route('POST', '/providers/{providerId}/sync', syncProvider),
    route('GET', '/providers/{providerId}/models', listProviderModels),
    route('GET', '/providers/{providerId}/huggingface', getHuggingFaceSettings),

    // ── Policies ──────────────────────────────────────────────────
    route('GET', '/policies', listPolicies),
    route('POST', '/policies', createPolicy),
    route('GET', '/policies/{policyId}', getPolicy),
    route('PATCH', '/policies/{policyId}', updatePolicy),

    // ── Root: list aliases (the unified catalog entity) ───────────
    route('GET', '/', listAliasesRoute),
];

// ── Path prefix stripping ─────────────────────────────────────────────

/** Regex to strip the API Gateway resource root prefix (with or without stage). */
const PATH_PREFIX = /^\/(v1\/)?models/;

/**
 * Extract the relative path from the full API Gateway event path.
 *
 * `/v1/models`              → `/`
 * `/v1/models/invoke`       → `/invoke`
 * `/v1/models/aliases/a-1`  → `/aliases/a-1`
 */
function relativePath(fullPath: string): string {
    const stripped = fullPath.replace(PATH_PREFIX, '');
    return stripped || '/';
}

// ── Dispatcher ────────────────────────────────────────────────────────

/**
 * Dispatch an API Gateway event to the matching route handler.
 *
 * Returns 404 if no route matches the method + path combination.
 */
export async function routeRequest(
    event: APIGatewayProxyEvent,
    ctx: RequestContext,
): Promise<APIGatewayProxyResult> {
    const method = event.httpMethod.toUpperCase();
    const path = relativePath(event.path);

    for (const r of routes) {
        if (r.method !== method) continue;

        const match = path.match(r.pattern);
        if (!match) continue;

        // Build params map from named capture groups
        const params: Record<string, string> = {};
        for (let i = 0; i < r.paramNames.length; i++) {
            params[r.paramNames[i]] = decodeURIComponent(match[i + 1]);
        }

        // Every route is wrapped, so a handler can simply THROW a domain error
        // and get the same classification as every other route — including errors
        // raised deep in the shared application layer, which both this router and
        // the async job worker call. Previously each route repeated its own
        // `instanceof` chain and several had none at all, so an unhandled domain
        // error became a bare 502 with no error code.
        // A body that is not JSON is the caller's error. Every route parses its
        // body with JSON.parse, so without this check it surfaced as an unhandled
        // SyntaxError and a 500. It is checked here, once, rather than mapped in
        // renderError, because a SyntaxError raised later (parsing a provider's
        // reply) is a server-side failure and must stay a 500.
        const malformed = malformedJsonBody(event);
        if (malformed) {
            return errorResponse(
                400,
                'VALIDATION_ERROR',
                `Request body is not valid JSON: ${malformed}`,
            );
        }
        try {
            return await r.handler(event, ctx, params);
        } catch (error) {
            return renderError(error, { method, path });
        }
    }

    return errorResponse(404, 'NOT_FOUND', `No route matches ${method} ${event.path}`);
}

/** The parse error of a non-empty request body that is not JSON, else `undefined`. */
function malformedJsonBody(event: {
    body?: string | null;
    isBase64Encoded?: boolean;
}): string | undefined {
    if (typeof event.body !== 'string' || event.isBase64Encoded) return undefined;
    if (event.body.trim() === '') return undefined;
    try {
        JSON.parse(event.body);
        return undefined;
    } catch (error) {
        return error instanceof Error ? error.message : 'unparseable';
    }
}
