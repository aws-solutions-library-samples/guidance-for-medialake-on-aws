/**
 * Higgsfield media-generation adapter — image and video, via Higgsfield's own API.
 *
 * Why this exists separately from `provider-adapters.ts`: that module maps a
 * resolved model onto a Vercel AI SDK `LanguageModelV1`, and Higgsfield has no
 * chat-completions surface at all. It is an ASYNCHRONOUS generation API — the same
 * shape as fal's media path, and the reason `fal-media-adapter.ts` exists — with
 * one difference that is the whole point of this file: fal holds the HTTP
 * connection open until an image finishes, whereas Higgsfield returns immediately
 * with a `request_id` and a `status_url` that the caller polls until a terminal
 * state (`completed`, `failed`, `nsfw`, `canceled`). Video, which is most of the
 * catalog, would exceed any API Gateway timeout otherwise.
 *
 * Contract, from https://docs.higgsfield.ai/docs/llms.txt:
 *   - Base URL `https://api.higgsfield.ai`; the `providerModelId` is the endpoint
 *     PATH after the host (e.g. `higgsfield-ai/soul/v2/standard`,
 *     `bytedance/seedance-2.5/text-to-video`) — the same "id is the endpoint"
 *     convention fal uses.
 *   - Auth: `Authorization: Key <key_id>:<key_secret>`. A bearer token is a 401.
 *   - Submit: `POST {base}/{endpoint}` with a per-endpoint JSON body →
 *     `{status, request_id, status_url, cancel_url}`.
 *   - Poll: `GET status_url` (URL taken from the response, never constructed) until
 *     `status` is terminal. Output is `images[]` for image models, `video`/`videos`
 *     for video models, `audio`/`audios` for audio.
 *   - Idempotency: an `Idempotency-Key` header makes an ambiguous-timeout retry
 *     safe.
 *
 * Normalization is the point, exactly as in the fal adapter: every endpoint folds
 * into {@link MediaGenerationResult} (re-exported from that module) so callers —
 * the async job worker and the sync `/invoke` path — never branch on which
 * Higgsfield endpoint produced the bytes.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import type { ProviderCredentials, ResolvedModel } from '../domain/models.js';
import {
    MediaGenerationError,
    retryAfterSeconds,
    type GeneratedMediaItem,
    type GeneratedMediaKind,
    type MediaGenerationResult,
} from './fal-media-adapter.js';

const logger = new Logger({ serviceName: 'models-higgsfield-media' });

/** Higgsfield's API host. The `providerModelId` is appended as a path. */
const HIGGSFIELD_BASE = 'https://api.higgsfield.ai';

/** Terminal request states. */
const TERMINAL_STATUSES: ReadonlySet<string> = new Set([
    'completed',
    'failed',
    'nsfw',
    'canceled',
]);

/**
 * Polling schedule, from Higgsfield's polling guidance: start at 2s, grow by 1.5x to a
 * 10s ceiling, with jitter. Exposed as constants rather than inlined so a test can
 * drive the loop with a zero-delay clock.
 */
const POLL_INITIAL_MS = 2_000;
const POLL_MAX_MS = 10_000;
const POLL_GROWTH = 1.5;

/**
 * Hard ceiling on any single HTTP request (submit, poll, cancel), so one stalled
 * connection cannot block indefinitely. Each call's abort timeout is the SMALLER
 * of this and the time left before the overall deadline, so a hung socket aborts
 * in time for the loop's own deadline handling to run rather than holding the
 * worker's Lambda until it is killed with no diagnostic.
 */
const PER_REQUEST_TIMEOUT_MS = 30_000;

/**
 * An AbortSignal that fires after `min(PER_REQUEST_TIMEOUT_MS, remaining)`, where
 * `remaining` is the time left before `deadline`.
 */
function requestSignal(deadline?: number): AbortSignal {
    const cap =
        deadline !== undefined
            ? Math.max(0, Math.min(PER_REQUEST_TIMEOUT_MS, deadline - Date.now()))
            : PER_REQUEST_TIMEOUT_MS;
    return AbortSignal.timeout(cap);
}

/**
 * Refuse to send credentials to a URL whose origin differs from the submit base.
 *
 * `status_url` and `cancel_url` arrive in the provider's submission RESPONSE, and
 * both are called with the API key in an `Authorization` header. Taking those URLs
 * on trust means a compromised, spoofed or misconfigured response could redirect
 * the credential to an arbitrary origin (an SSRF / credential-exfiltration vector).
 * The docs say to use the returned URLs rather than construct them — which this
 * still does — but only after confirming they point back at the provider the
 * request was authenticated to. A mismatch throws before any credential leaves
 * the process.
 *
 * The trust boundary is the submit host's REGISTRABLE DOMAIN over HTTPS, not the
 * exact origin. Higgsfield accepts submissions on `api.higgsfield.ai` but returns
 * `status_url`/`cancel_url` on `platform.higgsfield.ai` (observed live on a
 * deployment) — an exact-origin check rejected every
 * genuine generation. A sibling host under the same registrable domain is the
 * same provider; a different domain, a lookalike (`evilhiggsfield.ai`), a suffix
 * trick (`higgsfield.ai.evil.com`) or a downgrade to `http:` is still refused.
 */
