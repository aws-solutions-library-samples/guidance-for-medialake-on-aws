/**
 * OpenSearch search client for the Models Service.
 *
 * Provides fuzzy search and filtered listing of catalog aliases via OpenSearch `models-0001`.
 * Uses SigV4 auth via `@aws-sdk/credential-provider-node` for IAM-based access.
 * AWS SDK imports are allowed in infra/ layer.
 *
 */

import { Client } from '@opensearch-project/opensearch';
import { AwsSigv4Signer } from '@opensearch-project/opensearch/aws';
import { defaultProvider } from '@aws-sdk/credential-provider-node';
import { STSClient, AssumeRoleCommand } from '@aws-sdk/client-sts';
import type { Capability, ModelAccess, ModelStatus, ProviderType } from '../domain/models.js';

// ─── Constants ────────────────────────────────────────────────────────

const INDEX_NAME = 'models-0001';
const DEFAULT_PAGE_SIZE = 20;
const MAX_PAGE_SIZE = 100;

// ─── Types ────────────────────────────────────────────────────────────

/** Flat OpenSearch document representing a searchable catalog entity (alias). */
export interface ModelDocument {
    tenant_id: string;
    id: string;
    name: string;
    description: string;
    status: ModelStatus;
    capabilities: Capability[];
    tags: string[];
    provider_id?: ProviderType;
    provider_model_id?: string;
    region?: string;
    modalities?: string[];
    supports_streaming?: boolean;
    supports_async_jobs?: boolean;
    created_by?: string;
    created_at?: string;
    updated_at: string;
    is_default?: boolean;
    version?: number;
}

/** Flat OpenSearch document for a synced provider model (entity_type: provider_model). */
export interface ProviderModelDocument {
    tenant_id: string;
    entity_type: 'provider_model';
    /** Composite `${providerId}/${providerModelId}`. */
    id: string;
    name: string;
    status: ModelStatus;
    capabilities: Capability[];
    provider_id: string;
    provider_model_id: string;
    provider_name: string;
    region: string;
    /** Lowercased at index time (bedrock syncs "TEXT", fal syncs "text"). */
    input_modalities: string[];
    output_modalities: string[];
    inference_types: string[];
    streaming: boolean;
    /** Whether the provider may train on input sent to this model. */
    trains_on_input?: boolean;
    /** Why the integration cannot invoke this model (null/absent when it can). */
    unsupported_reason?: string | null;
    /**
     * Provider entitlement. The indexer writes `enabled` for a row that carries
     * none, so every document has one.
     */
    access: ModelAccess;
    /** Provider-published details (AudioShake); null/absent when the provider gave none. */
    category?: string | null;
    description?: string | null;
    credits_per_minute?: number | null;
    /** From the row's `audioAnalysis` spec. */
    max_duration_seconds?: number | null;
    output_formats?: string[] | null;
    supported_languages?: string[] | null;
    /** Hugging Face row spec, flat; null on other providers. */
    hf_repo?: string | null;
    hf_downstream?: string | null;
    hf_mapped_id?: string | null;
    hf_task?: string | null;
    hf_trust?: string | null;
    hf_license?: string | null;
    last_synced_at: string;
    updated_at: string;
}

/** Options for searching models. */
export interface SearchOptions {
    /** Fuzzy text query across name, description, tags */
    query?: string;
    /** Filter by model status */
    status?: ModelStatus | ModelStatus[];
    /** Filter by capabilities */
    capabilities?: Capability | Capability[];
    /** Filter by provider ID */
    providerId?: ProviderType;
    /** Filter by tags (all must match) */
    tags?: string[];
    /** Filter by is_default flag */
    isDefault?: boolean;
    /** Page size (1–100, default 20) */
    pageSize?: number;
    /** Base64-encoded search_after cursor */
    cursor?: string;
}

/** Paginated search result. */
export interface SearchResult {
    items: ModelDocument[];
    nextCursor: string | null;
    total: number;
    pageSize: number;
}

/** Sortable columns for the provider-model catalog grid. */
export type ProviderModelSortField =
    | 'name'
    | 'provider_id'
    | 'provider_name'
    | 'status'
    | 'last_synced_at';

