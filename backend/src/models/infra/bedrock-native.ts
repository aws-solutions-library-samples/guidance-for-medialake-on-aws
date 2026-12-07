/**
 * Native Bedrock `InvokeModel` adapters for families the Vercel AI SDK cannot express.
 *
 * The AI SDK speaks two Bedrock dialects: chat completions and Titan-shaped
 * embeddings. Bedrock actually fronts many more. Each function here sends the
 * body that family's schema actually requires — every shape below was probed
 * against live Bedrock in us-east-1 before being encoded (see
 * `domain/bedrock-families.ts` for the decision table).
 *
 * All calls go through the model's resolved invocation id
 * (`toBedrockInvocationId`), so inference-profile-only models get their
 * regional `us.`/`eu.`/`apac.` prefix automatically.
 *
 */

import {
    BedrockRuntimeClient,
    InvokeModelCommand,
} from '@aws-sdk/client-bedrock-runtime';
import { Logger } from '@aws-lambda-powertools/logger';
import {
    nativeEmbedFamily,
    stabilityEditSpec,
    type StabilityEditSpec,
} from '../domain/bedrock-families.js';
import type { ResolvedModel } from '../domain/models.js';
import { toBedrockInvocationId } from './provider-adapters.js';
import { SafeFetchError, safeFetch } from './safe-fetch.js';

const logger = new Logger({ serviceName: 'models-bedrock-native' });

/** Bedrock caps an InvokeModel body at 25 MB; stay well under it after base64. */
const MAX_IMAGE_BYTES = 4 * 1024 * 1024;

/**
 * Budget for a single native invocation.
 *
 * API Gateway hard-caps a REST integration at 29 seconds. Slow Stability
 * operations (conservative/creative upscale, outpaint, style transfer) can
 * exceed that, and when they did the caller got a bare `504` with no verdict —
 * indistinguishable from a broken model. Aborting first keeps the answer ours.
 */
const NATIVE_TIMEOUT_MS = 24_000;

/**
 * One client per region, not one globally.
 *
 * `getClient` is called with the region of the model being invoked, and models
 * are spread across regions. A single cached client would keep whichever region
 * happened to be invoked first for the life of the container, so every later
 * model in a different region would be sent to the wrong endpoint and come back
 * as a spurious "model not found".
 */
const _clients = new Map<string, BedrockRuntimeClient>();

function getClient(region: string): BedrockRuntimeClient {
    const resolved = region || process.env.AWS_REGION || 'us-east-1';
    let client = _clients.get(resolved);
    if (!client) {
        client = new BedrockRuntimeClient({ region: resolved });
        _clients.set(resolved, client);
    }
    return client;
}

/** Reset the per-region client cache (for testing). @internal */
export function _resetBedrockNativeClient(): void {
    _clients.clear();
}

/** Invoke a Bedrock model with a raw JSON body and parse the JSON response. */
async function invokeJson(
    model: ResolvedModel,
    body: unknown,
): Promise<Record<string, unknown>> {
    const response = await getClient(model.region).send(
        new InvokeModelCommand({
            modelId: toBedrockInvocationId(model),
            body: new TextEncoder().encode(JSON.stringify(body)),
            contentType: 'application/json',
            accept: 'application/json',
        }),
        { abortSignal: AbortSignal.timeout(NATIVE_TIMEOUT_MS) },
    );
    return JSON.parse(new TextDecoder().decode(response.body)) as Record<string, unknown>;
}

// ─── Embeddings ───────────────────────────────────────────────────────

/** Result of a native embedding call. */
export interface NativeEmbedResult {
    /** Vector dimensionality (0 when the provider returned no vector). */
    dimensions: number;
    /**
     * The embedding vector itself, when the provider returned one.
     *
     * The `/test` route only needs `dimensions` (it is proving connectivity, not
     * producing a usable vector), so this stays optional. The sync `/embed`
     * production path needs the vector, and reading it here, where each
     * family's response shape is already parsed, keeps the
     * per-provider JSON knowledge in one place instead of duplicating it at the
     * route.
     */
    vector?: number[];
}