function assertSameOrigin(candidate: string, trustedOrigin: string, label: string): void {
    let target: URL;
    let trusted: URL;
    try {
        target = new URL(candidate);
        trusted = new URL(trustedOrigin);
    } catch {
        throw new MediaGenerationError(
            `Higgsfield ${label} URL is not a valid absolute URL: ${candidate.slice(0, 120)}`,
        );
    }
    if (!isTrustedProviderUrl(target, trusted)) {
        throw new MediaGenerationError(
            `Higgsfield ${label} URL origin '${target.origin}' does not match the submission origin ` +
                `'${trusted.origin}'; refusing to send credentials to a different origin`,
        );
    }
}

/**
 * The registrable domain of a hostname, approximated as its last two labels.
 *
 * A two-label approximation is enough here because the only trust anchors are
 * `api.higgsfield.ai` (the default) or an operator-configured gateway; it is not a
 * general public-suffix implementation. For a host with two or fewer labels the
 * host itself is returned, so an apex endpoint trusts only itself and its
 * subdomains.
 */
function registrableDomain(hostname: string): string {
    const labels = hostname.toLowerCase().split('.').filter(Boolean);
    return labels.slice(-2).join('.');
}

/**
 * Whether `target` may receive the credential that was sent to `trusted`.
 *
 * Accepts the exact submit origin (which keeps an operator-configured endpoint
 * working, including a non-HTTPS local gateway), or any HTTPS host equal to or a
 * subdomain of the submit host's registrable domain. Matching is on whole DNS
 * labels — `endsWith('.' + domain)` — so a lookalike that merely ends in the same
 * characters cannot pass.
 */
function isTrustedProviderUrl(target: URL, trusted: URL): boolean {
    if (target.origin === trusted.origin) return true;
    if (target.protocol !== 'https:' || trusted.protocol !== 'https:') return false;
    // Explicit non-default ports are a different service; do not extend trust.
    if (target.port !== '' && target.port !== trusted.port) return false;
    const domain = registrableDomain(trusted.hostname);
    const host = target.hostname.toLowerCase();
    return host === domain || host.endsWith(`.${domain}`);
}

/**
 * Total time to wait for a terminal state before giving up. Video generation is
 * minutes, not seconds, so this is generous; the async job worker owns the real
 * deadline (see `job-deadlines.ts`) and this is only a backstop against a request
 * that never terminates.
 */
const DEFAULT_POLL_DEADLINE_MS = 15 * 60 * 1_000;

/** Injectable for tests. */
let fetchFn: typeof globalThis.fetch = globalThis.fetch;

/** Injectable sleep, so tests do not wait real seconds between polls. */
let sleepFn: (ms: number) => Promise<void> = (ms) =>
    new Promise((resolve) => setTimeout(resolve, ms));

/** Visible for testing — inject a mock fetch. */
export function _setFetchFn(fn: typeof globalThis.fetch): void {
    fetchFn = fn;
}

/** Visible for testing — inject a mock sleep so polling does not block. */
export function _setSleepFn(fn: (ms: number) => Promise<void>): void {
    sleepFn = fn;
}

/** Reset both injectables to their real implementations. */
export function _reset(): void {
    fetchFn = globalThis.fetch;
    sleepFn = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
}

// ─── Input ────────────────────────────────────────────────────────────

export interface HiggsfieldMediaInput {
    kind: GeneratedMediaKind;
    /** Text prompt. Every generation endpoint takes one. */
    prompt?: string;
    /**
     * Source image for image-to-video and image editing endpoints.
     *
     * Must be a PUBLIC HTTPS URL Higgsfield can fetch. Higgsfield rejects `data:`
     * URIs ("Please provide a publicly accessible HTTP or HTTPS URL") and cannot
     * fetch this deployment's cookie-gated CloudFront media URLs (verified live,
     * 2026-10-02). Private bytes — a library asset, a `data:` URI — must first be
     * uploaded with {@link uploadHiggsfieldInput}, which returns the `public_url`
     * to put here; the job worker does that before submitting.
     */
    imageUrl?: string;
    /**
     * Extra endpoint-specific fields, merged last and winning over the shared
     * fields above.
     *
     * Higgsfield has 80+ endpoints with divergent schemas (`aspect_ratio`,
     * `resolution`, `enhance_prompt`, `batch_size`, `seed`, `duration`, …), and
     * they REJECT unknown keys (FastAPI 422). There is therefore no safe shared
     * size/resolution field to set — the name differs per endpoint — so sizing and
     * every other endpoint-specific option is passed here by a caller that knows
     * its endpoint, while `prompt` and `imageUrl` stay the only shared fields.
     */
    extra?: Record<string, unknown>;
    /**
     * Idempotency key for the submission. When set, an ambiguous-timeout retry
     * with the SAME key returns the original request rather than creating a
     * duplicate generation.
     */
    idempotencyKey?: string;
    /** Optional HTTPS webhook; passed as the `hf_webhook` query parameter. */
    webhookUrl?: string;
}