/** Options for searching provider models. */
export interface ProviderModelSearchOptions {
    /** Fuzzy text query across name / provider_model_id / provider_name. */
    query?: string;
    /**
     * Restrict to one INFERENCE provider — the service that hosts and serves the
     * model (bedrock, fireworks, fal, …), which is what owns credentials and
     * region.
     */
    providerId?: string;
    /**
     * Restrict to one MODEL provider — who publishes the model (Anthropic,
     * Amazon, Mistral, …). A distinct axis from the inference provider: Bedrock
     * serves many publishers, and one publisher is served by many platforms.
     */
    modelProvider?: string;
    /** Filter by lifecycle status. */
    status?: ModelStatus | ModelStatus[];
    /** Filter by (lowercased) input modality, e.g. 'text', 'image', 'audio'. */
    inputModality?: string;
    /** Filter by (lowercased) output modality. */
    outputModality?: string;
    /** Filter by derived capability. */
    capability?: Capability;
    /** Filter by streaming support. */
    streaming?: boolean;
    /** Filter by provider entitlement. */
    access?: ModelAccess;
    /** Column sort — defaults to relevance (with q) or name asc (without). */
    sortBy?: ProviderModelSortField;
    sortOrder?: 'asc' | 'desc';
    /** Page size (1–100, default 20) */
    pageSize?: number;
    /** Base64-encoded search_after cursor */
    cursor?: string;
}

/** Paginated provider-model search result. */
export interface ProviderModelSearchResult {
    items: ProviderModelDocument[];
    nextCursor: string | null;
    total: number;
    pageSize: number;
}

// ─── Client Singleton ─────────────────────────────────────────────────

let _client: Client | null = null;

const stsClient = new STSClient({});

async function getAssumedCredentials() {
    const roleArn = process.env.OPENSEARCH_ROLE_ARN;
    if (!roleArn) {
        // Fall back to default credentials if no role ARN configured
        return defaultProvider()();
    }

    const response = await stsClient.send(
        new AssumeRoleCommand({
            RoleArn: roleArn,
            RoleSessionName: 'models-api-opensearch',
            DurationSeconds: 900,
        }),
    );

    const creds = response.Credentials;
    if (!creds?.AccessKeyId || !creds.SecretAccessKey) {
        throw new Error('Failed to assume OpenSearch FGAC role');
    }

    return {
        accessKeyId: creds.AccessKeyId,
        secretAccessKey: creds.SecretAccessKey,
        sessionToken: creds.SessionToken,
    };
}

/**
 * Exported so the invocation-history reader shares this ONE client.
 *
 * Not because the two searches are related — they are not; that module reads a
 * different index with a different mapping and lifecycle — but because this function
 * owns the SigV4 credential assumption and the cached connection. A second copy
 * would be a second credential path to keep correct, and a second connection pool
 * for no benefit.
 */
export function getClient(): Client {
    if (_client) return _client;

    const endpoint = process.env.OPENSEARCH_ENDPOINT;
    if (!endpoint) {
        throw new Error('OPENSEARCH_ENDPOINT environment variable is not set');
    }

    // `||` so CI's empty-string AWS_REGION falls back too (see integration-client).
    const region = process.env.AWS_REGION || 'us-east-1';

    _client = new Client({
        ...AwsSigv4Signer({
            region,
            getCredentials: getAssumedCredentials,
        }),
        node: endpoint.startsWith('https://') ? endpoint : `https://${endpoint}`,
    });

    return _client;
}

// ─── Query Builder ────────────────────────────────────────────────────

