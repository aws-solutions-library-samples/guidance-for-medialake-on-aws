/**
 * fal.ai model discovery — calls the fal Platform API to list all
 * available model endpoints with cursor-based pagination.
 *
 * API: GET https://api.fal.ai/v1/models
 * Auth: Authorization: Key {api_key}
 * Pagination: cursor-based via next_cursor / has_more
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import type { ProviderModel } from '../../domain/models.js';

const logger = new Logger({ serviceName: 'catalog-sync-fal' });

const FAL_API_BASE = 'https://api.fal.ai/v1';
const PAGE_SIZE = 100;

// ─── Types ────────────────────────────────────────────────────────────

export interface FalModelMetadata {
    display_name?: string;
    category?: string;
    description?: string;
    status?: string;
    tags?: string[];
    updated_at?: string;
    thumbnail_url?: string;
    model_url?: string;
    date?: string;
}

export interface FalModelEntry {
    endpoint_id: string;
    metadata?: FalModelMetadata;
}

export interface FalModelsResponse {
    models: FalModelEntry[];
    next_cursor: string | null;
    has_more: boolean;
}

// ─── Fetch function (injectable for testing) ──────────────────────────

let fetchFn: typeof globalThis.fetch = globalThis.fetch;

export function _setFetchFn(fn: typeof globalThis.fetch): void {
    fetchFn = fn;
}

export function _resetFetchFn(): void {
    fetchFn = globalThis.fetch;
}

// ─── Helpers ──────────────────────────────────────────────────────────

/**
 * Why an entry with no recognisable category or endpoint pattern is not invocable.
 *
 * Such an entry used to be filed as text-to-image. An audio endpoint misfiled that
 * way is offered in image pickers and its invocation is sent the image request
 * shape. Unknown is recorded as unknown: the entry stays listed, with no
 * modalities, and resolution refuses it with this reason until fal reports a
 * category this module maps.
 */
export const FAL_UNKNOWN_MODALITY_REASON =
    'fal did not report a category Media Lake recognises for this endpoint, so its ' +
    'input and output modalities are unknown';

/** Endpoint-id segments that mark an audio edit (audio in, audio out). */
const AUDIO_EDIT_PATTERNS = ['audio-to-audio', 'audio-inpaint', 'audio-outpaint'];

interface DerivedModalities {
    inputModalities: string[];
    outputModalities: string[];
    /** Set when neither the category nor the endpoint id identifies the modalities. */
    unknown?: true;
}

/**
 * Derive input/output modalities from fal model category and tags.
 */
export function deriveModalities(entry: FalModelEntry): DerivedModalities {
    const category = entry.metadata?.category?.toLowerCase() ?? '';
    const tags = (entry.metadata?.tags ?? []).map((t) => t.toLowerCase());
    const endpointId = entry.endpoint_id.toLowerCase();

    const inputModalities: string[] = [];
    const outputModalities: string[] = [];

    // Text-to-image
    if (category.includes('text-to-image') || category.includes('image-generation')) {
        inputModalities.push('text');
        outputModalities.push('image');
    }
    // Image-to-image
    else if (category.includes('image-to-image') || category.includes('image-editing')) {
        inputModalities.push('text', 'image');
        outputModalities.push('image');
    }
    // Text-to-video
    else if (category.includes('text-to-video') || category.includes('video-generation')) {
        inputModalities.push('text');
        outputModalities.push('video');
    }
    // Image-to-video
    else if (category.includes('image-to-video')) {
        inputModalities.push('text', 'image');
        outputModalities.push('video');
    }
    // Text-to-speech / audio
    else if (category.includes('text-to-speech') || category.includes('text-to-audio')) {
        inputModalities.push('text');
        outputModalities.push('audio');
    }
    // Speech-to-text / transcription. `audio-to-text` is a real category fal
    // returns (verified live: fal-ai/silero-vad, nvidia/nemotron-3-nano-omni/audio)
    // — without it those fall through to the endpoint-id fallback below, which
    // guesses text-to-audio for anything audio-ish and inverts the modalities.
    else if (
        category.includes('speech-to-text') ||
        category.includes('transcription') ||
        category.includes('audio-to-text')
    ) {
        inputModalities.push('audio');
        outputModalities.push('text');
    }
    // Audio-to-audio: inpainting, outpainting, remix. Checked before the endpoint
    // fallback, which has no audio-in arm and filed these as text-to-image.
    else if (
        category.includes('audio-to-audio') ||
        category.includes('audio-editing') ||
        category.includes('audio-inpaint') ||
        category.includes('audio-outpaint')
    ) {
        inputModalities.push('text', 'audio');
        outputModalities.push('audio');
    }
    // LLM / chat
    else if (category.includes('llm') || category.includes('chat') || category.includes('text-generation')) {
        inputModalities.push('text');
        outputModalities.push('text');
    }
    // Vision
    else if (category.includes('vision') || tags.includes('vision')) {
        inputModalities.push('text', 'image');
        outputModalities.push('text');
    }
    // Embedding
    else if (category.includes('embedding')) {
        inputModalities.push('text');
        outputModalities.push('EMBEDDING');
    }
    // Fallback: infer from endpoint ID patterns
    else {
        if (AUDIO_EDIT_PATTERNS.some((p) => endpointId.includes(p))) {
            // Before the image patterns: `ace-step/audio-inpaint` must not match an
            // image-inpainting guess.
            inputModalities.push('text', 'audio');
            outputModalities.push('audio');
        } else if (endpointId.includes('flux') || endpointId.includes('sdxl') || endpointId.includes('stable-diffusion') || endpointId.includes('banana') || endpointId.includes('playground') || endpointId.includes('kolors') || endpointId.includes('recraft') || endpointId.includes('ideogram') || endpointId.includes('aura')) {
            inputModalities.push('text');
            outputModalities.push('image');
        } else if (endpointId.includes('video') || endpointId.includes('kling') || endpointId.includes('minimax-video') || endpointId.includes('luma') || endpointId.includes('runway') || endpointId.includes('wan') || endpointId.includes('hunyuan-video') || endpointId.includes('ltx')) {
            inputModalities.push('text');
            outputModalities.push('video');
        } else if (endpointId.includes('whisper') || endpointId.includes('tts') || endpointId.includes('speech') || endpointId.includes('kokoro') || endpointId.includes('melo') || endpointId.includes('mars')) {
            inputModalities.push('text');
            outputModalities.push('audio');
        } else if (endpointId.includes('llm') || endpointId.includes('llama') || endpointId.includes('qwen') || endpointId.includes('mistral') || endpointId.includes('gemma') || endpointId.includes('wizardlm')) {
            inputModalities.push('text');
            outputModalities.push('text');
        } else {
            // Unknown model. No modalities rather than a guess: see
            // FAL_UNKNOWN_MODALITY_REASON.
            return { inputModalities: [], outputModalities: [], unknown: true };
        }
    }

    return { inputModalities, outputModalities };
}

