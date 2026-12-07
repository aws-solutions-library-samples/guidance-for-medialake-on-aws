/**
 * Meta Model API model discovery.
 *
 * Meta serves an OpenAI-shaped list at `GET /v1/models` — `{data: [{id, created,
 * ...}]}`, newest first — so discovery is one call with no pagination token. The
 * response is intentionally thin: it names the models and when they were added,
 * and says nothing about modality, context window or price. Everything the catalog
 * needs beyond the id therefore comes from a declared table here rather than from
 * the payload.
 *
 * That is a deliberate inversion of the Fireworks approach, where capability flags
 * ARE on the payload and are read off it. Guessing Meta's capabilities from its
 * model ids would be the alternative, and it fails in the one case that matters:
 * `muse-voice-transcribe-1.0` is speech-to-text and `muse-image-1.0` outputs
 * images, and a name-pattern heuristic that mislabels either would route audio to a
 * chat completion or offer an image model as a transcriber. The families are
 * published and stable, so they are declared.
 *
 * An id that matches no known family is still registered, as chat/text — the
 * conservative default that keeps a newly launched Muse Spark version usable the
 * day it appears, rather than making it invisible until this table is edited.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import type { ProviderModel } from '../../domain/models.js';

const logger = new Logger({ serviceName: 'catalog-sync-meta' });

/** Meta Model API base. One host serves chat, images and speech-to-text. */
const META_API_BASE = 'https://api.meta.ai/v1';

/**
 * Muse Spark's context window, in tokens.
 *
 * One number for every version: 1.3, 1.2 and 1.1 are documented as sharing the
 * same modalities and the same 1,048,576-token window, differing only by
 * capability.
 */
const MUSE_SPARK_CONTEXT_TOKENS = 1_048_576;

/**
 * What a known Meta model family is, in catalog terms.
 *
 * There is no `capabilities` field: `deriveCapabilities` computes those from the
 * modality PAIR (audio in + text out is transcribe, image out is image, text both
 * ways is chat), so declaring them here would state twice what one place decides.
 * Getting the modalities right is therefore the whole job.
 */
interface MetaFamily {
    inputModalities: string[];
    outputModalities: string[];
    /** Context window, recorded as `metadata.maxInputTokens`. */
    maxInputTokens?: number;
    /** False for the families that are not chat completions. */
    responseStreamingSupported: boolean;
    /** `metadata.family`, so a picker can group the versions. */
    family: string;
}

const CHAT_FAMILY: MetaFamily = {
    // Muse Spark reads text, images, video, audio and PDF, and answers with text.
    //
    // Audio is declared because it IS accepted — the model does audio understanding.
    // A consequence is that `deriveCapabilities` also marks Muse Spark `transcribe`
    // (audio in, text out), the same way it does for Bedrock Nova. That is imprecise
    // but not harmful, because `transcribeWithMeta` refuses a non-ASR model by name
    // rather than letting Meta answer a confusing 400 — see there.
    inputModalities: ['text', 'image', 'video', 'audio', 'document'],
    outputModalities: ['text'],
    maxInputTokens: MUSE_SPARK_CONTEXT_TOKENS,
    responseStreamingSupported: true,
    family: 'muse-spark',
};

/**
 * The published families.
 *
 * Matched by prefix so a new point release (`muse-spark-1.4`) and the
 * `-contributor` tier variants are covered without an entry each — the tier
 * changes the price, not the protocol.
 */
const FAMILIES: { prefix: string; family: MetaFamily }[] = [
    {
        prefix: 'muse-voice-transcribe',
        family: {
            inputModalities: ['audio'],
            outputModalities: ['text'],
            // Not a chat completion: reached through `POST /v1/asr/transcribe`, whose
            // streaming form is a WebSocket rather than a streamed HTTP response.
            responseStreamingSupported: false,
            family: 'muse-voice-transcribe',
        },
    },
    {
        prefix: 'muse-image',
        family: {
            inputModalities: ['text', 'image'],
            outputModalities: ['image'],
            responseStreamingSupported: false,
            family: 'muse-image',
        },
    },
    { prefix: 'muse-spark', family: CHAT_FAMILY },
];