function buildQuery(tenantId: string, options: SearchOptions): Record<string, unknown> {
    const filters: Record<string, unknown>[] = [
        { term: { tenant_id: tenantId } },
    ];

    // The index also holds provider_model documents; the indexer stamps every
    // alias document `entity_type: alias`, so a positive term keeps them out.
    filters.push({ term: { entity_type: 'alias' } });
    const boolQuery: Record<string, unknown> = { filter: filters };

    // Status filter
    if (options.status) {
        const statuses = Array.isArray(options.status) ? options.status : [options.status];
        filters.push({ terms: { status: statuses } });
    }

    // Capabilities filter
    if (options.capabilities) {
        const caps = Array.isArray(options.capabilities) ? options.capabilities : [options.capabilities];
        for (const cap of caps) {
            filters.push({ term: { capabilities: cap } });
        }
    }

    // Provider filter
    if (options.providerId) {
        filters.push({ term: { provider_id: options.providerId } });
    }

    // Tags filter (all must match)
    if (options.tags && options.tags.length > 0) {
        for (const tag of options.tags) {
            filters.push({ term: { tags: tag } });
        }
    }

    // isDefault filter
    if (options.isDefault !== undefined) {
        filters.push({ term: { is_default: options.isDefault } });
    }

    if (options.query) {
        boolQuery.should = buildTextShould(options.query, {
            name: 'name',
            nameKeyword: 'name.keyword',
            keywordFields: ['id', 'tags'],
            textFields: ['description'],
        });
        boolQuery.minimum_should_match = 1;
    }

    return { bool: boolQuery };
}

// ─── Cursor Helpers ───────────────────────────────────────────────────

function encodeCursor(sortValues: unknown[]): string {
    return Buffer.from(JSON.stringify(sortValues)).toString('base64url');
}

function decodeCursor(cursor: string): unknown[] {
    return JSON.parse(Buffer.from(cursor, 'base64url').toString()) as unknown[];
}

// ─── Text Search ──────────────────────────────────────────────────────

/**
 * Fields a text query runs against, in priority order.
 */
interface TextSearchFields {
    /** Analysed field carrying the primary display name (highest priority). */
    name: string;
    /** `name`'s keyword sub-field, used for infix matching. */
    nameKeyword: string;
    /** Keyword fields matched by substring, in descending priority. */
    keywordFields?: string[];
    /** Analysed fields matched fuzzily at the lowest priority. */
    textFields?: string[];
}

/** Escape the characters that carry meaning inside a wildcard pattern. */
function escapeWildcard(value: string): string {
    return value.replace(/([*?\\])/g, '\\$1');
}

/**
 * Build the `should` clauses for a free-text search.
 *
 * `fuzziness` alone does NOT do partial matching — it is an edit distance, so a
 * three-character query like "Mar" is one edit from "mat" but four insertions
 * from "Marengo", and a `keyword` field such as `provider_model_id` only ever
 * matches its whole value. That combination is why typing "Mar" returned
 * nothing while "Marengo" sat in the index.
 *
 * So partial matching is explicit, and ordered by how much a match implies
 * intent (the caller sorts by `_score`, so these boosts ARE the ranking):
 *
 *   1. name, prefix-of-word  — "Mar" → "Marengo Embed"        (strongest)
 *   2. name, fuzzy           — "cluade" → "Claude"            (typo tolerance)
 *   3. name, infix           — "rengo" → "Marengo"
 *   4. keyword fields, infix — "haiku-2024" → the model id
 *   5. text fields, fuzzy    — descriptions and the like       (weakest)
 */
function buildTextShould(query: string, fields: TextSearchFields): Record<string, unknown>[] {
    const q = query.trim();
    const pattern = `*${escapeWildcard(q)}*`;
    const should: Record<string, unknown>[] = [
        { match_phrase_prefix: { [fields.name]: { query: q, boost: 10 } } },
        { match: { [fields.name]: { query: q, fuzziness: 'AUTO', boost: 6 } } },
        {
            wildcard: {
                [fields.nameKeyword]: { value: pattern, case_insensitive: true, boost: 4 },
            },
        },
    ];

    // Descending priority across the keyword fields, all below every name match.
    (fields.keywordFields ?? []).forEach((field, index) => {
        should.push({
            wildcard: {
                [field]: { value: pattern, case_insensitive: true, boost: 3 - index * 0.5 },
            },
        });
    });

    for (const field of fields.textFields ?? []) {
        should.push({ match: { [field]: { query: q, fuzziness: 'AUTO', boost: 1 } } });
    }

    return should;
}

// ─── Search Function ──────────────────────────────────────────────────

