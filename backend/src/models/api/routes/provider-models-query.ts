/**
 * Shared query engine for the provider-model catalog endpoints:
 *
 *   GET /models/provider-models              — all models across all providers
 *   GET /models/providers/{id}/models        — one provider's models
 *
 * Both take the same server-side search / filter / sort / pagination params
 * (ProviderModelsQuerySchema) and return the same wire item shape.
 *
 * OpenSearch is the primary engine (fuzzy relevance + search_after paging).
 * DynamoDB is a FULLY FUNCTIONAL fallback, not a degraded one: it loads the
 * whole tenant partition (bounded — see listAllProviderModels), then applies
 * the same filters, sort, and search in memory with offset-cursor pagination.
 * This matters because the OpenSearch index is populated asynchronously from
 * DynamoDB Streams, so a just-synced catalog (stream lag) or an index being
 * rebuilt has rows only DynamoDB holds — a "fallback that drops your filters"
 * would silently return the wrong list.
 *
 * Fallback cursors are prefixed `ddb:` so a page sequence never switches
 * engines mid-stream (an OS search_after cursor is meaningless to the
 * fallback and vice versa).
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { deriveCapabilities } from '../../domain/catalog-resolver.js';
import {
    deriveTestTypes,
    testBlockReason,
    type ModelTestType,
    type TestBlockReason,
} from '../../domain/test-strategy.js';
import type { Capability, ModelAccess, ModelStatus, ProviderModel, HuggingFaceRowSpec } from '../../domain/models.js';
import { listAllProviderModels } from '../../infra/catalog-repository.js';
import {
    searchProviderModels,
    type ProviderModelDocument,
    type ProviderModelSearchOptions,
} from '../../infra/search-client.js';
import type { ProviderModelsQuery } from '../models.js';

const logger = new Logger({ serviceName: 'models-provider-models' });

/** Wire shape for a catalog row — camelCase, modality values lowercased. */
export interface ProviderModelItem {
    providerId: string;
    providerModelId: string;
    modelName: string;
    providerName: string;
    region: string;
    inputModalities: string[];
    outputModalities: string[];
    inferenceTypesSupported: string[];
    responseStreamingSupported: boolean;
    /**
     * True when the provider may train on prompts and completions sent here.
     *
     * Published because it changes what a model COSTS and what happens to the data
     * sent to it, and both matter at the moment of selection. Always present rather
     * than optional, so a client cannot mistake "field absent because this API is
     * older" for "false".
     */
    trainsOnInput: boolean;
    /**
     * Why the integration cannot invoke this model, when it cannot.
     *
     * Present only for such models (ElevenLabs voice changer / voice design /
     * realtime). They stay listed so policy can govern them, and the grid marks
     * them "Not supported yet" instead of presenting them as plain Active.
     */
    unsupportedReason?: string;
    /**
     * Provider entitlement, when the row carries one; absent means `enabled`.
     *
     * `request_access` marks a model the provider lists but has not granted this
     * account (AudioShake's gated models). The grid shows it "Access required" —
     * not "Not supported yet", which is reserved for a Media Lake gap — because the
     * fix is a request in the provider's console followed by a sync.
     */
    access?: ModelAccess;
    /** The provider's own grouping, when it publishes one. */
    category?: string;
    /** The provider's description of the model, when it publishes one. */
    description?: string;
    /** Provider credits per minute of input, in the provider's own currency. */
    creditsPerMinute?: number;
    /** The provider's published source-duration cap, read from `audioAnalysis`. */
    maxDurationSeconds?: number;
    /** What the model can return, read from `audioAnalysis`. */
    outputFormats?: string[];
    /** What the model can transcribe, read from `audioAnalysis`. */
    supportedLanguages?: string[];
    status: ModelStatus;
    lastSyncedAt: string;
    /** Derived from modalities — what the capability pickers filter on. */
    capabilities: Capability[];
    /**
     * The smoke tests the service can actually run against this model.
     *
     * Published so the Test Model dialog offers exactly what `POST /models/test`
     * will accept, instead of re-deriving the rules client-side and drifting.
     */
    supportedTestTypes: ModelTestType[];
    /**
     * Why a synchronous test of this model is impossible, when it is.
     *
     * Published so the Test Model dialog can state the reason immediately
     * instead of asking for an asset first and only then revealing that (say) a
     * bidirectional speech model can never be smoke-tested.
     */
    testBlocked?: TestBlockReason;
    /** Hugging Face rows: the pinned repo and downstream and the trust level. */
    huggingface?: HuggingFaceRowSpec;
}