// ─── Response shapes (only the fields this adapter reads) ──────────────

interface SubmitResponse {
    status?: string;
    request_id?: string;
    status_url?: string;
    cancel_url?: string;
}

interface StatusResponse {
    status?: string;
    request_id?: string;
    error?: string | null;
    /**
     * Some surfaces nest the media under `payload` (the webhook envelope shape),
     * others return it at the top level (the status endpoint). Both are read.
     */
    payload?: Record<string, unknown> | null;
    [key: string]: unknown;
}

// ─── Small readers ─────────────────────────────────────────────────────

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

/** Read one Higgsfield file object (`{url, content_type, width, height, ...}`). */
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

/** Whether a fetch failure or HTTP status is worth another attempt. */
function isRetryableStatus(status: number): boolean {
    // Per Higgsfield's error guidance: 5xx retry with backoff; 500 explicitly yes.
    // 423 (model temporarily blocked) is "later", which for a job worker with
    // retries means retryable.
    return status >= 500 || status === 423;
}

// ─── Response normalization ────────────────────────────────────────────

/**
 * Fold a Higgsfield terminal payload into {@link MediaGenerationResult}.
 *
 * The output field depends on the model's output type:
 * `{images: [...]}` for image models, `{video: {...}}` / `{videos: [...]}` for
 * video, `{audio: {...}}` / `{audios: [...]}` for audio, plus bare-URL variants
 * some endpoints use. Every observed shape is read rather than assumed, the same
 * defensive stance the fal adapter takes, because the shape is not inferable from
 * the endpoint id.
 *
 * A terminal `completed` whose media cannot be located raises rather than
 * returning an empty success — a job that reports done with nothing attached is
 * the failure mode that costs money and looks fine.
 */
export function normalizeHiggsfieldMedia(
    kind: GeneratedMediaKind,
    payload: Record<string, unknown>,
): MediaGenerationResult {
    const items: GeneratedMediaItem[] = [];

    for (const collection of [payload.images, payload.audios, payload.videos, payload.files]) {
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
            `Higgsfield response carried no ${kind} output (keys: ${Object.keys(payload).join(', ')})`,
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
        // Async-envelope control fields, dropped from provenance. When the status
        // endpoint returns media at the top level (verified live against SOUL) the
        // payload also carries these, and `status_url`/`cancel_url` are transient
        // control URLs — persisting them into the job's stored `result` would record
        // a dead link and duplicate the job's own status. `status`/`request_id` are
        // the job's, tracked by the worker, not generation provenance.
        status: _status,
        request_id: _requestId,
        status_url: _statusUrl,
        cancel_url: _cancelUrl,
        error: _error,
        ...metadata
    } = payload;

    return { kind, items, metadata };
}

// ─── Request body ───────────────────────────────────────────────────────

/**
 * Build the submission body for one Higgsfield endpoint.
 *
 * Only the fields the families share are set, each omitted when the caller did
 * not ask for it, and `extra` is merged last so an endpoint-specific field always
 * wins. Unlike fal, Higgsfield endpoints are documented to reject unknown keys
 * (FastAPI 422), so nothing speculative is sent — a field is present only when the
 * caller supplied it.
 */
export function buildHiggsfieldBody(input: HiggsfieldMediaInput): Record<string, unknown> {
    const body: Record<string, unknown> = {};
    if (input.prompt) body.prompt = input.prompt;
    if (input.imageUrl) body.image_url = input.imageUrl;
    return { ...body, ...(input.extra ?? {}) };
}

// ─── Submission + polling ────────────────────────────────────────────────

/**
 * Classify a refused submission.
 *
 * The account's concurrency limit answers **400** "Maximum number of concurrent
 * requests (N) has been reached", with no `Retry-After`. It is a wait, not a bad
 * request: nothing was created, and the same submission succeeds once a running
 * request finishes. Treating it as permanent failed every job past the limit.
 * 403 is insufficient credits — permanent until the account is funded, and said so.
 */
export function submitError(endpointId: string, response: Response, raw: string): MediaGenerationError {
    const status = response.status;
    if (status === 400 && /concurrent requests/i.test(raw)) {
        return new MediaGenerationError(
            `Higgsfield concurrency limit reached for '${endpointId}': ${raw.slice(0, 200)}`,
            { statusCode: 429, throttled: true, retryAfterSeconds: retryAfterSeconds(response) },
        );
    }
    if (status === 403) {
        return new MediaGenerationError(
            `Higgsfield refused '${endpointId}': insufficient credits on the account. ` +
                'Fund the Higgsfield account, then resubmit.',
            { statusCode: 403 },
        );
    }
    return new MediaGenerationError(
        `Higgsfield endpoint '${endpointId}' returned ${status}: ${raw.slice(0, 300)}`,
        { statusCode: status, retryable: isRetryableStatus(status) },
    );
}