/** Narrow an unknown to a `number[]`, or null when it is not a numeric array. */
function asNumberVector(value: unknown): number[] | null {
    if (!Array.isArray(value) || value.length === 0) return null;
    return value.every((n) => typeof n === 'number') ? (value as number[]) : null;
}

/** Package a parsed vector (or its absence) as a {@link NativeEmbedResult}. */
function embedResult(vector: number[] | null): NativeEmbedResult {
    return vector ? { vector, dimensions: vector.length } : { dimensions: 0 };
}

/**
 * Generate a single text embedding using the model family's native schema.
 *
 * Returns the vector (and its dimensionality) — the `/test` route reads only
 * `dimensions`, the sync `/embed` path reads `vector`.
 *
 * - **Cohere** (`cohere.embed-*`): `{ texts, input_type }`. v3 returns a bare
 *   `embeddings` array; v4 returns `embeddings.float`, so both are handled.
 * - **Nova multimodal**: `{ taskType, singleEmbeddingParams }` with a REQUIRED
 *   `embeddingPurpose` — omitting it is a hard schema error.
 * - **Marengo** (TwelveLabs on Bedrock): `{ inputType: 'text', text: { inputText } }`
 *   for 3.x, flat `{ inputType: 'text', inputText }` for 2.x.
 */
export async function nativeEmbedText(
    model: ResolvedModel,
    text: string,
): Promise<NativeEmbedResult> {
    const family = nativeEmbedFamily(model.providerModelId);

    if (family === 'cohere') {
        const payload = await invokeJson(model, {
            texts: [text],
            input_type: 'search_document',
        });
        const embeddings = payload.embeddings;
        if (Array.isArray(embeddings)) {
            return embedResult(asNumberVector(embeddings[0]));
        }
        // v4 groups vectors by output dtype (`float`, `int8`, …).
        if (embeddings && typeof embeddings === 'object') {
            const byType = embeddings as Record<string, unknown>;
            const floats = byType.float ?? Object.values(byType)[0];
            const first = Array.isArray(floats) ? floats[0] : undefined;
            return embedResult(asNumberVector(first));
        }
        return { dimensions: 0 };
    }

    if (family === 'nova-multimodal') {
        const payload = await invokeJson(model, {
            taskType: 'SINGLE_EMBEDDING',
            singleEmbeddingParams: {
                embeddingPurpose: 'GENERIC_INDEX',
                text: { truncationMode: 'END', value: text },
            },
        });
        const embeddings = payload.embeddings as Array<{ embedding?: unknown[] }> | undefined;
        return embedResult(asNumberVector(embeddings?.[0]?.embedding));
    }

    if (family === 'marengo') {
        // The two Marengo generations do NOT share a request shape: 2.x takes a
        // flat `inputText`, 3.x nests it under a per-modality object. Sending
        // 3.x's body to 2.x is a hard schema error, so the generation is read
        // off the model id.
        const isV2 = /marengo-embed-2/i.test(model.providerModelId);
        const payload = await invokeJson(
            model,
            isV2
                ? { inputType: 'text', inputText: text }
                : { inputType: 'text', text: { inputText: text } },
        );
        const data = (payload.data ?? payload.embeddings) as
            | Array<{ embedding?: unknown[] }>
            | undefined;
        return embedResult(asNumberVector(data?.[0]?.embedding));
    }

    throw new Error(
        `No native embedding schema for '${model.providerModelId}' — use the AI SDK embedding path`,
    );
}

// ─── Rerank ───────────────────────────────────────────────────────────

/** Result of a native rerank call. */
export interface NativeRerankResult {
    /** Number of ranked results returned. */
    resultCount: number;
    /** Relevance score of the top result, when reported. */
    topScore: number | null;
}

/**
 * Rerank documents against a query (Cohere rerank on Bedrock).
 *
 * `api_version: 2` is required — v1 bodies are rejected.
 */
