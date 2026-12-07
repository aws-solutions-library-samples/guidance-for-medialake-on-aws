/**
 * TwelveLabs SaaS transport — the one place this service speaks HTTP to
 * `api.twelvelabs.io`.
 *
 * Two adapters sit on top of it: `pegasus-adapter.ts` (video analysis and
 * time-coded segmentation) and `twelvelabs-embed.ts` (Marengo 3.5 embeddings).
 * They share this module because they share every transport fact that is easy
 * to get subtly wrong in two places:
 *
 *   - authentication is a bare `x-api-key` header, not a bearer token;
 *   - the API version is in the path (`/v1.3`), and a tenant may point the
 *     provider at a different base through the integration's `endpoint`;
 *   - errors come back as `{ code, message }` at the top level on the sync
 *     routes and as `{ error: { code, message } }` on the task routes;
 *   - 429 carries an EMPTY body, so "no detail" must not mask the status;
 *   - the platform FETCHES media itself, so an `s3://` reference has to become a
 *     presigned HTTPS URL before it leaves this service.
 *
 * `fetchFn` is injectable so the adapters' tests never reach the network.
 *
 */

import { presignS3Uri } from './asset-resolver.js';
import type { ProviderCredentials } from '../domain/models.js';

/** The API base, including its version segment. */
export const TWELVELABS_API_BASE = 'https://api.twelvelabs.io/v1.3';

/**
 * How long a presigned media URL handed to TwelveLabs stays valid.
 *
 * Longer than the resolver's 15-minute default on purpose. An async analysis or
 * embedding task sits in TwelveLabs' own queue before the platform downloads the
 * media, and a URL that expired while queued fails the task with
 * `video_file_broken` — a message that blames the file, not the URL. Six hours
 * covers the queue plus a long download.
 *
 * An upper bound, not a guarantee: a URL presigned with temporary role
 * credentials stops working when THOSE credentials expire, whichever comes first.
 * How long a Lambda execution role session lasts is not controlled here.
 */
export const TWELVELABS_MEDIA_URL_TTL_SECONDS = 6 * 60 * 60;

/**
 * Default per-request timeout.
 *
 * Every call has one, because a TwelveLabs request that never answers would
 * otherwise hold the Lambda until the Lambda's own timeout — on the API function
 * that is past API Gateway's 29-second ceiling, so the caller gets a gateway 504
 * and the invocation is never recorded. 20 s leaves the API function time to
 * answer with a typed error; callers with a longer legitimate call pass their own.
 */
export const TWELVELABS_REQUEST_TIMEOUT_MS = 20_000;

/** Injectable for tests. */
let fetchFn: typeof globalThis.fetch = globalThis.fetch;

/** Visible for testing — inject a mock fetch. */
export function _setTwelveLabsFetchFn(fn: typeof globalThis.fetch): void {
    fetchFn = fn;
}

/** Reset to the real fetch. */
export function _resetTwelveLabsFetchFn(): void {
    fetchFn = globalThis.fetch;
}

/** Injectable presigner, so tests do not need S3. */
let presignFn: (uri: string, ttl: number) => Promise<string | null> = (uri, ttl) =>
    presignS3Uri(uri, ttl);

/** Visible for testing — inject a presigner. */
export function _setTwelveLabsPresignFn(fn: (uri: string, ttl: number) => Promise<string | null>): void {
    presignFn = fn;
}

/** Reset to the real presigner. */
export function _resetTwelveLabsPresignFn(): void {
    presignFn = (uri, ttl) => presignS3Uri(uri, ttl);
}

/**
 * A TwelveLabs call failed.
 *
 * `retryable` separates "try another route / later" (5xx, 429) from "this
 * request is wrong and will fail identically anywhere" (4xx), which is what the
 * alias failover logic and the async worker's re-drive decide on.
 */
export class TwelveLabsApiError extends Error {
    readonly statusCode: number;
    readonly retryable: boolean;
    readonly code: string;
    /** TwelveLabs' own error code (`parameter_invalid`, `video_file_broken`, …). */
    readonly providerCode: string | null;
    /** The response's `Retry-After`, in seconds, when it sent one (429 / 503). */
    readonly retryAfterSeconds?: number;

