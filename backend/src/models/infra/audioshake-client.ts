/**
 * AudioShake SaaS transport — the one place this service speaks HTTP to
 * `api.audioshake.ai`.
 *
 * Modelled on `twelvelabs-client.ts`, because the two share every transport fact
 * that is easy to get subtly wrong in two places:
 *
 *   - authentication is a bare `x-api-key` header, not a bearer token;
 *   - a tenant may point the provider at a different base through the
 *     integration's `endpoint`, and that override must stay `https://`;
 *   - the platform FETCHES media itself, so an `s3://` reference has to become a
 *     presigned HTTPS URL before it leaves this service — and that URL, like any
 *     URL the provider quotes back, must never reach a stored error;
 *   - 429 and 5xx carry a `Retry-After` worth honouring.
 *
 * It differs from the TwelveLabs client where AudioShake differs:
 *
 *   - 401/403 get their own code, `AUDIOSHAKE_UNAUTHORIZED`. AudioShake keys are
 *     account-wide and self-serve, so a revoked or rotated key is the likeliest
 *     failure, and an admin fixes it in a different place from a rejected request;
 *   - 429 is flagged `throttled` as well as retryable. The 60 requests/s limit is
 *     per ACCOUNT, so a caller parking a job needs to tell "AudioShake asked us to
 *     slow down" from "AudioShake is unavailable";
 *   - only `https://` media passes through `toFetchableUrl`. AudioShake's `url`
 *     input is https, or an `s3://` URL behind a storage integration this
 *     deployment does not set up (design F1), so a plain `http://` source would
 *     fail at the provider rather than here.
 *
 * For now this calls only `GET /models` (catalog sync). `POST /tasks` and
 * `GET /tasks/{id}` arrive with the invocation path; the query and body support
 * below exists for them.
 *
 * `fetchFn` and `presignFn` are injectable so tests never reach the network or S3.
 *
 */

import { presignS3Uri } from './asset-resolver.js';
import { isRetryableStatus, redactUrls, retryAfterOf } from './twelvelabs-client.js';
import type { ProviderCredentials } from '../domain/models.js';

/** The API base. AudioShake carries no version segment in its paths. */
export const AUDIOSHAKE_API_BASE = 'https://api.audioshake.ai';

/**
 * Default per-request timeout.
 *
 * The same budget as TwelveLabs, for the same reason: a request that never
 * answers would otherwise hold the Lambda until its own timeout, which on the API
 * function is past API Gateway's 29-second ceiling — the caller gets a gateway
 * 504 and nothing is recorded. Callers with a longer legitimate call pass their own.
 */
export const AUDIOSHAKE_REQUEST_TIMEOUT_MS = 20_000;

/**
 * How long a presigned media URL handed to AudioShake stays valid.
 *
 * AudioShake fetches a task's source on its own schedule — when, exactly, is not
 * documented (spec Q6) — so the URL has to outlive the provider's queue, not just
 * the submit call. Six hours matches `TWELVELABS_MEDIA_URL_TTL_SECONDS`. An upper
 * bound, not a guarantee: a URL signed with a Lambda role's temporary credentials
 * stops working when the role session does, whichever comes first.
 */
export const AUDIOSHAKE_MEDIA_URL_TTL_SECONDS = 6 * 60 * 60;

/** Longest provider text kept on an error, after redaction. */
const MAX_PROVIDER_TEXT = 500;

/** A provider code is kept only when it is identifier-shaped, never free text. */
const PROVIDER_CODE = /^[A-Za-z0-9_.-]{1,64}$/;

/** Injectable for tests. */
let fetchFn: typeof globalThis.fetch = globalThis.fetch;

/** Visible for testing — inject a mock fetch. */
export function _setAudioShakeFetchFn(fn: typeof globalThis.fetch): void {
    fetchFn = fn;
}

/** Reset to the real fetch. */
export function _resetAudioShakeFetchFn(): void {
    fetchFn = globalThis.fetch;
}

/** Injectable presigner, so tests do not need S3. */
let presignFn: (uri: string, ttl: number) => Promise<string | null> = (uri, ttl) =>
    presignS3Uri(uri, ttl);