export async function nativeRerank(
    model: ResolvedModel,
    query: string,
    documents: string[],
): Promise<NativeRerankResult> {
    const payload = await invokeJson(model, {
        query,
        documents,
        top_n: Math.min(documents.length, 3),
        api_version: 2,
    });
    const results = payload.results as Array<{ relevance_score?: number }> | undefined;
    return {
        resultCount: Array.isArray(results) ? results.length : 0,
        topScore: results?.[0]?.relevance_score ?? null,
    };
}

/**
 * One document's relevance to the query, keyed by its position in the request.
 *
 * The INDEX is carried, not implied by position in this array: Cohere's rerank API returns
 * results SORTED BY SCORE, so a caller reading the response positionally would assign the top
 * score to whatever document it happened to send first. Every provider in this family returns
 * an index for exactly that reason, and dropping it here would put the bug one layer down.
 */
export interface RerankedDocument {
    /** Position in the `documents` array that was sent. */
    index: number;
    /** Relevance to the query. Higher is more relevant; the scale is provider-defined. */
    relevanceScore: number;
}

/**
 * Score every document against the query (Cohere rerank on Bedrock).
 *
 * `top_n` is the FULL document count, unlike {@link nativeRerank}'s three. That function
 * validates that a model answers at all; this one is the production path, and a caller
 * reordering a result window needs a score for every row it sent — a truncated response leaves
 * the remainder unscored, and an unscored row cannot be placed except by leaving it where it
 * was. Asking for three and reordering a hundred would silently rerank the first three and
 * report having reranked all of them.
 *
 * `api_version: 2` is required; v1 bodies are rejected.
 */
export async function nativeRerankAll(
    model: ResolvedModel,
    query: string,
    documents: string[],
): Promise<RerankedDocument[]> {
    if (documents.length === 0) return [];

    const payload = await invokeJson(model, {
        query,
        documents,
        top_n: documents.length,
        api_version: 2,
    });
    const results = payload.results as
        | Array<{ index?: number; relevance_score?: number }>
        | undefined;
    if (!Array.isArray(results)) return [];

    const scored: RerankedDocument[] = [];
    results.forEach((result, position) => {
        const index = typeof result.index === 'number' ? result.index : position;
        const score = result.relevance_score;
        // A result naming a document outside the request is DROPPED, not clamped: clamping
        // attributes one document's score to another, and a wrong score is worse than a
        // missing one — a missing score leaves the row in the order it already had.
        if (typeof score !== 'number' || index < 0 || index >= documents.length) return;
        scored.push({ index, relevanceScore: score });
    });
    return scored;
}

// ─── Image editing (Stability image-to-image) ─────────────────────────

/** Result of a native image-edit call. */
export interface NativeImageEditResult {
    /** Whether the model returned at least one image. */
    imageGenerated: boolean;
    /** Provider finish reason for the first image, when reported. */
    finishReason: string | null;
    /** The edited image, base64-encoded, when one was returned. */
    imageBase64: string | null;
}

/**
 * Hosts the media plane can legitimately hand us.
 *
 * `media.url` arrives in the request body, and the caller controls it. Left
 * unchecked, `fetch` here is an outbound-request primitive pointed wherever the
 * caller likes — the instance metadata endpoint, or anything else reachable from
 * this Lambda's network. Only two producers exist (see the module docs on
 * test-model): an S3 presign, or the CloudFront media domain.
 *
 * Matched as patterns rather than a bare `.amazonaws.com` suffix, which would
 * admit every AWS service endpoint in the account, not just object storage.
 */
const ALLOWED_MEDIA_HOST_PATTERNS = [
    // Virtual-hosted S3: bucket.s3.amazonaws.com, bucket.s3.us-east-1.amazonaws.com
    /^[a-z0-9][a-z0-9.-]*\.s3(\.[a-z0-9-]+)?\.amazonaws\.com$/,
    // Path-style S3: s3.amazonaws.com, s3.us-east-1.amazonaws.com
    /^s3(\.[a-z0-9-]+)?\.amazonaws\.com$/,
    // CloudFront distribution domain
    /^[a-z0-9-]+\.cloudfront\.net$/,
];

/**
 * Reject a media URL this service should never fetch.
 *
 * @throws when the URL is unparseable, not https, or off the allowlist.
 */
