/**
 * fal.ai media-generation adapter — image, audio and video, via fal's own API.
 *
 * Why this exists separately from `provider-adapters.ts`: that module maps a
 * resolved model onto a Vercel AI SDK `LanguageModelV1`, and for fal it points at
 * `https://fal.run/fal-ai/any-llm/openai/v1` — fal's **LLM-only**
 * OpenAI-compatibility shim. None of fal's ~1,400 media endpoints live there.
 * `fal-ai/flux/schnell`, `fal-ai/ace-step` and `fal-ai/kling-video/...` are each
 * their own endpoint at `https://fal.run/{endpoint_id}`, taking a per-endpoint
 * JSON body and returning a per-endpoint JSON shape. Routing them through the
 * OpenAI shim returns `Not Found`, which reads like a bad model id rather than
 * the wrong transport — observed live against a test deployment for both `chat` and
 * `image-generate` modes.
 *
 * This is the same reasoning, and the same shape, as
 * `transcription-adapters.ts`: fal is not OpenAI-compatible, it authenticates
 * with `Authorization: Key <id>:<secret>`, and each endpoint owns its schema.
 *
 * Normalization is the point. Every endpoint is folded into
 * {@link MediaGenerationResult} so callers — the sync `/invoke` path and the
 * async job worker — never branch on which fal endpoint produced the bytes, and
 * adding an endpoint family changes nothing downstream.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import type { ProviderCredentials, ResolvedModel } from '../domain/models.js';
import { SafeFetchError, injectedTransport, safeDownload, type HostRule } from './safe-fetch.js';
import {
    PROVIDER_ARTIFACT_MAX_BYTES,
    PROVIDER_ARTIFACT_TIMEOUT_MS,
    artifactHostsFor,
} from './provider-artifact-hosts.js';

const logger = new Logger({ serviceName: 'models-fal-media' });

/** fal's synchronous invocation host. Same constant as the transcription path. */
const FAL_SYNC_BASE = 'https://fal.run';

/** Injectable for tests. */
let fetchFn: typeof globalThis.fetch = globalThis.fetch;

/** Visible for testing — inject a mock fetch. */
export function _setFetchFn(fn: typeof globalThis.fetch): void {
    fetchFn = fn;
}

/** Reset to the real fetch. */
export function _resetFetchFn(): void {
    fetchFn = globalThis.fetch;
}

// ─── Errors ───────────────────────────────────────────────────────────

/** A fal media call failed. `retryable` drives the caller's retry policy. */
export class MediaGenerationError extends Error {
    readonly statusCode: number | undefined;
    readonly retryable: boolean;
    /**
     * The provider is at a rate or concurrency limit. Nothing was started, so the job
     * should wait and try again rather than fail: a queued job parks for
     * `retryAfterSeconds` (or its backoff) instead of burning its retry budget.
     */
    readonly throttled: boolean;
    readonly retryAfterSeconds: number | undefined;

    constructor(
        message: string,
        opts: {
            statusCode?: number;
            retryable?: boolean;
            throttled?: boolean;
            retryAfterSeconds?: number;
        } = {},
    ) {
        super(message);
        this.name = 'MediaGenerationError';
        this.statusCode = opts.statusCode;
        this.throttled = opts.throttled ?? false;
        this.retryable = opts.retryable ?? this.throttled;
        this.retryAfterSeconds = opts.retryAfterSeconds;
    }
}

/** `Retry-After` in seconds (delta form only), or `undefined`. */
export function retryAfterSeconds(response: Response): number | undefined {
    const raw = response.headers.get('retry-after');
    const seconds = raw === null ? Number.NaN : Number(raw);
    return Number.isFinite(seconds) && seconds >= 0 ? Math.min(seconds, 3600) : undefined;
}

/**
 * Decide whether a fal failure is worth retrying.
 *
 * Deliberately identical to the transcription adapter's rule, including the
 * account-lock 403: that lock state propagates unevenly across fal hosts, so a
 * hard failure here would abort a job over a condition that clears seconds later.
 */
function isRetryableFalFailure(status: number, body: string): boolean {
    if (status >= 500 || status === 429) return true;
    return status === 403 && /user is locked/i.test(body);
}

// ─── Normalized result ────────────────────────────────────────────────