export interface ProviderModelsPage {
    items: ProviderModelItem[];
    nextCursor: string | null;
    pageSize: number;
    /** Total matches when known (OpenSearch / fallback both report it). */
    total: number;
}

const DDB_CURSOR_PREFIX = 'ddb:';

// ─── Wire mapping ─────────────────────────────────────────────────────

/** Emit `testBlocked` only when there IS a reason (keeps the row lean). */
function blockedFields(model: {
    providerId: string;
    providerModelId: string;
    inputModalities: string[];
    outputModalities: string[];
    inferenceTypesSupported: string[];
    unsupportedReason?: string;
    access?: ModelAccess;
}): { testBlocked?: TestBlockReason } {
    const reason = testBlockReason(model);
    return reason ? { testBlocked: reason } : {};
}

type DetailFields = Pick<
    ProviderModelItem,
    | 'access'
    | 'category'
    | 'description'
    | 'creditsPerMinute'
    | 'maxDurationSeconds'
    | 'outputFormats'
    | 'supportedLanguages'
>;

/**
 * The entitlement and provider-published details, each included only when present.
 *
 * Both engines funnel through here so they emit the same keys under the same rule:
 * a non-empty string, a finite number, a non-empty list. A field the provider did
 * not state carries no key at all, which the grid reads as "not stated" — never as
 * a zero rate or a list that accepts nothing.
 */
function detailFields(source: {
    access?: ModelAccess | null;
    category?: string | null;
    description?: string | null;
    creditsPerMinute?: number | null;
    maxDurationSeconds?: number | null;
    outputFormats?: string[] | null;
    supportedLanguages?: string[] | null;
}): DetailFields {
    const text = (value: string | null | undefined): value is string =>
        typeof value === 'string' && value.length > 0;
    const number = (value: number | null | undefined): value is number =>
        typeof value === 'number' && Number.isFinite(value);
    const list = (value: string[] | null | undefined): value is string[] =>
        Array.isArray(value) && value.length > 0;
    return {
        ...(text(source.access) ? { access: source.access } : {}),
        ...(text(source.category) ? { category: source.category } : {}),
        ...(text(source.description) ? { description: source.description } : {}),
        ...(number(source.creditsPerMinute) ? { creditsPerMinute: source.creditsPerMinute } : {}),
        ...(number(source.maxDurationSeconds)
            ? { maxDurationSeconds: source.maxDurationSeconds }
            : {}),
        ...(list(source.outputFormats) ? { outputFormats: source.outputFormats } : {}),
        ...(list(source.supportedLanguages) ? { supportedLanguages: source.supportedLanguages } : {}),
    };
}