/** The family an id belongs to, or the chat default. */
export function familyFor(modelId: string): MetaFamily {
    const id = modelId.trim().toLowerCase();
    return FAMILIES.find((f) => id.startsWith(f.prefix))?.family ?? CHAT_FAMILY;
}

/** One entry of Meta's `GET /v1/models` response. */
export interface MetaModelEntry {
    id: string;
    /** Unix seconds when the model was added to the registry. */
    created?: number;
    object?: string;
    owned_by?: string;
}

interface MetaModelsResponse {
    data?: MetaModelEntry[];
    object?: string;
}

let fetchFn: typeof globalThis.fetch = globalThis.fetch;

/** Visible for testing — inject a mock fetch. */
export function _setFetchFn(fn: typeof globalThis.fetch): void {
    fetchFn = fn;
}

/** Reset to real fetch. */
export function _resetFetchFn(): void {
    fetchFn = globalThis.fetch;
}

/**
 * Whether a Meta model id names a contributor-tier entry.
 *
 * Meta's discovery response carries no tier field — `GET /v1/models` returns only
 * `{id, created, object, owned_by}` — so the suffix is the only signal available.
 * Matching it here, once, at the boundary where Meta's naming is already known, is
 * what keeps that provider-specific string out of the policy gate and the UI: both
 * read the declared `trainsOnInput` instead.
 *
 * Anchored to the end of the id so a future `muse-spark-contributor-preview` still
 * matches, while a model merely mentioning the word elsewhere does not.
 */
export function isContributorTier(modelId: string): boolean {
    return /-contributor$/.test(modelId);
}

/** Map one Meta entry onto a catalog row. */
function mapMetaModel(entry: MetaModelEntry, tenantId: string): ProviderModel {
    const family = familyFor(entry.id);
    const contributor = isContributorTier(entry.id);
    return {
        providerId: 'meta',
        tenantId,
        providerModelId: entry.id,
        modelName: entry.id,
        providerName: 'meta',
        // Meta Model API is a single global endpoint with no regional selection, so
        // there is no region to record. Empty rather than invented: writing a region
        // here would imply a placement choice the caller does not have.
        region: '',
        inputModalities: family.inputModalities,
        outputModalities: family.outputModalities,
        responseStreamingSupported: family.responseStreamingSupported,
        // Every Meta model is on-demand; there is no provisioned tier to declare.
        inferenceTypesSupported: ['ON_DEMAND'],
        status: 'active',
        lastSyncedAt: new Date().toISOString(),
        // Set only when true. Writing `false` on every other row would claim the
        // catalog has verified those models are not trained on, which no provider
        // states and this sync cannot know.
        ...(contributor ? { trainsOnInput: true } : {}),
        metadata: {
            family: family.family,
            ...(family.maxInputTokens !== undefined
                ? { maxInputTokens: family.maxInputTokens }
                : {}),
        },
    };
}

/**
 * Discover the models a Meta API key can reach.
 *
 * @returns The mapped catalog rows and the raw entries, so the pricing step can
 *   interpret the same payload instead of fetching it again.
 */
export async function syncMetaModels(
    tenantId: string,
    apiKey: string,
): Promise<{ models: ProviderModel[]; rawEntries: MetaModelEntry[] }> {
    logger.info('Listing Meta models');

    const response = await fetchFn(`${META_API_BASE}/models`, {
        method: 'GET',
        headers: {
            Authorization: `Bearer ${apiKey}`,
            'Content-Type': 'application/json',
        },
    });

    if (!response.ok) {
        const body = await response.text().catch(() => '');
        throw new Error(`Meta API returned ${response.status}: ${body.slice(0, 300)}`);
    }

    const payload = (await response.json()) as MetaModelsResponse;
    const entries = (payload.data ?? []).filter(
        (entry): entry is MetaModelEntry => typeof entry?.id === 'string' && entry.id.trim() !== '',
    );

    const models = entries.map((entry) => mapMetaModel(entry, tenantId));

    logger.info('Meta models discovered', {
        count: models.length,
        // Counted from the families rather than from a capabilities field, which the
        // catalog row does not carry — `deriveCapabilities` computes those downstream.
        transcribe: entries.filter((e) => familyFor(e.id).family === 'muse-voice-transcribe')
            .length,
        image: entries.filter((e) => familyFor(e.id).family === 'muse-image').length,
    });

    return { models, rawEntries: entries };
}