/** What kind of media an endpoint produced. */
export type GeneratedMediaKind = 'image' | 'audio' | 'video';

/** One generated artifact, however the endpoint chose to describe it. */
export interface GeneratedMediaItem {
    /** Where fal published the bytes. fal returns hosted URLs, not base64. */
    url: string;
    contentType: string | null;
    width: number | null;
    height: number | null;
    durationSeconds: number | null;
    /** Bytes, when the endpoint reports it (`file_size`). */
    sizeBytes: number | null;
}

export interface MediaGenerationResult {
    kind: GeneratedMediaKind;
    items: GeneratedMediaItem[];
    /**
     * The endpoint's own response, minus the media payloads.
     *
     * Kept because fal returns provenance a caller may need to record (`seed`,
     * `timings`, `has_nsfw_concepts`) and dropping it would make a generation
     * unreproducible.
     */
    metadata: Record<string, unknown>;
    /**
     * Artifact hosts admitted for this result beyond the provider allowlist. Set
     * only when the operator configured a custom fal endpoint (a proxy), whose own
     * host may then serve the artifacts it rewrites.
     */
    extraArtifactHosts?: readonly HostRule[];
}

// ─── Input ────────────────────────────────────────────────────────────

export interface FalMediaInput {
    kind: GeneratedMediaKind;
    /** Text prompt. Absent for pure transforms such as background removal. */
    prompt?: string;
    /**
     * Source image for image-to-image and image-to-video.
     *
     * Either an HTTPS URL fal can fetch, or a `data:` URI. Callers holding raw
     * bytes should use {@link toDataUri} — fal accepts data URIs on every
     * `image_url` field, which keeps a private asset off the public internet
     * instead of requiring a presigned URL.
     */
    imageUrl?: string;
    /** Output size for image endpoints, `WxH`. */
    size?: string;
    /** Requested duration for audio/video endpoints, seconds. */
    durationSeconds?: number;
    /** Diffusion steps, where the endpoint prices or accepts them. */
    steps?: number;
    /**
     * Extra endpoint-specific fields, merged last.
     *
     * fal has ~1,400 endpoints with divergent schemas; an allowlist here would
     * make every new endpoint a code change. Callers that know their endpoint can
     * pass its own fields, and the shared fields above stay honest defaults.
     */
    extra?: Record<string, unknown>;
}

/** Wrap raw bytes as a `data:` URI for fal's `image_url` fields. */
export function toDataUri(bytes: Uint8Array | Buffer, contentType = 'image/png'): string {
    const b64 = Buffer.from(bytes).toString('base64');
    return `data:${contentType};base64,${b64}`;
}

// ─── Request bodies ───────────────────────────────────────────────────

/**
 * Build the request body for one fal endpoint.
 *
 * Only the fields fal's families actually share are set, and each is omitted
 * when the caller did not ask for it — an endpoint that does not know a field
 * ignores it, but sending `image_size` to an audio endpoint as a null is how a
 * 422 gets produced for no reason.
 */
export function buildFalMediaBody(input: FalMediaInput): Record<string, unknown> {
    const body: Record<string, unknown> = {};

    if (input.prompt) body.prompt = input.prompt;
    if (input.imageUrl) body.image_url = input.imageUrl;

    // Speech endpoints name the prompt `text`, music and sound-effect endpoints
    // name it `prompt`, and nothing in the model id reliably says which. Sending
    // both means a caller does not have to know: fal reports a MISSING required
    // field rather than rejecting an unrecognised one, so the unused name is
    // ignored. Verified against elevenlabs TTS (needs `text`) and minimax-music
    // (needs `prompt`) — both succeed with both present.
    //
    // Without this every text-to-speech endpoint failed with
    // `{"type":"missing","loc":["body","text"]}` unless the caller happened to
    // repeat itself through `options`.
    if (input.kind === 'audio' && input.prompt) body.text = input.prompt;

    if (input.kind === 'image' && input.size) {
        const parsed = parseSize(input.size);
        if (parsed) body.image_size = { width: parsed.width, height: parsed.height };
    }

    if (typeof input.steps === 'number' && input.steps > 0) {
        body.num_inference_steps = input.steps;
    }

    if (typeof input.durationSeconds === 'number' && input.durationSeconds > 0) {
        // fal is not consistent here: the video families take `duration` (and
        // several accept only a string enum such as "5"), while the audio
        // families take `duration` in seconds as a number. Sending the number is
        // right for both; endpoints wanting the enum coerce it.
        body.duration = input.durationSeconds;
    }

    return { ...body, ...(input.extra ?? {}) };
}