/**
 * Map a fal model entry to a ProviderModel record.
 */
function mapFalModel(
    entry: FalModelEntry,
    tenantId: string,
): ProviderModel {
    const { inputModalities, outputModalities, unknown } = deriveModalities(entry);
    const status = entry.metadata?.status === 'deprecated' ? 'deprecated' as const : 'active' as const;

    return {
        providerId: 'fal',
        tenantId,
        providerModelId: entry.endpoint_id,
        modelName: entry.metadata?.display_name ?? entry.endpoint_id,
        providerName: 'fal.ai',
        region: 'us-east-1',
        inputModalities,
        outputModalities,
        responseStreamingSupported: true,
        inferenceTypesSupported: ['ON_DEMAND'],
        status,
        lastSyncedAt: new Date().toISOString(),
        ...(unknown ? { unsupportedReason: FAL_UNKNOWN_MODALITY_REASON } : {}),
    };
}

// ─── Main sync function ───────────────────────────────────────────────

/**
 * Discover all available fal.ai model endpoints with cursor pagination.
 *
 * Calls GET /v1/models and follows next_cursor until has_more is false.
 */
export async function syncFalModels(
    tenantId: string,
    apiKey: string,
): Promise<ProviderModel[]> {
    logger.info('Listing fal.ai models');

    const allModels: ProviderModel[] = [];
    let cursor: string | null = null;
    let pageCount = 0;

    do {
        const params = new URLSearchParams({
            limit: String(PAGE_SIZE),
        });
        if (cursor) {
            params.set('cursor', cursor);
        }

        const url = `${FAL_API_BASE}/models?${params.toString()}`;

        const response = await fetchFn(url, {
            method: 'GET',
            headers: {
                Authorization: `Key ${apiKey}`,
                'Content-Type': 'application/json',
            },
        });

        if (!response.ok) {
            const body = await response.text().catch(() => '');
            throw new Error(
                `fal.ai API returned ${response.status}: ${body}`,
            );
        }

        const data = (await response.json()) as FalModelsResponse;
        const models = data.models ?? [];

        pageCount++;
        logger.info('fal.ai models page fetched', {
            page: pageCount,
            modelsOnPage: models.length,
            hasMore: data.has_more,
        });

        const mapped = models
            .filter((m) => m.endpoint_id)
            .map((m) => mapFalModel(m, tenantId));

        allModels.push(...mapped);
        cursor = data.has_more ? data.next_cursor : null;
    } while (cursor);

    logger.info('fal.ai models discovered', { count: allModels.length, pages: pageCount });

    return allModels;
}