    constructor(
        message: string,
        options: {
            statusCode: number;
            retryable: boolean;
            code?: string;
            providerCode?: string | null;
            retryAfterSeconds?: number;
        },
    ) {
        super(message);
        this.name = 'TwelveLabsApiError';
        this.statusCode = options.statusCode;
        this.retryable = options.retryable;
        this.code = options.code ?? 'TWELVELABS_API_ERROR';
        this.providerCode = options.providerCode ?? null;
        if (options.retryAfterSeconds !== undefined) this.retryAfterSeconds = options.retryAfterSeconds;
    }
}

/** `Retry-After` as seconds (delta form), capped at an hour; undefined when absent. */
export function retryAfterOf(response: Response): number | undefined {
    const raw = response.headers?.get?.('retry-after') ?? null;
    const seconds = raw === null ? Number.NaN : Number(raw);
    return Number.isFinite(seconds) && seconds >= 0 ? Math.min(seconds, 3600) : undefined;
}

/** 5xx and 429 are worth another attempt; any other 4xx will repeat. */
export function isRetryableStatus(status: number): boolean {
    return status >= 500 || status === 429;
}

/** The API key, or a typed refusal that never reaches the network. */
export function requireApiKey(credentials: ProviderCredentials | undefined): string {
    const apiKey = credentials?.apiKey;
    if (!apiKey) {
        throw new TwelveLabsApiError('TwelveLabs API key is not configured for this tenant', {
            statusCode: 422,
            retryable: false,
            code: 'MISSING_CREDENTIALS',
        });
    }
    return apiKey;
}

/**
 * The base URL for this tenant, without a trailing slash.
 *
 * An endpoint override must be `https://`. Every request carries the tenant's API
 * key in the `x-api-key` header, so a cleartext endpoint would send the key over
 * the wire unencrypted; TwelveLabs itself serves its API over HTTPS only. Refused
 * before any request is built, and without echoing the configured value.
 */
export function baseUrlFor(credentials: ProviderCredentials | undefined): string {
    const endpoint = credentials?.endpoint?.trim();
    if (endpoint && !/^https:\/\//i.test(endpoint)) {
        throw new TwelveLabsApiError(
            'The TwelveLabs integration endpoint must be an https:// URL; the API key is never sent over cleartext',
            { statusCode: 422, retryable: false, code: 'TWELVELABS_ENDPOINT_INSECURE' },
        );
    }
    return (endpoint || TWELVELABS_API_BASE).replace(/\/+$/, '');
}

/**
 * Make a media reference fetchable by TwelveLabs.
 *
 * `https://` passes through unchanged. `s3://` is presigned with a TTL long
 * enough for a queued task. Anything else is refused here, by name, rather than
 * sent to the provider to fail as a "broken video file".
 */