/** The accepted submission: the request id and the URL to poll. */
export interface HiggsfieldSubmission {
    requestId: string;
    statusUrl: string;
    cancelUrl: string | null;
    /**
     * Origin of the submit URL. The status/cancel URLs (which carry the API key)
     * are checked against this before any credentialed request, so a
     * provider-supplied URL cannot redirect the credential to another origin.
     */
    trustedOrigin: string;
}

/**
 * Submit a generation request. Returns as soon as Higgsfield accepts it, without
 * waiting for the media — {@link pollHiggsfieldRequest} does that.
 *
 * Separated from polling so the async job worker can persist the `request_id`
 * before it starts polling: a worker that crashes mid-generation then resumes
 * against the same request instead of paying to generate it again.
 */
export async function submitHiggsfieldRequest(
    resolvedModel: ResolvedModel,
    credentials: ProviderCredentials | undefined,
    input: HiggsfieldMediaInput,
): Promise<HiggsfieldSubmission> {
    const apiKey = credentials?.apiKey;
    if (!apiKey) {
        throw new MediaGenerationError(
            'Higgsfield provider requires an API key from the Integration Service',
            { statusCode: 422 },
        );
    }

    const endpointId = resolvedModel.providerModelId.replace(/^\/+/, '');
    const base = (credentials.endpoint || HIGGSFIELD_BASE).replace(/\/+$/, '');
    const url = new URL(`${base}/${endpointId}`);
    if (input.webhookUrl) {
        url.searchParams.set('hf_webhook', input.webhookUrl);
    }

    const headers: Record<string, string> = {
        // Higgsfield authenticates with `Key <id>:<secret>`, not `Bearer`.
        Authorization: `Key ${apiKey}`,
        'Content-Type': 'application/json',
    };
    if (input.idempotencyKey) {
        headers['Idempotency-Key'] = input.idempotencyKey;
    }

    logger.info('Submitting Higgsfield generation', {
        endpointId,
        kind: input.kind,
        hasPrompt: Boolean(input.prompt),
        // Never the value: an image_url may be a data URI carrying asset bytes.
        hasSourceImage: Boolean(input.imageUrl),
        hasWebhook: Boolean(input.webhookUrl),
    });

    let response: Response;
    let raw: string;
    try {
        response = await fetchFn(url.toString(), {
            method: 'POST',
            headers,
            body: JSON.stringify(buildHiggsfieldBody(input)),
            // Bound the submit so a stalled connection fails fast rather than
            // holding the caller until the platform kills it.
            signal: requestSignal(),
        });
        // Read the body inside the try so a mid-body connection failure is
        // classified the same way as the request failure below, not thrown raw.
        raw = await response.text();
    } catch (err) {
        // An ambiguous submit failure (the request may or may not have been
        // accepted server-side) is only safe to retry when an idempotency key was
        // supplied: without one, a retry can create a SECOND paid generation for a
        // request the server already accepted. With a key, Higgsfield deduplicates,
        // so the retry is safe.
        throw new MediaGenerationError(`Higgsfield submit failed: ${String(err)}`, {
            retryable: Boolean(input.idempotencyKey),
        });
    }

    if (!response.ok) {
        throw submitError(endpointId, response, raw);
    }

    let payload: SubmitResponse;
    try {
        payload = JSON.parse(raw) as SubmitResponse;
    } catch {
        throw new MediaGenerationError(`Higgsfield returned non-JSON: ${raw.slice(0, 200)}`);
    }

    const requestId = str(payload.request_id);
    const statusUrl = str(payload.status_url);
    if (!requestId || !statusUrl) {
        throw new MediaGenerationError(
            `Higgsfield submission missing request_id/status_url (got: ${raw.slice(0, 200)})`,
        );
    }

    // The status/cancel URLs are provider-supplied and will be called with the API
    // key; confirm they point back at the origin we authenticated to before trusting
    // them (see assertSameOrigin).
    const trustedOrigin = url.origin;
    assertSameOrigin(statusUrl, trustedOrigin, 'status_url');
    const cancelUrl = str(payload.cancel_url);
    if (cancelUrl) {
        assertSameOrigin(cancelUrl, trustedOrigin, 'cancel_url');
    }

    logger.info('Higgsfield generation accepted', {
        endpointId,
        requestId,
        status: payload.status,
    });

    return { requestId, statusUrl, cancelUrl, trustedOrigin };
}

/**
 * Poll a submitted request until it reaches a terminal state, then normalize.
 *
 * Follows the documented backoff (2s → 10s, ×1.5, with jitter). A `failed` or
 * `nsfw` terminal state raises {@link MediaGenerationError} rather than returning
 * empty, so the caller's error path — not its success path — handles a generation
 * that did not produce media. `nsfw` and `failed` are NOT retryable: the input
 * was rejected or the generation genuinely failed, and Higgsfield refunds the
 * credits either way, so a retry would only repeat the outcome.
 */