/**
 * Search logical models in OpenSearch with mandatory tenant isolation.
 *
 * - If `query` is provided: ranked by relevance via multi_match with fuzziness: AUTO
 * - If no `query`: sorted by updatedAt descending
 * - Supports search_after pagination with base64-encoded cursors
 *
 */
export async function searchModels(
    tenantId: string,
    options: SearchOptions = {},
): Promise<SearchResult> {
    const client = getClient();
    const pageSize = Math.min(Math.max(options.pageSize ?? DEFAULT_PAGE_SIZE, 1), MAX_PAGE_SIZE);

    const query = buildQuery(tenantId, options);

    // Sort: relevance when query present, otherwise updated_at desc
    // Use the doc id as a stable tiebreaker for search_after pagination.
    const sort: Record<string, unknown>[] = options.query
        ? [{ _score: 'desc' }, { updated_at: 'desc' }, { id: 'asc' }]
        : [{ updated_at: 'desc' }, { id: 'asc' }];

    const body: Record<string, unknown> = {
        query,
        sort,
        size: pageSize,
        track_total_hits: true,
    };

    // Apply search_after cursor
    if (options.cursor) {
        body.search_after = decodeCursor(options.cursor);
    }

    const response = await client.search({
        index: INDEX_NAME,
        body,
    });

    const hits = response.body.hits.hits as Array<{
        _source: ModelDocument;
        sort: unknown[];
    }>;

    const total =
        typeof response.body.hits.total === 'number'
            ? response.body.hits.total
            : (response.body.hits.total as { value: number }).value;

    const items = hits.map((hit) => hit._source);

    // Build next cursor from the last hit's sort values
    const lastHit = hits.length > 0 ? hits[hits.length - 1] : null;
    const nextCursor =
        lastHit && hits.length === pageSize ? encodeCursor(lastHit.sort) : null;

    return { items, nextCursor, total, pageSize };
}

/**
 * Reset the client singleton (for testing).
 * @internal
 */
export function _resetClient(): void {
    _client = null;
}

// ─── Provider-Model Facets ────────────────────────────────────────────

/** One filterable value plus how many models carry it. */
export interface FacetValue {
    value: string;
    count: number;
}

/** Facet values available across the (optionally provider-scoped) catalog. */
export interface ProviderModelFacets {
    /** Inference providers — the platforms serving models (bedrock, fal, …). */
    inferenceProviders: FacetValue[];
    /** Model providers — who publishes the model (Anthropic, Amazon, …). */
    modelProviders: FacetValue[];
}

/** Distinct-value cap per facet; comfortably above any real provider count. */
const FACET_SIZE = 200;

/**
 * Aggregate the catalog's provider facets, so a filter offers the values that
 * actually exist rather than a hardcoded list.
 *
 * Scoped by `providerId` when given: inside one provider's screen, the model
 * providers offered should be that provider's publishers only.
 */
export async function searchProviderModelFacets(
    tenantId: string,
    providerId?: string,
): Promise<ProviderModelFacets> {
    const client = getClient();
    const filters: Record<string, unknown>[] = [
        { term: { tenant_id: tenantId } },
        { term: { entity_type: 'provider_model' } },
    ];
    if (providerId) filters.push({ term: { provider_id: providerId } });

    // Untyped like the other search bodies here: the client's typed request (v3)
    // models every query clause, and `filters` is built dynamically.
    const body: Record<string, unknown> = {
        query: { bool: { filter: filters } },
        size: 0,
        aggs: {
            inference_providers: { terms: { field: 'provider_id', size: FACET_SIZE } },
            model_providers: { terms: { field: 'provider_name', size: FACET_SIZE } },
        },
    };
    const response = await client.search({ index: INDEX_NAME, body });

    const aggs = (response.body.aggregations ?? {}) as Record<
        string,
        { buckets?: Array<{ key: string; doc_count: number }> }
    >;
    const toValues = (name: string): FacetValue[] =>
        (aggs[name]?.buckets ?? [])
            .filter((bucket) => bucket.key)
            .map((bucket) => ({ value: bucket.key, count: bucket.doc_count }));

    return {
        inferenceProviders: toValues('inference_providers'),
        modelProviders: toValues('model_providers'),
    };
}

// ─── Provider-Model Search ────────────────────────────────────────────

