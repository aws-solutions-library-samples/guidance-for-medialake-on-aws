/**
 * TwelveLabs Marengo embeddings on the TwelveLabs SaaS API (Embed API v2).
 *
 * The SaaS counterpart of `marengo-embed.ts` (Bedrock `StartAsyncInvoke`). The
 * two share a model family and nothing else:
 *
 *   | | Bedrock Marengo 3.0 | SaaS Marengo 3.5 |
 *   |---|---|---|
 *   | text/image query | `InvokeModel` | `POST /embed-v2`, `input_type: multi_input` |
 *   | video/audio | `StartAsyncInvoke` → S3 output | `POST /embed-v2/tasks` → poll `GET /embed-v2/tasks/{id}` |
 *   | media | `s3Location` + `bucketOwner` | a URL the platform downloads |
 *   | families | visual, audio, transcription | visual, audio (audio includes speech) |
 *   | segmentation | flat `{method, …}` | nested `{temporal: {strategy, …}}` |
 *
 * Marengo 3.5 vectors are 512-d like 3.0's but live in a DIFFERENT space: TwelveLabs
 * states the two are not compatible. That is why the catalog tags this model
 * with its own embedding space, and why the vector plane stores its vectors in
 * their own indexes rather than beside 3.0's.
 *
 */

import type { EmbedItem, ProviderCredentials } from '../domain/models.js';
import { mediaReferenceOf, textOf } from '../domain/embed-routing.js';
import { toFetchableUrl, twelveLabsRequest, TwelveLabsApiError } from './twelvelabs-client.js';

/** The SaaS Marengo generations this adapter speaks to. */
export const TWELVELABS_MARENGO_MODELS = ['marengo3.5'] as const;

/** Families Marengo 3.5 accepts on video/audio. `transcription` is 3.0-only. */
const MARENGO_35_FAMILIES = new Set(['visual', 'audio']);

/** True when a provider model id names a SaaS Marengo generation. */
export function isTwelveLabsSaasMarengo(providerModelId: string): boolean {
    return /^marengo\d/.test(providerModelId.toLowerCase());
}

/** The embed options this adapter reads off a request. */
export interface TwelveLabsEmbedOptions {
    embeddingOptions?: string[];
    embeddingScopes?: string[];
    segmentation?: { method: 'dynamic' | 'fixed'; minDurationSec?: number; durationSec?: number };
    fused?: boolean;
}

/** A synchronous embed answer. */
export interface TwelveLabsSyncEmbedding {
    vector: number[];
    /** Input tokens per content type, when the platform reported them. */
    inputTokens?: number;
    raw: unknown;
}

/** Normalized async task status. */
export type TwelveLabsEmbedTaskStatus = 'processing' | 'ready' | 'failed';

export interface TwelveLabsEmbedTaskState {
    status: TwelveLabsEmbedTaskStatus;
    /** The raw task body — `data[]` is what `normalizeItemEmbeddings` reads. */
    body: Record<string, unknown>;
    failureMessage?: string;
}

/** Sum a `{text: 27, image: 1024}` usage map into one input-token count. */
function sumTokens(usage: unknown): number | undefined {
    const inputTokens = (usage as { input_tokens?: Record<string, unknown> } | undefined)?.input_tokens;
    if (!inputTokens || typeof inputTokens !== 'object') return undefined;
    let total = 0;
    let any = false;
    for (const value of Object.values(inputTokens)) {
        if (typeof value === 'number' && Number.isFinite(value)) {
            total += value;
            any = true;
        }
    }
    return any ? total : undefined;
}

/**
 * Embed one text or image item synchronously.
 *
 * Marengo 3.5's synchronous method takes a single input type, `multi_input`,
 * carrying text, media sources, or both. A search query is the text case, and
 * it must be embedded by the SAME model the corpus was — which is the whole
 * reason this path exists rather than a cheaper text encoder.
 */