export async function pollHiggsfieldRequest(
    submission: HiggsfieldSubmission,
    credentials: ProviderCredentials | undefined,
    kind: GeneratedMediaKind,
    options: { deadlineMs?: number } = {},
): Promise<MediaGenerationResult> {
    const apiKey = credentials?.apiKey;
    if (!apiKey) {
        throw new MediaGenerationError(
            'Higgsfield provider requires an API key from the Integration Service',
            { statusCode: 422 },
        );
    }

    const deadline = Date.now() + (options.deadlineMs ?? DEFAULT_POLL_DEADLINE_MS);
    let delay = POLL_INITIAL_MS;

    // The status URL carries the API key; confirm it shares the submission origin
    // before the first credentialed request. submitHiggsfieldRequest already checks
    // this, but a caller can construct a submission directly, so the guard lives
    // where the credential is actually sent.
    assertSameOrigin(submission.statusUrl, submission.trustedOrigin, 'status_url');

    for (;;) {
        let response: Response;
        let raw: string;
        try {
            response = await fetchFn(submission.statusUrl, {
                method: 'GET',
                headers: { Authorization: `Key ${apiKey}` },
                // Bounded by the time left before the deadline so a stalled poll
                // aborts in time for the deadline handling below to run.
                signal: requestSignal(deadline),
            });
            // Read the body inside the try: a mid-body failure (reset, abort) is a
            // transient transport error and must follow the same retry/deadline path
            // as a failed request, not throw an unclassified error.
            raw = await response.text();
        } catch (err) {
            // Network failure or per-request abort — retry within the deadline
            // (docs: retry GET on network failure with backoff).
            if (Date.now() >= deadline) {
                throw new MediaGenerationError(
                    `Higgsfield polling timed out after a network failure: ${String(err)}`,
                    { retryable: true },
                );
            }
            await sleepFn(delay);
            delay = Math.min(delay * POLL_GROWTH, POLL_MAX_MS);
            continue;
        }

        // A 401/404 on the status endpoint is permanent (bad credential or the
        // request does not belong to this account); a 5xx is retried.
        if (!response.ok) {
            if (isRetryableStatus(response.status) && Date.now() < deadline) {
                await sleepFn(delay);
                delay = Math.min(delay * POLL_GROWTH, POLL_MAX_MS);
                continue;
            }
            throw new MediaGenerationError(
                `Higgsfield status returned ${response.status}: ${raw.slice(0, 200)}`,
                { statusCode: response.status, retryable: isRetryableStatus(response.status) },
            );
        }

        let body: StatusResponse;
        try {
            body = JSON.parse(raw) as StatusResponse;
        } catch {
            throw new MediaGenerationError(`Higgsfield status non-JSON: ${raw.slice(0, 200)}`);
        }

        const status = (str(body.status) ?? '').toLowerCase();

        if (!TERMINAL_STATUSES.has(status)) {
            if (Date.now() >= deadline) {
                throw new MediaGenerationError(
                    `Higgsfield request '${submission.requestId}' did not reach a terminal state before the deadline (last status: ${status || 'unknown'})`,
                    { retryable: true },
                );
            }
            // Jitter so concurrent workers do not synchronize (docs recommendation).
            await sleepFn(delay + Math.random() * 500);
            delay = Math.min(delay * POLL_GROWTH, POLL_MAX_MS);
            continue;
        }

        if (status === 'completed') {
            // Media is nested under `payload` (webhook envelope) or at the top level
            // (status endpoint). Try the envelope first, but if it is present yet
            // carries no usable media, fall back to the top-level body rather than
            // failing — a present-but-empty envelope must not mask media that the
            // status endpoint returned alongside it.
            const envelope = asRecord(body.payload);
            const top = body as Record<string, unknown>;
            if (envelope) {
                try {
                    return normalizeHiggsfieldMedia(kind, envelope);
                } catch {
                    return normalizeHiggsfieldMedia(kind, top);
                }
            }
            return normalizeHiggsfieldMedia(kind, top);
        }

        // failed / nsfw / canceled — terminal, not retryable.
        const reason = str(body.error) ?? status;
        throw new MediaGenerationError(
            `Higgsfield request '${submission.requestId}' ended '${status}': ${reason}`,
            { retryable: false },
        );
    }
}

/** One status read: still running, or the normalized result. */
export type HiggsfieldCheck =
    | { state: 'pending'; status: string }
    | { state: 'done'; result: MediaGenerationResult };

/**
 * Read a request's status ONCE (no sleeping), for a job worker that parks between
 * reads instead of holding an invocation open.
 *
 * Same contract as {@link pollHiggsfieldRequest} per read: `failed`/`nsfw`/
 * `canceled` raise a non-retryable error (and Higgsfield does not charge for them);
 * a 5xx or transport failure raises a retryable one, so the caller parks and reads
 * again; 401/404 are permanent.
 */