export function assertFetchableMediaUrl(url: string): URL {
    let parsed: URL;
    try {
        parsed = new URL(url);
    } catch {
        throw new Error('The referenced image URL is not a valid URL');
    }
    // https only: plain http would permit the link-local metadata address, and
    // non-HTTP schemes (file:, gopher:) are not media at all.
    if (parsed.protocol !== 'https:') {
        throw new Error('The referenced image URL must use https');
    }
    const host = parsed.hostname.toLowerCase();
    const configured = process.env.MEDIA_DOMAIN?.toLowerCase();
    const allowed =
        ALLOWED_MEDIA_HOST_PATTERNS.some((pattern) => pattern.test(host)) ||
        (configured !== undefined && configured !== '' && host === configured);
    if (!allowed) {
        throw new Error('The referenced image URL is not a recognised media location');
    }
    return parsed;
}

/**
 * Read a response body, aborting as soon as it exceeds the cap.
 *
 * Streamed rather than buffered with `arrayBuffer()`: `content-length` is a
 * claim, and it can be absent or understated, so buffering first would let an
 * oversized body into memory before the check that is supposed to prevent it.
 */
async function readBounded(response: Response, limit: number): Promise<Uint8Array> {
    if (!response.body) return new Uint8Array(0);
    const reader = response.body.getReader();
    const chunks: Uint8Array[] = [];
    let total = 0;
    try {
        for (;;) {
            const { done, value } = await reader.read();
            if (done) break;
            total += value.byteLength;
            if (total > limit) {
                throw new Error(
                    `The referenced image exceeds the ${limit / 1024 / 1024} MB the test accepts`,
                );
            }
            chunks.push(value);
        }
    } finally {
        await reader.cancel().catch(() => undefined);
    }
    const bytes = new Uint8Array(total);
    let offset = 0;
    for (const chunk of chunks) {
        bytes.set(chunk, offset);
        offset += chunk.byteLength;
    }
    return bytes;
}

/**
 * Reject a response that plainly is not image bytes.
 *
 * Permissive about generic binary types on purpose: S3 serves objects uploaded
 * without an explicit ContentType as `binary/octet-stream`, and those are
 * legitimate assets. What this does catch is a response that announces itself as
 * something else entirely — the HTML or JSON an internal endpoint would return —
 * which is both a wasted Bedrock call and a signal the URL was never an image.
 *
 * @throws when the declared type is neither an image nor generic binary.
 */
function assertImageContentType(contentType: string | null): void {
    if (!contentType) return; // absent: S3 sometimes omits it
    const type = contentType.split(';')[0].trim().toLowerCase();
    const acceptable =
        type.startsWith('image/') ||
        type === 'application/octet-stream' ||
        type === 'binary/octet-stream';
    if (!acceptable) {
        throw new Error(`The referenced URL returned ${type}, not an image`);
    }
}

/**
 * Fetch an image URL and return raw bytes, bounded so a large asset cannot
 * blow the Bedrock request limit (or the Lambda's memory) mid-test.
 *
 * @throws when the URL is disallowed, unreachable, not an image, or oversized.
 */