export async function embedSyncWithTwelveLabs(args: {
    credentials: ProviderCredentials | undefined;
    providerModelId: string;
    item: EmbedItem;
}): Promise<TwelveLabsSyncEmbedding> {
    const { item } = args;
    let multiInput: Record<string, unknown>;

    if (item.modality === 'text') {
        const text = textOf(item);
        if (!text) {
            throw new TwelveLabsApiError(`Embed item '${item.id}' carries no text`, {
                statusCode: 422,
                retryable: false,
                code: 'INVALID_EMBED_ITEM',
            });
        }
        multiInput = { input_text: text };
    } else if (item.modality === 'image') {
        const reference = mediaReferenceOf(item);
        if (!reference) {
            throw new TwelveLabsApiError(`Embed item '${item.id}' carries no media reference`, {
                statusCode: 422,
                retryable: false,
                code: 'INVALID_EMBED_ITEM',
            });
        }
        multiInput = {
            media_sources: [{ name: 'image', media_type: 'image', url: await toFetchableUrl(reference) }],
        };
    } else {
        // Video and audio are embeddable synchronously only up to 30 s on 3.5,
        // which no asset in a library satisfies; the routing layer sends them to
        // the task path, and reaching here is a routing bug worth naming.
        throw new TwelveLabsApiError(
            `Synchronous TwelveLabs embedding supports text and image; item '${item.id}' is '${item.modality}'`,
            { statusCode: 422, retryable: false, code: 'SYNC_MODALITY_UNSUPPORTED' },
        );
    }

    const body = await twelveLabsRequest<Record<string, unknown>>({
        credentials: args.credentials,
        method: 'POST',
        path: '/embed-v2',
        body: {
            input_type: 'multi_input',
            model_name: args.providerModelId,
            multi_input: multiInput,
            // Truncate an over-long query rather than failing the search on it.
            auto_truncate: true,
        },
        operation: 'TwelveLabs embed',
    });

    const data = Array.isArray(body.data) ? body.data : [];
    const first = data[0] as { embedding?: unknown } | undefined;
    const vector = Array.isArray(first?.embedding) ? (first!.embedding as number[]) : null;
    if (!vector || vector.length === 0) {
        throw new TwelveLabsApiError('TwelveLabs embed returned no embedding', {
            statusCode: 502,
            retryable: true,
        });
    }
    return { vector, inputTokens: sumTokens(body.usage), raw: body };
}

/**
 * Build the `embed-v2/tasks` body for one media item.
 *
 * Exported so the request shape is testable without a transport.
 *
 * @throws {TwelveLabsApiError} for an option Marengo 3.5 does not accept, named
 *   here rather than left to a provider 400 that names only a JSON path
 */