function fromDocument(doc: ProviderModelDocument): ProviderModelItem {
    return {
        providerId: doc.provider_id,
        providerModelId: doc.provider_model_id,
        modelName: doc.name,
        providerName: doc.provider_name,
        region: doc.region,
        inputModalities: doc.input_modalities ?? [],
        outputModalities: doc.output_modalities ?? [],
        inferenceTypesSupported: doc.inference_types ?? [],
        responseStreamingSupported: doc.streaming ?? false,
        trainsOnInput: doc.trains_on_input ?? false,
        ...(doc.unsupported_reason ? { unsupportedReason: doc.unsupported_reason } : {}),
        ...(doc.hf_repo && doc.hf_downstream
            ? {
                  huggingface: {
                      repo: doc.hf_repo,
                      downstream: doc.hf_downstream,
                      mappedId: doc.hf_mapped_id ?? '',
                      task: (doc.hf_task ?? '') as HuggingFaceRowSpec['task'],
                      trust: (doc.hf_trust ?? 'unreviewed') as HuggingFaceRowSpec['trust'],
                      license: doc.hf_license ?? '',
                  },
              }
            : {}),
        // The index stores these snake_case and flat — the indexer lifts the last
        // three out of the row's `audioAnalysis` spec — so they map one to one.
        ...detailFields({
            access: doc.access,
            category: doc.category,
            description: doc.description,
            creditsPerMinute: doc.credits_per_minute,
            maxDurationSeconds: doc.max_duration_seconds,
            outputFormats: doc.output_formats,
            supportedLanguages: doc.supported_languages,
        }),
        status: doc.status,
        lastSyncedAt: doc.last_synced_at ?? '',
        capabilities: doc.capabilities ?? [],
        supportedTestTypes: deriveTestTypes({
            providerId: doc.provider_id,
            providerModelId: doc.provider_model_id,
            inputModalities: doc.input_modalities ?? [],
            outputModalities: doc.output_modalities ?? [],
        }),
        ...blockedFields({
            providerId: doc.provider_id,
            providerModelId: doc.provider_model_id,
            inputModalities: doc.input_modalities ?? [],
            outputModalities: doc.output_modalities ?? [],
            inferenceTypesSupported: doc.inference_types ?? [],
            unsupportedReason: doc.unsupported_reason ?? undefined,
            access: doc.access,
        }),
    };
}

function fromRecord(pm: ProviderModel): ProviderModelItem {
    return {
        providerId: pm.providerId,
        providerModelId: pm.providerModelId,
        modelName: pm.modelName || pm.providerModelId,
        providerName: pm.providerName ?? '',
        region: pm.region ?? '',
        inputModalities: (pm.inputModalities ?? []).map((m) => m.toLowerCase()),
        outputModalities: (pm.outputModalities ?? []).map((m) => m.toLowerCase()),
        inferenceTypesSupported: pm.inferenceTypesSupported ?? [],
        responseStreamingSupported: pm.responseStreamingSupported ?? false,
        trainsOnInput: pm.trainsOnInput ?? false,
        ...(pm.unsupportedReason ? { unsupportedReason: pm.unsupportedReason } : {}),
        ...(pm.huggingface ? { huggingface: pm.huggingface } : {}),
        ...detailFields({
            access: pm.access,
            category: pm.category,
            description: pm.description,
            creditsPerMinute: pm.creditsPerMinute,
            maxDurationSeconds: pm.audioAnalysis?.maxDurationSeconds,
            outputFormats: pm.audioAnalysis?.outputFormats,
            supportedLanguages: pm.audioAnalysis?.supportedLanguages,
        }),
        status: pm.status,
        lastSyncedAt: pm.lastSyncedAt ?? '',
        capabilities: deriveCapabilities(pm),
        supportedTestTypes: deriveTestTypes({
            providerId: pm.providerId,
            providerModelId: pm.providerModelId,
            inputModalities: pm.inputModalities ?? [],
            outputModalities: pm.outputModalities ?? [],
        }),
        ...blockedFields({
            providerId: pm.providerId,
            providerModelId: pm.providerModelId,
            inputModalities: pm.inputModalities ?? [],
            outputModalities: pm.outputModalities ?? [],
            inferenceTypesSupported: pm.inferenceTypesSupported ?? [],
            unsupportedReason: pm.unsupportedReason,
            access: pm.access,
        }),
    };
}

// ─── DynamoDB fallback: filter / search / sort / paginate in memory ───