export async function fetchImageBytes(url: string): Promise<Uint8Array> {
    assertFetchableMediaUrl(url);
    const configured = process.env.MEDIA_DOMAIN?.toLowerCase();
    let fetched;
    try {
        // Through the shared safe fetch, so the allowlisted host must also resolve
        // to public addresses only and the connection is pinned to the one checked.
        fetched = await safeFetch(url, {
            allowedHosts: [...ALLOWED_MEDIA_HOST_PATTERNS, ...(configured ? [configured] : [])],
            // Without a deadline a slow or hanging host holds the Lambda until the
            // platform kills it, which surfaces as a timeout with no verdict.
            timeoutMs: NATIVE_TIMEOUT_MS,
            // Redirects are NOT followed: an allowlisted host could 302 to an
            // internal address, and the allowlist would only ever have checked the
            // first hop.
            maxRedirects: 0,
        });
    } catch (error) {
        if (!(error instanceof SafeFetchError)) throw error;
        if (error.code === 'TOO_MANY_REDIRECTS') {
            throw new Error('The referenced image URL redirects, which is not allowed');
        }
        if (error.code === 'HOST_NOT_ALLOWED' || error.code === 'ADDRESS_NOT_ALLOWED') {
            throw new Error('The referenced image URL is not a recognised media location');
        }
        throw new Error(`Could not fetch the referenced image (${error.message})`);
    }
    const { response } = fetched;
    if (!response.ok) {
        await response.body?.cancel().catch(() => undefined);
        throw new Error(`Could not fetch the referenced image (HTTP ${response.status})`);
    }
    const declared = Number(response.headers.get('content-length') ?? '0');
    if (declared > MAX_IMAGE_BYTES) {
        await response.body?.cancel().catch(() => undefined);
        throw new Error(
            `The referenced image is ${Math.round(declared / 1024 / 1024)} MB; the test accepts up to ${MAX_IMAGE_BYTES / 1024 / 1024} MB`,
        );
    }
    assertImageContentType(response.headers.get('content-type'));
    return readBounded(response, MAX_IMAGE_BYTES);
}

/** Base64-encode bytes without pulling in a dependency. */
function toBase64(bytes: Uint8Array): string {
    return Buffer.from(bytes).toString('base64');
}

/**
 * Run a Stability image-to-image operation against an existing image.
 *
 * The per-operation shape comes from {@link stabilityEditSpec}: which field
 * carries the image, whether a prompt is permitted at all (three ops reject
 * one), whether a mask is required, and any operation-specific extras.
 *
 * `companions` supplies the second image the two-image operations need. When it
 * is omitted the source image stands in, which is enough to prove an endpoint
 * accepts a call but is not a meaningful edit: masking with the source selects
 * the whole frame, and a style transfer from an image to itself is a no-op.
 * Callers doing real work pass the real thing; `allowSelfCompanion` must be set
 * to opt into the stand-in, so a production path cannot get it by default.
 */
export async function nativeImageEdit(
    model: ResolvedModel,
    imageBytes: Uint8Array,
    prompt: string,
    companions?: {
        maskBytes?: Uint8Array;
        styleImageBytes?: Uint8Array;
        allowSelfCompanion?: boolean;
    },
): Promise<NativeImageEditResult> {
    const spec: StabilityEditSpec | null = stabilityEditSpec(model.providerModelId);
    if (!spec) {
        throw new Error(`'${model.providerModelId}' is not a known image-editing operation`);
    }

    const imageB64 = toBase64(imageBytes);
    const body: Record<string, unknown> = {
        [spec.imageField]: imageB64,
        output_format: 'png',
        ...(spec.extra ?? {}),
    };
    if (spec.acceptsPrompt) body.prompt = prompt;

    if (spec.requiresMask) {
        if (companions?.maskBytes) {
            body.mask = toBase64(companions.maskBytes);
        } else if (companions?.allowSelfCompanion) {
            body.mask = imageB64;
        } else {
            throw new Error(
                `'${model.providerModelId}' requires a mask image; supply one rather than editing the whole frame`,
            );
        }
    }

    if (spec.imageField === 'init_image') {
        if (companions?.styleImageBytes) {
            body.style_image = toBase64(companions.styleImageBytes);
        } else if (companions?.allowSelfCompanion) {
            body.style_image = imageB64;
        } else {
            throw new Error(
                `'${model.providerModelId}' requires a style image in addition to the source image`,
            );
        }
    }

    const payload = await invokeJson(model, body);
    const images = payload.images as unknown[] | undefined;
    const finishReasons = payload.finish_reasons as Array<string | null> | undefined;

    logger.debug('Stability image edit completed', {
        modelId: model.providerModelId,
        images: images?.length ?? 0,
    });

    const first = Array.isArray(images) ? images[0] : undefined;

    return {
        imageGenerated: Array.isArray(images) && images.length > 0,
        finishReason: finishReasons?.[0] ?? null,
        imageBase64: typeof first === 'string' ? first : null,
    };
}