export async function buildEmbedTaskBody(
    providerModelId: string,
    item: EmbedItem,
    options: TwelveLabsEmbedOptions,
): Promise<Record<string, unknown>> {
    const reference = mediaReferenceOf(item);
    if (!reference) {
        throw new TwelveLabsApiError(`Embed item '${item.id}' carries no media reference`, {
            statusCode: 422,
            retryable: false,
            code: 'INVALID_EMBED_ITEM',
        });
    }
    if (item.modality !== 'video' && item.modality !== 'audio' && item.modality !== 'image') {
        throw new TwelveLabsApiError(
            `TwelveLabs embedding tasks take video, audio or image; item '${item.id}' is '${item.modality}'`,
            { statusCode: 422, retryable: false, code: 'INVALID_EMBED_ITEM' },
        );
    }

    const input: Record<string, unknown> = {
        media_source: { url: await toFetchableUrl(reference) },
    };

    if (item.modality === 'image') {
        // Images take exactly one value per option on 3.5; anything else is a 400.
        return { input_type: 'image', model_name: providerModelId, image: input };
    }

    const families = options.embeddingOptions?.length ? options.embeddingOptions : undefined;
    if (families) {
        const unsupported = families.filter((family) => !MARENGO_35_FAMILIES.has(family));
        if (unsupported.length) {
            throw new TwelveLabsApiError(
                `Marengo 3.5 embeds families [visual, audio]; [${unsupported.join(', ')}] is not available ` +
                    '(transcription is Marengo 3.0 only — on 3.5 speech is part of the audio family)',
                { statusCode: 422, retryable: false, code: 'EMBED_OPTION_UNSUPPORTED' },
            );
        }
        // Audio input has exactly one family. Narrowing a video-shaped list is
        // what a template reused across modalities needs; a list with nothing left
        // (`[visual]` on audio) would reach TwelveLabs as `embedding_option: []`
        // and fail as a schema error naming no field, so it is refused here by name.
        const effective = item.modality === 'audio' ? families.filter((f) => f === 'audio') : families;
        if (effective.length === 0) {
            throw new TwelveLabsApiError(
                `Audio item '${item.id}' requested families [${families.join(', ')}]; audio embeds only the 'audio' family`,
                { statusCode: 422, retryable: false, code: 'EMBED_OPTION_UNSUPPORTED' },
            );
        }
        input.embedding_option = effective;
    }

    if (options.embeddingScopes?.length) {
        input.embedding_scope = options.embeddingScopes.map((scope) => (scope === 'asset' ? 'asset' : 'clip'));
    } else {
        // The platform default is ["clip", "asset"]. Clip only is what every
        // shipped template indexes; an asset vector nobody routes would fail the
        // store step's `onUnmapped: fail`.
        input.embedding_scope = ['clip'];
    }

    if (options.fused) {
        throw new TwelveLabsApiError(
            'Fused embeddings on Marengo 3.5 require time-based metadata, which this service does not send yet',
            { statusCode: 422, retryable: false, code: 'EMBED_OPTION_UNSUPPORTED' },
        );
    }

    if (options.segmentation) {
        const { method, minDurationSec, durationSec } = options.segmentation;
        input.segmentation = {
            temporal:
                method === 'fixed'
                    ? { strategy: 'fixed', fixed: { duration_sec: durationSec ?? 6 } }
                    : { strategy: 'dynamic', dynamic: { min_duration_sec: minDurationSec ?? 2 } },
        };
    }

    return {
        input_type: item.modality,
        model_name: providerModelId,
        [item.modality]: input,
    };
}

/** Submit one media item as an async embedding task. */
export async function createTwelveLabsEmbedTask(args: {
    credentials: ProviderCredentials | undefined;
    providerModelId: string;
    item: EmbedItem;
    options: TwelveLabsEmbedOptions;
    idempotencyKey?: string;
}): Promise<{ taskId: string }> {
    const body = await buildEmbedTaskBody(args.providerModelId, args.item, args.options);
    const response = await twelveLabsRequest<{ _id?: string; task_id?: string }>({
        credentials: args.credentials,
        method: 'POST',
        path: '/embed-v2/tasks',
        body,
        idempotencyKey: args.idempotencyKey,
        operation: 'TwelveLabs embed task submit',
    });
    const taskId = response._id ?? response.task_id;
    if (!taskId) {
        throw new TwelveLabsApiError('TwelveLabs accepted the embedding task but returned no id', {
            statusCode: 502,
            retryable: true,
        });
    }
    return { taskId };
}

/** Read an async embedding task. */
export async function getTwelveLabsEmbedTask(args: {
    credentials: ProviderCredentials | undefined;
    taskId: string;
}): Promise<TwelveLabsEmbedTaskState> {
    const body = await twelveLabsRequest<Record<string, unknown>>({
        credentials: args.credentials,
        method: 'GET',
        path: `/embed-v2/tasks/${encodeURIComponent(args.taskId)}`,
        operation: 'TwelveLabs embed task status',
    });
    const status = body.status === 'ready' ? 'ready' : body.status === 'failed' ? 'failed' : 'processing';
    const error = body.error as { message?: unknown } | undefined;
    return {
        status,
        body,
        ...(status === 'failed'
            ? { failureMessage: typeof error?.message === 'string' ? error.message : 'no reason reported' }
            : {}),
    };
}

/** Total input tokens a finished task reported, when it did. */
export function taskInputTokens(body: Record<string, unknown>): number | undefined {
    return sumTokens(body.usage);
}