function matchesFilters(item: ProviderModelItem, query: ProviderModelsQuery): boolean {
    if (query.model_provider && item.providerName !== query.model_provider) {
        return false;
    }
    if (query.status) {
        const statuses = query.status.split(',').map((s) => s.trim());
        if (!statuses.includes(item.status)) return false;
    }
    if (query.input_modality && !item.inputModalities.includes(query.input_modality.toLowerCase())) {
        return false;
    }
    if (
        query.output_modality &&
        !item.outputModalities.includes(query.output_modality.toLowerCase())
    ) {
        return false;
    }
    if (query.capability && !item.capabilities.includes(query.capability)) {
        return false;
    }
    if (query.streaming !== undefined && item.responseStreamingSupported !== query.streaming) {
        return false;
    }
    // Absent reads as `enabled`, exactly as the OpenSearch filter treats a document
    // with no `access`, so the two engines return the same rows.
    if (query.access && (item.access ?? 'enabled') !== query.access) return false;
    if (query.q && textMatchRank(item, query.q) === 0) return false;
    return true;
}

/**
 * How well a row matches a free-text query, mirroring the OpenSearch boosts so
 * the fallback ranks results the same way (higher is better, 0 = no match):
 * a name prefix beats a name substring, which beats an id or publisher hit.
 */
export function textMatchRank(item: ProviderModelItem, query: string): number {
    const needle = query.trim().toLowerCase();
    if (!needle) return 1;
    const name = item.modelName.toLowerCase();
    // Prefix of the name, or of any word within it ("mar" → "Marengo Embed").
    if (name.split(/[\s\-_/.]+/).some((word) => word.startsWith(needle))) return 4;
    if (name.includes(needle)) return 3;
    if (item.providerModelId.toLowerCase().includes(needle)) return 2;
    if (item.providerName.toLowerCase().includes(needle)) return 1;
    return 0;
}

function compareItems(
    a: ProviderModelItem,
    b: ProviderModelItem,
    sortBy: NonNullable<ProviderModelsQuery['sort_by']>,
    sortOrder: 'asc' | 'desc',
): number {
    let cmp: number;
    switch (sortBy) {
        case 'provider_id':
            cmp = a.providerId.localeCompare(b.providerId);
            break;
        case 'provider_name':
            cmp = a.providerName.localeCompare(b.providerName);
            break;
        case 'status':
            cmp = a.status.localeCompare(b.status);
            break;
        case 'last_synced_at':
            cmp = a.lastSyncedAt.localeCompare(b.lastSyncedAt);
            break;
        case 'name':
        default:
            cmp = a.modelName.toLowerCase().localeCompare(b.modelName.toLowerCase());
            break;
    }
    if (cmp === 0) {
        // Stable composite-id tiebreak so paging never skips or repeats rows.
        cmp = `${a.providerId}/${a.providerModelId}`.localeCompare(
            `${b.providerId}/${b.providerModelId}`,
        );
    }
    return sortOrder === 'desc' ? -cmp : cmp;
}

function decodeDdbCursor(cursor: string | undefined): number {
    if (!cursor?.startsWith(DDB_CURSOR_PREFIX)) return 0;
    const offset = Number(cursor.slice(DDB_CURSOR_PREFIX.length));
    return Number.isFinite(offset) && offset > 0 ? Math.floor(offset) : 0;
}