export async function checkHiggsfieldRequest(
    submission: HiggsfieldSubmission,
    credentials: ProviderCredentials | undefined,
    kind: GeneratedMediaKind,
): Promise<HiggsfieldCheck> {
    const apiKey = credentials?.apiKey;
    if (!apiKey) {
        throw new MediaGenerationError(
            'Higgsfield provider requires an API key from the Integration Service',
            { statusCode: 422 },
        );
    }
    assertSameOrigin(submission.statusUrl, submission.trustedOrigin, 'status_url');
    let response: Response;
    let raw: string;
    try {
        response = await fetchFn(submission.statusUrl, {
            method: 'GET',
            headers: { Authorization: `Key ${apiKey}` },
            signal: requestSignal(),
        });
        raw = await response.text();
    } catch (err) {
        throw new MediaGenerationError(`Higgsfield status read failed: ${String(err)}`, {
            retryable: true,
        });
    }
    const correlationId = response.headers.get('x-correlation-id');
    if (!response.ok) {
        throw new MediaGenerationError(
            `Higgsfield status returned ${response.status}: ${raw.slice(0, 200)}` +
                (correlationId ? ` (correlation ${correlationId})` : ''),
            { statusCode: response.status, retryable: isRetryableStatus(response.status) },
        );
    }
    let body: StatusResponse;
    try {
        body = JSON.parse(raw) as StatusResponse;
    } catch {
        throw new MediaGenerationError(`Higgsfield status non-JSON: ${raw.slice(0, 200)}`);
    }
    const status = (str(body.status) ?? '').toLowerCase();
    if (!TERMINAL_STATUSES.has(status)) return { state: 'pending', status: status || 'unknown' };
    if (status === 'completed') {
        const envelope = asRecord(body.payload);
        const top = body as Record<string, unknown>;
        if (envelope) {
            try {
                return { state: 'done', result: normalizeHiggsfieldMedia(kind, envelope) };
            } catch {
                return { state: 'done', result: normalizeHiggsfieldMedia(kind, top) };
            }
        }
        return { state: 'done', result: normalizeHiggsfieldMedia(kind, top) };
    }
    throw new MediaGenerationError(
        `Higgsfield request '${submission.requestId}' ended '${status}': ${str(body.error) ?? status}` +
            (correlationId ? ` (correlation ${correlationId})` : ''),
        { statusCode: status === 'nsfw' ? 422 : 502, retryable: false },
    );
}

/**
 * Submit and poll to completion in one call — the synchronous convenience the
 * `/invoke` (wait) path uses for images and short clips.
 *
 * The async job worker should call {@link submitHiggsfieldRequest} and
 * {@link pollHiggsfieldRequest} separately so it can persist the `request_id`
 * between the two and resume rather than resubmit after a crash.
 */
export async function generateHiggsfieldMedia(
    resolvedModel: ResolvedModel,
    credentials: ProviderCredentials | undefined,
    input: HiggsfieldMediaInput,
    options: { deadlineMs?: number } = {},
): Promise<MediaGenerationResult> {
    const submission = await submitHiggsfieldRequest(resolvedModel, credentials, input);
    const result = await pollHiggsfieldRequest(submission, credentials, input.kind, options);
    logger.info('Higgsfield media generation completed', {
        endpointId: resolvedModel.providerModelId,
        requestId: submission.requestId,
        kind: result.kind,
        itemCount: result.items.length,
    });
    return result;
}

/**
 * Cancel a queued request. A no-op once generation has started (Higgsfield only
 * allows cancellation while `queued`), so a non-2xx is logged and swallowed rather
 * than raised — cancellation is best-effort cleanup, not a path whose failure
 * should fail the caller.
 */
export async function cancelHiggsfieldRequest(
    submission: HiggsfieldSubmission,
    credentials: ProviderCredentials | undefined,
): Promise<void> {
    const apiKey = credentials?.apiKey;
    if (!apiKey || !submission.cancelUrl) return;
    // Best-effort cleanup, so an origin mismatch is logged and skipped rather than
    // thrown — but the credential is still never sent to a foreign origin.
    try {
        assertSameOrigin(submission.cancelUrl, submission.trustedOrigin, 'cancel_url');
    } catch (err) {
        logger.info('Higgsfield cancel URL failed origin check; skipping cancel', {
            requestId: submission.requestId,
            error: err instanceof Error ? err.message : String(err),
        });
        return;
    }
    try {
        const response = await fetchFn(submission.cancelUrl, {
            method: 'POST',
            headers: { Authorization: `Key ${apiKey}` },
            signal: requestSignal(),
        });
        if (!response.ok) {
            logger.info('Higgsfield cancel was not accepted (likely already in progress)', {
                requestId: submission.requestId,
                status: response.status,
            });
        }
    } catch (err) {
        logger.info('Higgsfield cancel request failed; ignoring', {
            requestId: submission.requestId,
            error: String(err),
        });
    }
}

// ─── Input media upload ───────────────────

