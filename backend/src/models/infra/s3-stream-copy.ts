/**
 * Copying a remote artifact into S3 without holding it in memory, and without
 * following its link anywhere it should not go.
 *
 * Why this exists instead of `fetchFalArtifact`: that helper buffers the whole
 * response and fetches whatever URL it is handed. AudioShake's output links are
 * presigned, hour-long bearer links to multi-gigabyte WAV stems of tenant media,
 * so the copy has to stream (`s3-stream-upload.ts` bounds memory to one part and
 * hashes on the way through) and the link has to be treated as untrusted input:
 *
 *   - `https:` only, and only to a host on the caller's allowlist;
 *   - redirects are followed by hand — at most {@link STREAM_COPY_MAX_REDIRECTS},
 *     each `Location` re-checked for scheme and host. `redirect: 'follow'` would
 *     let a link on an allowed host bounce the fetch anywhere at all, including
 *     plain http or an address inside the VPC;
 *   - a size cap, checked against a declared `Content-Length` before a byte is
 *     read AND against the bytes actually received, because the header can be
 *     absent or wrong;
 *   - one timeout for the whole transfer, so a stalled stream cannot hold the
 *     worker until the Lambda itself is killed.
 *
 * The URL never appears in an error message or a log line — not the path, not the
 * query. For its lifetime it is a credential for tenant media, and error messages
 * are stored on job records. The hostname is the most that is ever reported.
 *
 * Classification follows the provider clients: 5xx, 429, a dropped connection and
 * a timeout are retryable (`ARTIFACT_FETCH_FAILED`); any other 4xx will fail the
 * same way again (`ARTIFACT_FETCH_REJECTED`). A 403 also carries `expired: true`:
 * an expired presigned link answers 403, and the caller's fix is to re-read the
 * source for fresh links (AudioShake's last one hour), not to fail the job.
 *
 * The untrusted-URL rules themselves (https only, allowlist, DNS + private-address
 * refusal with the connection pinned to the validated address, hand-followed and
 * re-validated redirects, one deadline, Content-Length precheck) live in
 * `safe-fetch.ts`, shared with every other untrusted fetch in this service. This
 * module adds the streaming S3 upload and maps failures to the
 * `StreamTransferError` codes its callers already handle.
 *
 * `fetchFn` is injectable so tests never reach the network.
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { StreamTransferError, uploadStreamToS3, type StreamUploadResult } from './s3-stream-upload.js';
import {
    SAFE_FETCH_MAX_REDIRECTS,
    SafeFetchError,
    injectedTransport,
    isHostAllowed as safeIsHostAllowed,
    safeBodyChunks,
    safeFetch,
} from './safe-fetch.js';

const logger = new Logger({ serviceName: 'models-s3-stream-copy' });

/**
 * Default budget for one copy, from the first request to the last byte in S3.
 *
 * Five minutes is a 2 GB stem at ~7 MB/s. A caller with less time left in its own
 * invocation passes a smaller budget, so the copy fails as a retryable timeout it
 * can requeue on, rather than dying with the Lambda half way through.
 */
export const STREAM_COPY_TIMEOUT_MS = 5 * 60 * 1000;

/** Redirects followed before the link is refused. */
export const STREAM_COPY_MAX_REDIRECTS = SAFE_FETCH_MAX_REDIRECTS;

/** Injectable for tests. */
let fetchFn: typeof globalThis.fetch = globalThis.fetch;

/** Visible for testing — inject a mock fetch. */
export function _setStreamCopyFetchFn(fn: typeof globalThis.fetch): void {
    fetchFn = fn;
}

/** Reset to the real fetch. */
export function _resetStreamCopyFetchFn(): void {
    fetchFn = globalThis.fetch;
}

// ─── Host allowlist ───────────────────────────────────────────────────

/**
 * Whether `hostname` is on the allowlist.
 *
 * An entry is either an exact hostname (`cdn.audioshake.ai` admits that host
 * only) or a domain with a leading dot (`.audioshake.ai`), which admits every
 * subdomain AND the bare domain itself. The bare domain is included on purpose:
 * an operator who writes `.audioshake.ai` means "AudioShake's domain", and a
 * provider that moves a link from a subdomain to the apex should not turn into a
 * failed job. The match is on whole labels, so `.audioshake.ai` does not admit
 * `evilaudioshake.ai`. An empty allowlist admits nothing.
 */
export function isHostAllowed(hostname: string, allowedHosts: readonly string[]): boolean {
    return safeIsHostAllowed(hostname, allowedHosts);
}

// ─── Failures ─────────────────────────────────────────────────────────

/** A non-2xx answer, classified by its status. */
function statusError(status: number, host: string): StreamTransferError {
    if (status >= 500 || status === 429) {
        return new StreamTransferError(`The artifact link on ${host} answered ${status}`, {
            code: 'ARTIFACT_FETCH_FAILED',
            retryable: true,
            upstreamStatus: status,
        });
    }
    const expired = status === 403;
    return new StreamTransferError(
        `The artifact link on ${host} answered ${status}` +
            (expired ? '; a presigned link answers 403 once it expires, so re-read the source for a fresh link' : ''),
        { code: 'ARTIFACT_FETCH_REJECTED', retryable: false, upstreamStatus: status, expired },
    );
}

/**
 * The shared fetch's refusal, in this module's vocabulary. The message is kept:
 * it names the host and the rule, never the URL.
 */