export async function toFetchableUrl(reference: string): Promise<string> {
    if (/^https?:\/\//i.test(reference)) return reference;
    if (reference.startsWith('s3://')) {
        const signed = await presignFn(reference, TWELVELABS_MEDIA_URL_TTL_SECONDS);
        if (!signed) {
            // The reference is not echoed: error messages are stored on job records
            // and logged, and a media location has no place in either.
            throw new TwelveLabsApiError('Could not presign the s3:// media reference', {
                statusCode: 422,
                retryable: false,
                code: 'MEDIA_REFERENCE_UNSIGNABLE',
            });
        }
        return signed;
    }
    // Not echoed, for the same reason — and an unsupported reference may well be a
    // signed URL in some other scheme.
    throw new TwelveLabsApiError(
        'TwelveLabs fetches media by URL; the media reference is neither an https:// URL nor an s3:// URI',
        { statusCode: 422, retryable: false, code: 'MEDIA_REFERENCE_UNSUPPORTED' },
    );
}

/**
 * Replace every URL in provider-supplied text with `<url>`.
 *
 * A TwelveLabs error can quote the media URL it failed to download — for an
 * `s3://` source that is a presigned URL valid for hours
 * (`TWELVELABS_MEDIA_URL_TTL_SECONDS`). The error text is stored on the job
 * record and logged, where a live signed link to tenant media has no place;
 * this module already keeps its OWN messages free of media references, and a
 * provider echo must not undo that.
 */
export function redactUrls(text: string): string {
    return text.replace(/\b(?:https?|s3):\/\/[^\s"'<>]+/gi, '<url>');
}

/** Read an error body without letting a parse failure mask the real status. */
async function readError(response: Response): Promise<{ code: string | null; message: string }> {
    let text = '';
    try {
        text = await response.text();
    } catch {
        return { code: null, message: response.statusText || '' };
    }
    if (!text) return { code: null, message: response.statusText || '' };
    try {
        const parsed = JSON.parse(text) as Record<string, unknown>;
        const nested = (parsed.error ?? parsed) as Record<string, unknown>;
        return {
            code: typeof nested.code === 'string' ? nested.code : null,
            message: redactUrls(typeof nested.message === 'string' ? nested.message : text.slice(0, 500)),
        };
    } catch {
        return { code: null, message: redactUrls(text.slice(0, 500)) };
    }
}

/**
 * Call the TwelveLabs API and return the parsed JSON body.
 *
 * @throws {TwelveLabsApiError} on any non-2xx response
 */
export async function twelveLabsRequest<T = Record<string, unknown>>(args: {
    credentials: ProviderCredentials | undefined;
    method: 'GET' | 'POST' | 'DELETE';
    path: string;
    body?: unknown;
    /** Sent as `Idempotency-Key`, which the task routes honour. */
    idempotencyKey?: string;
    /** Prefix for the error message, naming what was attempted. */
    operation: string;
    /** Abort the request after this long. Defaults to {@link TWELVELABS_REQUEST_TIMEOUT_MS}. */
    timeoutMs?: number;
}): Promise<T> {
    const apiKey = requireApiKey(args.credentials);
    const url = `${baseUrlFor(args.credentials)}${args.path.startsWith('/') ? '' : '/'}${args.path}`;

    const headers: Record<string, string> = { 'x-api-key': apiKey };
    if (args.body !== undefined) headers['Content-Type'] = 'application/json';
    if (args.idempotencyKey) headers['Idempotency-Key'] = args.idempotencyKey;

    const timeoutMs = args.timeoutMs ?? TWELVELABS_REQUEST_TIMEOUT_MS;
    let response: Response;
    try {
        response = await fetchFn(url, {
            method: args.method,
            headers,
            ...(args.body !== undefined ? { body: JSON.stringify(args.body) } : {}),
            signal: AbortSignal.timeout(timeoutMs),
        });
    } catch (error) {
        // A timeout or a connection failure says nothing about the request's
        // validity, so it is retryable: the async worker re-drives on it and alias
        // failover advances. Only the error NAME is reported — a transport error's
        // message can carry the request URL, and a presigned media URL must not end
        // up in a job's stored error.
        const name = error instanceof Error ? error.name : 'UnknownError';
        const timedOut = name === 'TimeoutError' || name === 'AbortError';
        throw new TwelveLabsApiError(
            timedOut
                ? `${args.operation} did not answer within ${timeoutMs} ms`
                : `${args.operation} failed before a response (${name})`,
            {
                statusCode: 503,
                retryable: true,
                code: timedOut ? 'TWELVELABS_TIMEOUT' : 'TWELVELABS_UNREACHABLE',
            },
        );
    }

    if (!response.ok) {
        const detail = await readError(response);
        throw new TwelveLabsApiError(
            `${args.operation} returned ${response.status}` +
                (detail.code ? ` (${detail.code})` : '') +
                (detail.message ? `: ${detail.message}` : ''),
            {
                statusCode: isRetryableStatus(response.status) ? 503 : 422,
                retryable: isRetryableStatus(response.status),
                providerCode: detail.code,
                retryAfterSeconds: retryAfterOf(response),
            },
        );
    }

    if (response.status === 204) return {} as T;
    return (await response.json()) as T;
}