/** `"512x512"` → `{width, height}`; null when unparseable. */
export function parseSize(size: string): { width: number; height: number } | null {
    const m = /^(\d+)\s*[x×]\s*(\d+)$/.exec(size.trim());
    if (!m) return null;
    const width = Number(m[1]);
    const height = Number(m[2]);
    if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) {
        return null;
    }
    return { width, height };
}

// ─── Response normalization ───────────────────────────────────────────

function asRecord(value: unknown): Record<string, unknown> | null {
    return value && typeof value === 'object' && !Array.isArray(value)
        ? (value as Record<string, unknown>)
        : null;
}

function num(value: unknown): number | null {
    return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function str(value: unknown): string | null {
    return typeof value === 'string' && value.length > 0 ? value : null;
}

/** Read one fal file object (`{url, content_type, width, height, ...}`). */
function toItem(file: Record<string, unknown>): GeneratedMediaItem | null {
    const url = str(file.url);
    if (!url) return null;
    return {
        url,
        contentType: str(file.content_type) ?? str(file.contentType),
        width: num(file.width),
        height: num(file.height),
        durationSeconds: num(file.duration) ?? num(file.duration_seconds),
        sizeBytes: num(file.file_size) ?? num(file.fileSize),
    };
}

/**
 * Fold a fal response into {@link MediaGenerationResult}.
 *
 * The families disagree about where the media sits and it is not inferable from
 * the endpoint id, so every observed shape is read rather than assumed:
 * `{images: [...]}` (FLUX and the image editors), `{image: {...}}` (single-output
 * editors such as the background removers), `{audio: {...}}` / `{audio_url: ...}`
 * (ACE-Step, the TTS families), `{video: {...}}` / `{video_url: ...}` (Kling and
 * the rest of the video families).
 *
 * A response whose media cannot be located raises rather than returning an empty
 * success — a job that reports `done` with nothing attached is the failure mode
 * that costs money and looks fine.
 */
export function normalizeFalMedia(
    kind: GeneratedMediaKind,
    payload: Record<string, unknown>,
): MediaGenerationResult {
    const items: GeneratedMediaItem[] = [];

    const collections: unknown[] = [payload.images, payload.audios, payload.videos, payload.files];
    for (const collection of collections) {
        if (Array.isArray(collection)) {
            for (const entry of collection) {
                const rec = asRecord(entry);
                const item = rec ? toItem(rec) : null;
                if (item) items.push(item);
            }
        }
    }

    for (const key of ['image', 'audio', 'video', 'file'] as const) {
        const rec = asRecord(payload[key]);
        if (rec) {
            const item = toItem(rec);
            if (item) items.push(item);
        }
    }

    // Bare-URL variants (`audio_url`, `video_url`, `image_url`).
    for (const key of ['image_url', 'audio_url', 'video_url'] as const) {
        const url = str(payload[key]);
        if (url) {
            items.push({
                url,
                contentType: null,
                width: null,
                height: null,
                durationSeconds: null,
                sizeBytes: null,
            });
        }
    }

    if (items.length === 0) {
        throw new MediaGenerationError(
            `fal response carried no ${kind} output (keys: ${Object.keys(payload).join(', ')})`,
        );
    }

    const {
        images: _images,
        audios: _audios,
        videos: _videos,
        files: _files,
        image: _image,
        audio: _audio,
        video: _video,
        file: _file,
        image_url: _imageUrl,
        audio_url: _audioUrl,
        video_url: _videoUrl,
        ...metadata
    } = payload;

    return { kind, items, metadata };
}

// ─── Invocation ───────────────────────────────────────────────────────

/**
 * Generate media on a fal endpoint.
 *
 * Synchronous against `https://fal.run/{endpoint_id}`: fal holds the connection
 * until the endpoint finishes. That is fine for images (single-digit seconds) and
 * short audio, and is why video generation belongs on the async job path rather
 * than behind an API Gateway integration timeout.
 */
export async function generateFalMedia(
    resolvedModel: ResolvedModel,
    credentials: ProviderCredentials | undefined,
    input: FalMediaInput,
): Promise<MediaGenerationResult> {
    const apiKey = credentials?.apiKey;
    if (!apiKey) {
        throw new MediaGenerationError(
            'fal provider requires an API key from the Integration Service',
            { statusCode: 422 },
        );
    }

    const endpointId = resolvedModel.providerModelId;
    const base = (credentials.endpoint || FAL_SYNC_BASE).replace(/\/+$/, '');
    const url = `${base}/${endpointId}`;
    const body = buildFalMediaBody(input);

    logger.info('Generating media via fal', {
        endpointId,
        kind: input.kind,
        hasPrompt: Boolean(input.prompt),
        // Never the value: an image_url may be a data URI carrying asset bytes.
        hasSourceImage: Boolean(input.imageUrl),
        size: input.size,
        durationSeconds: input.durationSeconds,
    });

    let response: Response;
    try {
        response = await fetchFn(url, {
            method: 'POST',
            // fal authenticates with `Key`, not `Bearer`.
            headers: {
                Authorization: `Key ${apiKey}`,
                'Content-Type': 'application/json',
            },
            body: JSON.stringify(body),
        });
    } catch (err) {
        // Network/DNS/timeout — always worth another attempt.
        throw new MediaGenerationError(`fal request failed: ${String(err)}`, { retryable: true });
    }

    const raw = await response.text();
    if (!response.ok) {
        throw new MediaGenerationError(
            `fal endpoint '${endpointId}' returned ${response.status}: ${raw.slice(0, 300)}`,
            { statusCode: response.status, retryable: isRetryableFalFailure(response.status, raw) },
        );
    }

    let payload: Record<string, unknown>;
    try {
        payload = JSON.parse(raw) as Record<string, unknown>;
    } catch {
        throw new MediaGenerationError(`fal returned non-JSON: ${raw.slice(0, 200)}`);
    }

    const result: MediaGenerationResult = normalizeFalMedia(input.kind, payload);
    // An operator proxy may rewrite artifact URLs onto its own host; admit exactly
    // that host (still subject to the public-address rules), nothing broader.
    if (credentials.endpoint) {
        result.extraArtifactHosts = [new URL(base).hostname];
    }
    logger.info('fal media generation completed', {
        endpointId,
        kind: result.kind,
        itemCount: result.items.length,
    });
    return result;
}

/**
 * Download a provider artifact. fal and Higgsfield publish hosted URLs; Bedrock and
 * Meta hand bytes over inline as a `data:` URI, which is decoded, never fetched.
 *
 * The URL comes from the provider's response, so it is untrusted: it is fetched
 * through `safe-fetch.ts` (https only, public addresses only with the connection
 * pinned, re-validated redirects, one deadline, a byte cap) and only from the hosts
 * the provider is known to serve artifacts from (`provider-artifact-hosts.ts`).
 *
 * @param opts.provider - whose allowlist applies; defaults to `fal`
 * @param opts.allowedHosts - overrides the provider allowlist
 * @param opts.extraHosts - added to the provider allowlist
 * @param opts.maxBytes - defaults to {@link PROVIDER_ARTIFACT_MAX_BYTES}
 */
export async function fetchFalArtifact(
    url: string,
    opts: {
        provider?: string;
        allowedHosts?: readonly HostRule[];
        /** Hosts admitted in addition to the provider allowlist (see {@link MediaGenerationResult.extraArtifactHosts}). */
        extraHosts?: readonly HostRule[];
        maxBytes?: number;
        timeoutMs?: number;
    } = {},
): Promise<{ bytes: Buffer; contentType: string | null }> {
    // A provider that returns bytes inline (Meta Muse Image) hands them over as a
    // data URI; decode rather than "fetch" it.
    const inline = /^data:([^;,]+)?(;base64)?,(.*)$/s.exec(url);
    if (inline) {
        const bytes = inline[2] ? Buffer.from(inline[3], 'base64') : Buffer.from(decodeURIComponent(inline[3]));
        return { bytes, contentType: inline[1] ?? null };
    }
    const provider = opts.provider ?? 'fal';
    try {
        const downloaded = await safeDownload(url, {
            allowedHosts: opts.allowedHosts ?? [...artifactHostsFor(provider), ...(opts.extraHosts ?? [])],
            maxBytes: opts.maxBytes ?? PROVIDER_ARTIFACT_MAX_BYTES,
            timeoutMs: opts.timeoutMs ?? PROVIDER_ARTIFACT_TIMEOUT_MS,
            transport: injectedTransport(fetchFn),
        });
        return { bytes: downloaded.bytes, contentType: downloaded.contentType };
    } catch (err) {
        if (!(err instanceof SafeFetchError)) throw err;
        if (err.code === 'HTTP_STATUS') {
            throw new MediaGenerationError(`${provider} artifact fetch returned ${err.upstreamStatus}`, {
                statusCode: err.upstreamStatus,
                retryable: (err.upstreamStatus ?? 0) >= 500,
            });
        }
        if (err.code === 'HOST_NOT_ALLOWED' || err.code === 'ADDRESS_NOT_ALLOWED') {
            logger.warn('Refused a provider artifact link', { provider, host: err.host, code: err.code });
        }
        // Refusals (scheme, host, address, size) will fail the same way again;
        // timeouts, DNS and transport faults are worth another attempt.
        throw new MediaGenerationError(`fetching ${provider} artifact failed: ${err.message}`, {
            retryable: err.retryable,
        });
    }
}

/**
 * Run an `image-process` (image-to-image) call on fal, answering in the shape the
 * Bedrock path already returns.
 *
 * The response contract matters more than it looks: `mode: 'image-process'` is
 * what the interface agent's image-actions path calls, and it reads
 * `output.raw.images[0]` as **base64**. fal answers with a hosted URL instead, so
 * this fetches the artifact and re-encodes it. Returning fal's URL directly would
 * be cheaper and would silently break every existing caller — and, for a private
 * asset, would hand out a publicly-fetchable link to derived content.
 *
 * Accepts the Bedrock-style payload the agent already sends
 * (`{image: "<base64>", output_format: "png"}`) as well as a fal-native body, so
 * an operator can point a `background-removal` alias at a fal endpoint without
 * the caller changing.
 */
export async function processFalImageEdit(
    resolvedModel: ResolvedModel,
    credentials: ProviderCredentials | undefined,
    rawPayload: unknown,
): Promise<Record<string, unknown>> {
    const payload = coerceImageEditPayload(rawPayload);

    const imageUrl =
        payload.imageUrl ??
        (payload.imageBase64 ? toDataUri(Buffer.from(payload.imageBase64, 'base64')) : undefined);
    if (!imageUrl) {
        throw new MediaGenerationError(
            "image-process on fal requires an input image ('image' base64 or 'image_url')",
            { statusCode: 422 },
        );
    }

    const result = await generateFalMedia(resolvedModel, credentials, {
        kind: 'image',
        imageUrl,
        ...(payload.prompt ? { prompt: payload.prompt } : {}),
        ...(payload.extra ? { extra: payload.extra } : {}),
    });

    const first = result.items[0];
    const artifact = await fetchFalArtifact(first.url, { extraHosts: result.extraArtifactHosts });

    return {
        // The existing contract: base64 under `images`.
        images: [artifact.bytes.toString('base64')],
        ...result.metadata,
        fal: {
            endpointId: resolvedModel.providerModelId,
            contentType: artifact.contentType ?? first.contentType,
            width: first.width,
            height: first.height,
            sizeBytes: artifact.bytes.length,
        },
    };
}

interface CoercedImageEditPayload {
    imageBase64?: string;
    imageUrl?: string;
    prompt?: string;
    extra?: Record<string, unknown>;
}

/**
 * Read an image-process payload without caring which dialect it is written in.
 *
 * The agent sends a JSON **string**; other callers send an object. Both carry the
 * source image as `image` (Bedrock/Stability spelling) or `image_url` (fal's).
 * `output_format` is dropped rather than forwarded: it is Stability's field name
 * and fal endpoints reject unknown keys on some families.
 */
export function coerceImageEditPayload(rawPayload: unknown): CoercedImageEditPayload {
    let obj: Record<string, unknown> = {};
    if (typeof rawPayload === 'string') {
        try {
            const parsed = JSON.parse(rawPayload);
            obj = asRecord(parsed) ?? {};
        } catch {
            throw new MediaGenerationError('image-process payload is not valid JSON', {
                statusCode: 422,
            });
        }
    } else {
        obj = asRecord(rawPayload) ?? {};
    }

    const { image, image_url, imageUrl, prompt, output_format, ...rest } = obj;
    void output_format;

    const out: CoercedImageEditPayload = {};
    const b64 = str(image);
    if (b64) out.imageBase64 = b64;
    const url = str(image_url) ?? str(imageUrl);
    if (url) out.imageUrl = url;
    const p = str(prompt);
    if (p) out.prompt = p;
    if (Object.keys(rest).length > 0) out.extra = rest;
    return out;
}

// ─── Queue (asynchronous) invocation ──────────────────────────────────

/**
 * fal's queue host. Submitting here returns immediately with a request id; the job
 * worker polls `status_url` on later pickups instead of holding one connection open
 * for the whole generation (a video can outlast a Lambda invocation).
 */
export const FAL_QUEUE_BASE = 'https://queue.fal.run';
const FAL_QUEUE_HOST = 'queue.fal.run';

/** A submitted fal queue request — persisted on the job between pickups. */
export interface FalQueueHandle {
    requestId: string;
    statusUrl: string;
    responseUrl: string;
    /** `cancel_url` from the submit response, when fal returned one. */
    cancelUrl?: string | null;
}

export type FalQueuePoll =
    | { state: 'pending'; queueStatus: 'IN_QUEUE' | 'IN_PROGRESS' | 'UNKNOWN' }
    | { state: 'done'; result: MediaGenerationResult };

/**
 * Whether the queue transport applies. Off when an operator pointed the provider at
 * a custom endpoint (a proxy speaks the sync contract, not necessarily the queue's)
 * or set `FAL_QUEUE_MODE=false`.
 */
export function falQueueEnabled(credentials: ProviderCredentials | undefined): boolean {
    if ((process.env.FAL_QUEUE_MODE ?? 'true').toLowerCase() === 'false') return false;
    return !credentials?.endpoint;
}

/**
 * Only ever send the fal key to fal's own queue host.
 *
 * `status_url` / `response_url` come back in fal's response. They are used rather
 * than rebuilt because an endpoint with a sub-path (`fal-ai/flux/dev`) is addressed
 * by its APP id on the queue, which the caller cannot derive — but a URL from a
 * response is still input, and the Authorization header must not follow it anywhere
 * else.
 */
function assertQueueUrl(raw: unknown, what: string): string {
    if (typeof raw !== 'string') {
        throw new MediaGenerationError(`fal queue response has no ${what}`);
    }
    let url: URL;
    try {
        url = new URL(raw);
    } catch {
        throw new MediaGenerationError(`fal queue ${what} is not a URL`);
    }
    if (url.protocol !== 'https:' || url.hostname !== FAL_QUEUE_HOST) {
        throw new MediaGenerationError(`fal queue ${what} is not on ${FAL_QUEUE_HOST}`);
    }
    return url.toString();
}

function keyFrom(credentials: ProviderCredentials | undefined): string {
    const apiKey = credentials?.apiKey;
    if (!apiKey) {
        throw new MediaGenerationError(
            'fal provider requires an API key from the Integration Service',
            { statusCode: 422 },
        );
    }
    return apiKey;
}

async function falQueueFetch(
    url: string,
    apiKey: string,
    init: { method: 'GET' | 'POST'; body?: string },
    what: string,
): Promise<Record<string, unknown>> {
    let response: Response;
    try {
        response = await fetchFn(url, {
            method: init.method,
            headers: {
                Authorization: `Key ${apiKey}`,
                ...(init.body ? { 'Content-Type': 'application/json' } : {}),
            },
            ...(init.body ? { body: init.body } : {}),
        });
    } catch (err) {
        throw new MediaGenerationError(`fal ${what} failed: ${String(err)}`, { retryable: true });
    }
    const raw = await response.text();
    if (!response.ok) {
        throw new MediaGenerationError(
            `fal ${what} returned ${response.status}: ${raw.slice(0, 300)}`,
            {
                statusCode: response.status,
                retryable: isRetryableFalFailure(response.status, raw),
                throttled: response.status === 429,
                retryAfterSeconds: retryAfterSeconds(response),
            },
        );
    }
    try {
        return JSON.parse(raw) as Record<string, unknown>;
    } catch {
        throw new MediaGenerationError(`fal ${what} returned non-JSON: ${raw.slice(0, 200)}`);
    }
}

/**
 * Submit a media generation to fal's queue.
 *
 * @param webhookUrl - optional `fal_webhook`: where fal POSTs the result when done.
 *   It only accelerates — the worker still polls, so a lost webhook costs latency,
 *   never the job.
 */
export async function submitFalMediaRequest(
    resolvedModel: ResolvedModel,
    credentials: ProviderCredentials | undefined,
    input: FalMediaInput,
    webhookUrl?: string | null,
): Promise<FalQueueHandle> {
    const apiKey = keyFrom(credentials);
    const endpointId = resolvedModel.providerModelId;
    const query = webhookUrl ? `?fal_webhook=${encodeURIComponent(webhookUrl)}` : '';
    const url = `${FAL_QUEUE_BASE}/${endpointId}${query}`;
    logger.info('Submitting media generation to the fal queue', {
        endpointId,
        kind: input.kind,
        withWebhook: Boolean(webhookUrl),
    });
    const body = await falQueueFetch(
        url,
        apiKey,
        { method: 'POST', body: JSON.stringify(buildFalMediaBody(input)) },
        `queue submit for '${endpointId}'`,
    );
    const requestId = body.request_id;
    if (typeof requestId !== 'string' || !requestId) {
        throw new MediaGenerationError('fal queue submit returned no request_id');
    }
    return {
        requestId,
        statusUrl: assertQueueUrl(body.status_url, 'status_url'),
        responseUrl: assertQueueUrl(body.response_url, 'response_url'),
        cancelUrl: typeof body.cancel_url === 'string' ? assertQueueUrl(body.cancel_url, 'cancel_url') : null,
    };
}

/**
 * Cancel a queued fal request (`PUT cancel_url`). Best-effort: fal refuses once
 * the request is running, and a cancel that fails must not fail the caller.
 */
export async function cancelFalMediaRequest(
    credentials: ProviderCredentials | undefined,
    handle: FalQueueHandle,
): Promise<void> {
    if (!handle.cancelUrl || !credentials?.apiKey) return;
    try {
        const url = assertQueueUrl(handle.cancelUrl, 'cancel_url');
        const response = await fetchFn(url, {
            method: 'PUT',
            headers: { Authorization: `Key ${credentials.apiKey}` },
        });
        if (!response.ok) {
            logger.info('fal cancel not accepted (likely already running)', {
                requestId: handle.requestId,
                status: response.status,
            });
        }
    } catch (err) {
        logger.info('fal cancel failed; ignoring', { requestId: handle.requestId, error: String(err) });
    }
}

/** Poll a submitted request; fetch and normalize the result once it is COMPLETED. */
export async function pollFalMediaRequest(
    credentials: ProviderCredentials | undefined,
    handle: FalQueueHandle,
    kind: GeneratedMediaKind,
): Promise<FalQueuePoll> {
    const apiKey = keyFrom(credentials);
    const status = await falQueueFetch(
        assertQueueUrl(handle.statusUrl, 'status_url'),
        apiKey,
        { method: 'GET' },
        'queue status',
    );
    const state = status.status;
    if (state !== 'COMPLETED') {
        return {
            state: 'pending',
            queueStatus: state === 'IN_QUEUE' || state === 'IN_PROGRESS' ? state : 'UNKNOWN',
        };
    }
    if (typeof status.error === 'string' && status.error) {
        // A failed request still reaches COMPLETED, with the reason attached.
        throw new MediaGenerationError(
            `fal request ${handle.requestId} failed: ${status.error.slice(0, 300)}` +
                (typeof status.error_type === 'string' ? ` (${status.error_type})` : ''),
            { statusCode: 422 },
        );
    }
    const payload = await falQueueFetch(
        assertQueueUrl(handle.responseUrl, 'response_url'),
        apiKey,
        { method: 'GET' },
        'queue response',
    );
    return { state: 'done', result: normalizeFalMedia(kind, payload) };
}