/** Map a sortable column to its OpenSearch field (text columns sort on .keyword). */
const PROVIDER_MODEL_SORT_FIELDS: Record<ProviderModelSortField, string> = {
    name: 'name.keyword',
    provider_id: 'provider_id',
    provider_name: 'provider_name',
    status: 'status',
    last_synced_at: 'last_synced_at',
};

function buildProviderModelQuery(
    tenantId: string,
    options: ProviderModelSearchOptions,
): Record<string, unknown> {
    const filters: Record<string, unknown>[] = [
        { term: { tenant_id: tenantId } },
        { term: { entity_type: 'provider_model' } },
    ];

    if (options.providerId) {
        filters.push({ term: { provider_id: options.providerId } });
    }
    if (options.modelProvider) {
        filters.push({ term: { provider_name: options.modelProvider } });
    }
    if (options.status) {
        const statuses = Array.isArray(options.status) ? options.status : [options.status];
        filters.push({ terms: { status: statuses } });
    }
    if (options.inputModality) {
        filters.push({ term: { input_modalities: options.inputModality.toLowerCase() } });
    }
    if (options.outputModality) {
        filters.push({ term: { output_modalities: options.outputModality.toLowerCase() } });
    }
    if (options.capability) {
        filters.push({ term: { capabilities: options.capability } });
    }
    if (options.streaming !== undefined) {
        filters.push({ term: { streaming: options.streaming } });
    }
    if (options.access) {
        filters.push({ term: { access: options.access } });
    }

    const boolQuery: Record<string, unknown> = { filter: filters };

    if (options.query) {
        boolQuery.should = buildTextShould(options.query, {
            name: 'name',
            nameKeyword: 'name.keyword',
            // The model id first: a caller pasting "claude-3-haiku-20240307" means
            // the id, not the publisher.
            keywordFields: ['provider_model_id', 'provider_name'],
        });
        // Mandatory with `filter` present — otherwise `should` is purely
        // optional and every filtered document matches the "search".
        boolQuery.minimum_should_match = 1;
    }

    return { bool: boolQuery };
}

/**
 * Search synced provider models in OpenSearch with mandatory tenant isolation.
 *
 * - With `query`: ranked by relevance (fuzzy multi_match), unless an explicit
 *   `sortBy` overrides it — the grid's inline column sort wins over relevance.
 * - Without `query`: sorted by `sortBy` (default name asc).
 * - search_after pagination with base64-encoded cursors; `id` keyword tiebreak.
 */
export async function searchProviderModels(
    tenantId: string,
    options: ProviderModelSearchOptions = {},
): Promise<ProviderModelSearchResult> {
    const client = getClient();
    const pageSize = Math.min(Math.max(options.pageSize ?? DEFAULT_PAGE_SIZE, 1), MAX_PAGE_SIZE);

    const query = buildProviderModelQuery(tenantId, options);

    let sort: Record<string, unknown>[];
    if (options.sortBy) {
        const field = PROVIDER_MODEL_SORT_FIELDS[options.sortBy];
        sort = [{ [field]: options.sortOrder ?? 'asc' }, { id: 'asc' }];
    } else if (options.query) {
        sort = [{ _score: 'desc' }, { id: 'asc' }];
    } else {
        sort = [{ 'name.keyword': 'asc' }, { id: 'asc' }];
    }

    const body: Record<string, unknown> = {
        query,
        sort,
        size: pageSize,
        track_total_hits: true,
    };

    if (options.cursor) {
        body.search_after = decodeCursor(options.cursor);
    }

    const response = await client.search({
        index: INDEX_NAME,
        body,
    });

    const hits = response.body.hits.hits as Array<{
        _source: ProviderModelDocument;
        sort: unknown[];
    }>;

    const total =
        typeof response.body.hits.total === 'number'
            ? response.body.hits.total
            : (response.body.hits.total as { value: number }).value;

    const items = hits.map((hit) => hit._source);

    const lastHit = hits.length > 0 ? hits[hits.length - 1] : null;
    const nextCursor =
        lastHit && hits.length === pageSize ? encodeCursor(lastHit.sort) : null;

    return { items, nextCursor, total, pageSize };
}