async function queryViaDynamo(
    tenantId: string,
    query: ProviderModelsQuery,
    providerId?: string,
): Promise<ProviderModelsPage> {
    const records = await listAllProviderModels(tenantId, providerId ?? query.provider_id);
    const filtered = records.map(fromRecord).filter((item) => matchesFilters(item, query));

    // Searching without an explicit column sort ranks by match quality, the way
    // the OpenSearch path sorts by _score.
    if (query.q && !query.sort_by) {
        filtered.sort((a, b) => {
            const delta = textMatchRank(b, query.q!) - textMatchRank(a, query.q!);
            return delta !== 0 ? delta : compareItems(a, b, 'name', 'asc');
        });
    } else {
        const sortBy = query.sort_by ?? 'name';
        filtered.sort((a, b) => compareItems(a, b, sortBy, query.sort_order));
    }

    const offset = decodeDdbCursor(query.cursor);
    const items = filtered.slice(offset, offset + query.pageSize);
    const nextOffset = offset + items.length;
    const nextCursor = nextOffset < filtered.length ? `${DDB_CURSOR_PREFIX}${nextOffset}` : null;

    return { items, nextCursor, pageSize: query.pageSize, total: filtered.length };
}

// ─── Entry point ──────────────────────────────────────────────────────

/**
 * Run a provider-model catalog query: OpenSearch primary, DynamoDB fallback.
 *
 * `providerId` (from the path) wins over the `provider_id` query param.
 */
export async function queryProviderModels(
    tenantId: string,
    query: ProviderModelsQuery,
    providerId?: string,
): Promise<ProviderModelsPage> {
    // A ddb: cursor pins the whole sequence to the fallback engine.
    if (query.cursor?.startsWith(DDB_CURSOR_PREFIX)) {
        return queryViaDynamo(tenantId, query, providerId);
    }

    const options: ProviderModelSearchOptions = {
        query: query.q,
        providerId: providerId ?? query.provider_id,
        modelProvider: query.model_provider,
        inputModality: query.input_modality,
        outputModality: query.output_modality,
        capability: query.capability,
        streaming: query.streaming,
        access: query.access,
        sortBy: query.sort_by,
        sortOrder: query.sort_order,
        pageSize: query.pageSize,
        cursor: query.cursor,
    };
    if (query.status) {
        const statuses = query.status.split(',').map((s) => s.trim()) as ModelStatus[];
        options.status = statuses.length === 1 ? statuses[0] : statuses;
    }

    try {
        const result = await searchProviderModels(tenantId, options);
        // An empty index (stream lag after a first sync, or an index rebuild) is
        // indistinguishable from "no matches" — but an UNFILTERED
        // empty first page almost certainly means the index is cold while
        // DynamoDB has data. Fall back in that one case so the catalog is
        // never invisibly empty.
        const unfilteredFirstPage =
            !query.cursor &&
            !query.q &&
            !query.status &&
            !query.model_provider &&
            !query.input_modality &&
            !query.output_modality &&
            !query.capability &&
            !query.access &&
            query.streaming === undefined;
        if (result.items.length === 0 && unfilteredFirstPage) {
            const fallback = await queryViaDynamo(tenantId, query, providerId);
            if (fallback.items.length > 0) return fallback;
        }
        return {
            items: result.items.map(fromDocument),
            nextCursor: result.nextCursor,
            pageSize: result.pageSize,
            total: result.total,
        };
    } catch (err) {
        // Only fall back when the fallback can actually honour the request.
        // A non-`ddb:` cursor is an OpenSearch search_after token, which
        // `decodeDdbCursor` reads as offset 0 — so falling back mid-scroll
        // would silently re-serve page one as if it were page N, appending
        // duplicates to the caller's list. Failing is the honest answer; the
        // client restarts the sequence and gets a coherent `ddb:` one.
        const isOpenSearchCursor =
            query.cursor !== undefined && !query.cursor.startsWith(DDB_CURSOR_PREFIX);
        if (isOpenSearchCursor) {
            logger.error('OpenSearch provider-model query failed mid-sequence; cannot fall back', {
                error: err instanceof Error ? err.message : String(err),
            });
            throw err;
        }
        logger.warn('OpenSearch provider-model query failed; falling back to DynamoDB', {
            error: err instanceof Error ? err.message : String(err),
        });
        return queryViaDynamo(tenantId, query, providerId);
    }
}