/** Content types Higgsfield's upload endpoint accepts. */
export const HIGGSFIELD_UPLOAD_CONTENT_TYPES: ReadonlySet<string> = new Set([
    'image/jpeg',
    'image/jpg',
    'image/png',
    'image/webp',
    'image/gif',
    'audio/wav',
    'audio/x-wav',
    'video/mp4',
]);

/** Largest input this adapter will upload. Bounds memory in the worker Lambda. */
const MAX_UPLOAD_BYTES = 50 * 1024 * 1024;

interface UploadUrlResponse {
    public_url?: string;
    upload_url?: string;
    content_type?: string;
    upload_headers?: Record<string, string>;
}

/**
 * Upload private input media to Higgsfield and return the `public_url` to pass in
 * a model's `image_url` / `video_url` field.
 *
 * Why this exists: Higgsfield only reads input media from a public HTTPS URL. It
 * rejects `data:` URIs, and a Media Lake asset's media URL is cookie-gated
 * CloudFront, so neither can be handed over directly (both verified live on
 * a test deployment). The documented answer is a two-step upload: ask Higgsfield for a
 * presigned upload URL, PUT the bytes there, then reference the returned public
 * URL. Uploads are tagged `retention=temporary` by Higgsfield.
 *
 * The API key goes ONLY to the Higgsfield API host. The PUT goes to a third-party
 * storage URL and carries just the headers Higgsfield returned — the docs say not
 * to send credentials there, and doing so would leak the key to the storage host.
 */
export async function uploadHiggsfieldInput(
    bytes: Uint8Array,
    contentType: string,
    credentials: ProviderCredentials | undefined,
): Promise<string> {
    const apiKey = credentials?.apiKey;
    if (!apiKey) {
        throw new MediaGenerationError(
            'Higgsfield provider requires an API key from the Integration Service',
            { statusCode: 422 },
        );
    }
    const type = contentType.split(';')[0].trim().toLowerCase();
    if (!HIGGSFIELD_UPLOAD_CONTENT_TYPES.has(type)) {
        throw new MediaGenerationError(
            `Higgsfield cannot accept '${type}' input media; supported: ` +
                [...HIGGSFIELD_UPLOAD_CONTENT_TYPES].join(', '),
            { statusCode: 422 },
        );
    }
    if (bytes.byteLength > MAX_UPLOAD_BYTES) {
        throw new MediaGenerationError(
            `Input media is ${bytes.byteLength} bytes; the Higgsfield upload limit here is ${MAX_UPLOAD_BYTES}`,
            { statusCode: 422 },
        );
    }

    const base = (credentials.endpoint || HIGGSFIELD_BASE).replace(/\/+$/, '');
    let raw: string;
    let response: Response;
    try {
        response = await fetchFn(`${base}/files/generate-upload-url`, {
            method: 'POST',
            headers: { Authorization: `Key ${apiKey}`, 'Content-Type': 'application/json' },
            body: JSON.stringify({ content_type: type }),
            signal: requestSignal(),
        });
        raw = await response.text();
    } catch (err) {
        throw new MediaGenerationError(`Higgsfield upload-url request failed: ${String(err)}`, {
            retryable: true,
        });
    }
    if (!response.ok) {
        throw new MediaGenerationError(
            `Higgsfield upload-url returned ${response.status}: ${raw.slice(0, 200)}`,
            { statusCode: response.status, retryable: isRetryableStatus(response.status) },
        );
    }
    let body: UploadUrlResponse;
    try {
        body = JSON.parse(raw) as UploadUrlResponse;
    } catch {
        throw new MediaGenerationError(`Higgsfield upload-url returned non-JSON: ${raw.slice(0, 200)}`);
    }
    const uploadUrl = str(body.upload_url);
    const publicUrl = str(body.public_url);
    if (!uploadUrl || !publicUrl) {
        throw new MediaGenerationError('Higgsfield upload-url response missing upload_url/public_url');
    }
    for (const [label, value] of [
        ['upload_url', uploadUrl],
        ['public_url', publicUrl],
    ] as const) {
        let parsed: URL;
        try {
            parsed = new URL(value);
        } catch {
            throw new MediaGenerationError(`Higgsfield ${label} is not a valid URL`);
        }
        if (parsed.protocol !== 'https:') {
            throw new MediaGenerationError(`Higgsfield ${label} is not HTTPS; refusing to use it`);
        }
    }

    // Only the headers Higgsfield told us to send — never the Authorization key.
    const headers: Record<string, string> = { 'Content-Type': type };
    for (const [k, v] of Object.entries(body.upload_headers ?? {})) {
        if (typeof v === 'string' && k.toLowerCase() !== 'authorization') headers[k] = v;
    }
    let put: Response;
    try {
        put = await fetchFn(uploadUrl, {
            method: 'PUT',
            headers,
            // A fresh ArrayBuffer copy: the DOM BodyInit types reject a view over
            // ArrayBufferLike (it could be a SharedArrayBuffer).
            body: new Blob([new Uint8Array(bytes).buffer as ArrayBuffer], { type }),
            signal: requestSignal(),
        });
    } catch (err) {
        throw new MediaGenerationError(`Higgsfield input upload failed: ${String(err)}`, {
            retryable: true,
        });
    }
    if (!put.ok) {
        const text = await put.text().catch(() => '');
        throw new MediaGenerationError(
            `Higgsfield input upload returned ${put.status}: ${text.slice(0, 200)}`,
            { statusCode: put.status, retryable: put.status >= 500 },
        );
    }
    logger.info('Uploaded input media to Higgsfield', {
        contentType: type,
        sizeBytes: bytes.byteLength,
    });
    return publicUrl;
}