/** Visible for testing — inject a presigner. */
export function _setAudioShakePresignFn(fn: (uri: string, ttl: number) => Promise<string | null>): void {
    presignFn = fn;
}

/** Reset to the real presigner. */
export function _resetAudioShakePresignFn(): void {
    presignFn = (uri, ttl) => presignS3Uri(uri, ttl);
}

/**
 * An AudioShake call failed.
 *
 * `retryable` separates "try again later" (transport failure, 429, 5xx) from "this
 * request is wrong and will fail identically on a retry" (any other 4xx), which is
 * what the async worker's re-drive decides on. `throttled` narrows a retryable
 * failure to the account rate limit, so a caller can park on `retryAfterSeconds`
 * instead of treating AudioShake as down.
 */
export class AudioShakeApiError extends Error {
    readonly statusCode: number;
    readonly retryable: boolean;
    readonly code: string;
    /** AudioShake's own error code, when its error body carried an identifier-shaped one. */
    readonly providerCode: string | null;
    /** The response's `Retry-After`, in seconds, when it sent one (429 / 5xx). */
    readonly retryAfterSeconds?: number;
    /** True only for a 429: the account's request rate, not the platform, refused the call. */
    readonly throttled: boolean;

    constructor(
        message: string,
        options: {
            statusCode: number;
            retryable: boolean;
            code: string;
            providerCode?: string | null;
            retryAfterSeconds?: number;
            throttled?: boolean;
        },
    ) {
        super(message);
        this.name = 'AudioShakeApiError';
        this.statusCode = options.statusCode;
        this.retryable = options.retryable;
        this.code = options.code;
        this.providerCode = options.providerCode ?? null;
        this.throttled = options.throttled ?? false;
        if (options.retryAfterSeconds !== undefined) this.retryAfterSeconds = options.retryAfterSeconds;
    }
}