function toStreamError(error: SafeFetchError): StreamTransferError {
    switch (error.code) {
        case 'URL_INVALID':
        case 'SCHEME_NOT_ALLOWED':
        case 'CREDENTIALS_IN_URL':
        case 'HOST_NOT_ALLOWED':
        case 'ADDRESS_NOT_ALLOWED':
            if (error.code === 'HOST_NOT_ALLOWED' || error.code === 'ADDRESS_NOT_ALLOWED') {
                logger.warn('Refused an artifact link', { host: error.host, code: error.code });
            }
            return new StreamTransferError(`The artifact link was refused: ${error.message}`, {
                code: 'ARTIFACT_HOST_NOT_ALLOWED',
                retryable: false,
            });
        case 'TOO_MANY_REDIRECTS':
        case 'REDIRECT_WITHOUT_LOCATION':
            return new StreamTransferError(`The artifact link was refused: ${error.message}`, {
                code: 'ARTIFACT_FETCH_REJECTED',
                retryable: false,
                upstreamStatus: error.upstreamStatus,
            });
        case 'TOO_LARGE':
            return new StreamTransferError(`The artifact is too large: ${error.message}`, {
                code: 'ARTIFACT_TOO_LARGE',
                retryable: false,
                upstreamStatus: error.upstreamStatus,
            });
        case 'HTTP_STATUS':
            return statusError(error.upstreamStatus ?? 502, error.host ?? 'the artifact host');
        default:
            // TIMEOUT, TRANSPORT_FAILED, DNS_FAILED, CONTENT_TYPE_NOT_ALLOWED (unused here).
            return new StreamTransferError(error.message.replace(/^Fetching from/, 'Copying the artifact from'), {
                code: 'ARTIFACT_FETCH_FAILED',
                retryable: error.retryable,
            });
    }
}

// ─── Transfer ─────────────────────────────────────────────────────────

/** Chunks of the body with shared-fetch failures already in this module's vocabulary. */
async function* mappedChunks(source: AsyncGenerator<Uint8Array>): AsyncGenerator<Uint8Array> {
    try {
        yield* source;
    } catch (error) {
        throw error instanceof SafeFetchError ? toStreamError(error) : error;
    }
}

/**
 * Stream the artifact at `url` into `s3://bucket/key`.
 *
 * @param args.allowedHosts - exact hostnames, or `.domain` entries admitting the
 *   domain and its subdomains (see {@link isHostAllowed})
 * @param args.maxBytes - refuse an artifact larger than this
 * @param args.contentType - stored instead of the response's `Content-Type`
 * @param args.timeoutMs - budget for the whole transfer, redirects and upload
 *   included; defaults to {@link STREAM_COPY_TIMEOUT_MS}
 * @returns where the object landed, with its size and sha256
 * @throws {StreamTransferError} for a refused link, a failed or rejected fetch, or
 *   an artifact over `maxBytes`. S3 failures propagate as the SDK raised them.
 */
export async function copyUrlToS3(args: {
    url: string;
    bucket: string;
    key: string;
    allowedHosts: readonly string[];
    maxBytes: number;
    contentType?: string;
    timeoutMs?: number;
}): Promise<StreamUploadResult> {
    const { bucket, key, allowedHosts, maxBytes } = args;
    if (!(Number.isFinite(maxBytes) && maxBytes >= 0)) {
        throw new RangeError('maxBytes must be a finite, non-negative number of bytes');
    }
    // Whole milliseconds: AbortSignal.timeout throws on a fraction, and a caller
    // deriving the budget from its remaining invocation time can easily pass one.
    const timeoutMs = Math.floor(args.timeoutMs ?? STREAM_COPY_TIMEOUT_MS);
    if (!(timeoutMs > 0)) throw new RangeError('timeoutMs must be at least one millisecond');

    let fetched;
    try {
        fetched = await safeFetch(args.url, {
            allowedHosts,
            maxBytes,
            timeoutMs,
            maxRedirects: STREAM_COPY_MAX_REDIRECTS,
            transport: injectedTransport(fetchFn),
        });
    } catch (error) {
        throw error instanceof SafeFetchError ? toStreamError(error) : error;
    }
    const { response, url, signal, redirects } = fetched;

    if (!response.ok) {
        await response.body?.cancel().catch(() => undefined);
        throw statusError(response.status, url.hostname);
    }

    const contentType = args.contentType ?? response.headers.get('content-type');
    let result: StreamUploadResult;
    try {
        result = await uploadStreamToS3({
            bucket,
            key,
            body: mappedChunks(safeBodyChunks(fetched)),
            contentType,
            maxBytes,
            signal,
        });
    } catch (error) {
        if (error instanceof StreamTransferError) throw error;
        if (error instanceof SafeFetchError) throw toStreamError(error);
        // The deadline fired while S3 was still receiving: the upload was aborted
        // by the same signal, and a later attempt can finish what this one could not.
        if (signal.aborted) {
            throw new StreamTransferError(
                `Copying the artifact from ${url.hostname} did not finish within ${timeoutMs} ms`,
                { code: 'ARTIFACT_FETCH_FAILED', retryable: true },
            );
        }
        throw error;
    }

    logger.info('Copied artifact to S3', {
        host: url.hostname,
        redirects,
        bucket,
        key,
        sizeBytes: result.sizeBytes,
        contentType: result.contentType,
    });
    return result;
}