/** Decode a `data:<type>;base64,<payload>` URI; `null` if `value` is not one. */
export function decodeDataUri(value: string): { bytes: Buffer; contentType: string } | null {
    const m = /^data:([^;,]+)?(;base64)?,(.*)$/s.exec(value);
    if (!m) return null;
    const contentType = (m[1] || 'application/octet-stream').toLowerCase();
    const bytes = m[2]
        ? Buffer.from(m[3], 'base64')
        : Buffer.from(decodeURIComponent(m[3]), 'utf8');
    return { bytes, contentType };
}

// ─── Size → aspect ratio (image endpoints) ────────────────────────────

/**
 * Map a requested `WxH` onto the closest aspect ratio an endpoint declares.
 *
 * Higgsfield's image endpoints do not take pixel dimensions; every curated one
 * takes `aspect_ratio` from an endpoint-specific enum (see `sync-higgsfield.ts`).
 * Without this mapping `config.size` was silently dropped, so a caller asking for
 * a square got the endpoint default (4:3 for SOUL), observed live on a test deployment.
 * Closeness is compared in log space so 2:1 and 1:2 are equally far from 1:1.
 */
export function nearestAspectRatio(
    width: number,
    height: number,
    allowed: readonly string[],
): string | null {
    if (!(width > 0) || !(height > 0) || allowed.length === 0) return null;
    const target = Math.log(width / height);
    let best: string | null = null;
    let bestDistance = Infinity;
    for (const ratio of allowed) {
        const m = /^(\d+(?:\.\d+)?):(\d+(?:\.\d+)?)$/.exec(ratio);
        if (!m) continue;
        const distance = Math.abs(Math.log(Number(m[1]) / Number(m[2])) - target);
        if (distance < bestDistance) {
            bestDistance = distance;
            best = ratio;
        }
    }
    return best;
}

// ─── Actual output dimensions ─────────────────────────────────────────

/**
 * Read width/height from PNG, JPEG, WebP or GIF header bytes; `null` if unknown.
 *
 * Higgsfield reports no dimensions for its outputs, and billable megapixels used
 * to fall back to the REQUESTED size — which the endpoint may not honour (a
 * 1024×1024 request produced 1536×1152 on a test deployment, recorded as 1.05 MP instead of
 * 1.77 MP). Reading the stored bytes makes usage describe what was produced.
 */
export function imageDimensions(bytes: Uint8Array): { width: number; height: number } | null {
    const b = Buffer.from(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    if (b.length >= 24 && b.readUInt32BE(0) === 0x89504e47) {
        return { width: b.readUInt32BE(16), height: b.readUInt32BE(20) };
    }
    if (b.length >= 10 && b.toString('ascii', 0, 3) === 'GIF') {
        return { width: b.readUInt16LE(6), height: b.readUInt16LE(8) };
    }
    if (b.length >= 30 && b.toString('ascii', 0, 4) === 'RIFF' && b.toString('ascii', 8, 12) === 'WEBP') {
        const chunk = b.toString('ascii', 12, 16);
        if (chunk === 'VP8X') {
            return { width: 1 + b.readUIntLE(24, 3), height: 1 + b.readUIntLE(27, 3) };
        }
        if (chunk === 'VP8 ') {
            return { width: b.readUInt16LE(26) & 0x3fff, height: b.readUInt16LE(28) & 0x3fff };
        }
        if (chunk === 'VP8L') {
            const bits = b.readUInt32LE(21);
            return { width: (bits & 0x3fff) + 1, height: ((bits >> 14) & 0x3fff) + 1 };
        }
        return null;
    }
    if (b.length >= 4 && b[0] === 0xff && b[1] === 0xd8) {
        let i = 2;
        while (i + 9 < b.length) {
            if (b[i] !== 0xff) {
                i++;
                continue;
            }
            const marker = b[i + 1];
            const length = b.readUInt16BE(i + 2);
            // SOF0..SOF15 except DHT (C4), JPG (C8), DAC (CC) carry the frame size.
            if (marker >= 0xc0 && marker <= 0xcf && ![0xc4, 0xc8, 0xcc].includes(marker)) {
                return { height: b.readUInt16BE(i + 5), width: b.readUInt16BE(i + 7) };
            }
            i += 2 + length;
        }
    }
    return null;
}