/** The API key, or a typed refusal that never reaches the network. */
export function requireApiKey(credentials: ProviderCredentials | undefined): string {
    const apiKey = credentials?.apiKey;
    if (!apiKey) {
        throw new AudioShakeApiError('AudioShake API key is not configured for this tenant', {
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
 * the wire unencrypted. Refused before any request is built, and without echoing
 * the configured value, which is tenant configuration and may itself embed a token.
 */
export function baseUrlFor(credentials: ProviderCredentials | undefined): string {
    const endpoint = credentials?.endpoint?.trim();
    if (endpoint && !/^https:\/\//i.test(endpoint)) {
        throw new AudioShakeApiError(
            'The AudioShake integration endpoint must be an https:// URL; the API key is never sent over cleartext',
            { statusCode: 422, retryable: false, code: 'AUDIOSHAKE_ENDPOINT_INSECURE' },
        );
    }
    return (endpoint || AUDIOSHAKE_API_BASE).replace(/\/+$/, '');
}

/**
 * Make a media reference fetchable by AudioShake.
 *
 * `https://` passes through unchanged. `s3://` is presigned with a TTL long enough
 * for AudioShake's queue. Anything else — including plain `http://` — is refused
 * here, by name, rather than sent to the provider to fail later as a task error.
 * The reference itself is never echoed: error messages are stored on job records
 * and logged, and a media location (possibly a signed URL in another scheme) has no
 * place in either.
 */
export async function toFetchableUrl(
    reference: string,
    ttlSeconds: number = AUDIOSHAKE_MEDIA_URL_TTL_SECONDS,
): Promise<string> {
    if (/^https:\/\//i.test(reference)) return reference;
    if (reference.startsWith('s3://')) {
        let signed: string | null;
        try {
            signed = await presignFn(reference, ttlSeconds);
        } catch (error) {
            // Signing is local, so a throw here is this function's credentials or
            // configuration, not the reference. Only the error NAME is reported: an
            // SDK message is free to quote the bucket and key it was signing.
            const name = error instanceof Error ? error.name : 'UnknownError';
            throw new AudioShakeApiError(`Could not presign the s3:// media reference (${name})`, {
                statusCode: 503,
                retryable: true,
                code: 'MEDIA_PRESIGN_FAILED',
            });
        }
        if (!signed) {
            throw new AudioShakeApiError('Could not presign the s3:// media reference', {
                statusCode: 422,
                retryable: false,
                code: 'MEDIA_REFERENCE_UNSIGNABLE',
            });
        }
        return signed;
    }
    throw new AudioShakeApiError(
        'AudioShake fetches media by URL; the media reference is neither an https:// URL nor an s3:// URI',
        { statusCode: 422, retryable: false, code: 'MEDIA_REFERENCE_UNSUPPORTED' },
    );
}

/**
 * Make provider-supplied text safe to store: no key, no URL, bounded length.
 *
 * The key is removed BEFORE truncation, so a cut can never leave a fragment of it
 * behind. AudioShake has no reason to echo a key, but this text crosses into job
 * records and logs, and "the provider almost certainly does not" is not a control.
 */
function sanitize(text: string, apiKey: string): string {
    const withoutKey = apiKey ? text.split(apiKey).join('[REDACTED]') : text;
    return redactUrls(withoutKey).slice(0, MAX_PROVIDER_TEXT);
}

/** The first string among `message`, `error`, `error.message` of a parsed error body. */
function providerMessageOf(parsed: unknown): string | null {
    if (!parsed || typeof parsed !== 'object') return null;
    const body = parsed as Record<string, unknown>;
    if (typeof body.message === 'string' && body.message) return body.message;
    if (typeof body.error === 'string' && body.error) return body.error;
    const nested = body.error as Record<string, unknown> | null | undefined;
    if (nested && typeof nested === 'object' && typeof nested.message === 'string' && nested.message) {
        return nested.message;
    }
    return null;
}

/** An identifier-shaped `code` (top-level or under `error`), else null. */
function providerCodeOf(parsed: unknown): string | null {
    if (!parsed || typeof parsed !== 'object') return null;
    const body = parsed as Record<string, unknown>;
    const nested = body.error && typeof body.error === 'object' ? (body.error as Record<string, unknown>) : {};
    for (const raw of [body.code, nested.code]) {
        // AudioShake's documented task-target codes are numbers; HTTP error codes
        // are undocumented, so either form is accepted and nothing else is.
        const code = typeof raw === 'number' && Number.isFinite(raw) ? String(raw) : raw;
        if (typeof code === 'string' && PROVIDER_CODE.test(code)) return code;
    }
    return null;
}

/** Read an error body without letting a parse failure mask the real status. */
async function readError(
    response: Response,
    apiKey: string,
): Promise<{ code: string | null; message: string }> {
    let text = '';
    try {
        text = await response.text();
    } catch {
        return { code: null, message: sanitize(response.statusText || '', apiKey) };
    }
    if (!text) return { code: null, message: sanitize(response.statusText || '', apiKey) };
    let parsed: unknown;
    try {
        parsed = JSON.parse(text);
    } catch {
        return { code: null, message: sanitize(text, apiKey) };
    }
    return {
        code: providerCodeOf(parsed),
        message: sanitize(providerMessageOf(parsed) ?? text, apiKey),
    };
}

/**
 * A timeout or a connection failure, as a retryable typed error.
 *
 * It says nothing about the request's validity, so it is retryable. Only the error
 * NAME is reported — a transport error's message can carry the request URL, and a
 * URL built here may hold a presigned media link in its query.
 */
function transportError(operation: string, error: unknown, timeoutMs: number): AudioShakeApiError {
    const name = error instanceof Error ? error.name : 'UnknownError';
    const timedOut = name === 'TimeoutError' || name === 'AbortError';
    return new AudioShakeApiError(
        timedOut
            ? `${operation} did not answer within ${timeoutMs} ms`
            : `${operation} failed before a response (${name})`,
        {
            statusCode: 503,
            retryable: true,
            code: timedOut ? 'AUDIOSHAKE_TIMEOUT' : 'AUDIOSHAKE_UNREACHABLE',
        },
    );
}

/** The non-2xx response as a typed error, classified by AudioShake's status. */
function statusError(
    response: Response,
    operation: string,
    detail: { code: string | null; message: string },
): AudioShakeApiError {
    const status = response.status;
    const retryable = isRetryableStatus(status);
    const throttled = status === 429;
    const code =
        status === 401 || status === 403
            ? 'AUDIOSHAKE_UNAUTHORIZED'
            : throttled
              ? 'AUDIOSHAKE_THROTTLED'
              : retryable
                ? 'AUDIOSHAKE_UNAVAILABLE'
                : 'AUDIOSHAKE_REQUEST_REJECTED';
    return new AudioShakeApiError(
        `${operation} returned ${status}` +
            (detail.code ? ` (${detail.code})` : '') +
            (detail.message ? `: ${detail.message}` : ''),
        {
            // 422 for everything the caller or the admin must fix (a revoked key is
            // this deployment's configuration, not a provider outage); 503 for what
            // a later attempt can get past.
            statusCode: retryable ? 503 : 422,
            retryable,
            code,
            providerCode: detail.code,
            ...(retryable ? { retryAfterSeconds: retryAfterOf(response) } : {}),
            throttled,
        },
    );
}

/** `base` + `path` + the defined `query` values, URL-encoded. */
function buildUrl(
    base: string,
    path: string,
    query: Record<string, string | number | boolean | undefined> | undefined,
): string {
    const url = `${base}${path.startsWith('/') ? '' : '/'}${path}`;
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query ?? {})) {
        if (value !== undefined) params.append(key, String(value));
    }
    const search = params.toString();
    return search ? `${url}?${search}` : url;
}

/**
 * Call the AudioShake API and return the parsed JSON body.
 *
 * @throws {AudioShakeApiError} on a missing key, an insecure endpoint, a transport
 *   failure, any non-2xx response, or a 2xx body that is not JSON
 */
export async function audioShakeRequest<T = Record<string, unknown>>(args: {
    credentials: ProviderCredentials | undefined;
    method: 'GET' | 'POST';
    path: string;
    query?: Record<string, string | number | boolean | undefined>;
    body?: unknown;
    /** Prefix for the error message, naming what was attempted. */
    operation: string;
    /** Abort the request after this long. Defaults to {@link AUDIOSHAKE_REQUEST_TIMEOUT_MS}. */
    timeoutMs?: number;
}): Promise<T> {
    const apiKey = requireApiKey(args.credentials);
    const url = buildUrl(baseUrlFor(args.credentials), args.path, args.query);

    // The key travels in this header and nowhere else: never in the URL, and never
    // in a message — error text is built from the operation, the status and the
    // sanitized provider detail only.
    const headers: Record<string, string> = { 'x-api-key': apiKey, Accept: 'application/json' };
    if (args.body !== undefined) headers['Content-Type'] = 'application/json';

    const timeoutMs = args.timeoutMs ?? AUDIOSHAKE_REQUEST_TIMEOUT_MS;
    let response: Response;
    try {
        response = await fetchFn(url, {
            method: args.method,
            headers,
            ...(args.body !== undefined ? { body: JSON.stringify(args.body) } : {}),
            signal: AbortSignal.timeout(timeoutMs),
        });
    } catch (error) {
        throw transportError(args.operation, error, timeoutMs);
    }

    if (!response.ok) {
        throw statusError(response, args.operation, await readError(response, apiKey));
    }

    if (response.status === 204) return {} as T;
    try {
        return (await response.json()) as T;
    } catch (error) {
        // The timeout signal also bounds the body, so a stalled body is a timeout.
        const name = error instanceof Error ? error.name : '';
        if (name === 'TimeoutError' || name === 'AbortError') {
            throw transportError(args.operation, error, timeoutMs);
        }
        // Not retryable: a 2xx means AudioShake ACCEPTED the call, and repeating an
        // accepted `POST /tasks` would submit — and bill — the task twice. The parse
        // error itself is not reported, since it can quote the body.
        throw new AudioShakeApiError(`${args.operation} returned ${response.status} with a body that is not JSON`, {
            statusCode: 502,
            retryable: false,
            code: 'AUDIOSHAKE_RESPONSE_UNREADABLE',
        });
    }
}
