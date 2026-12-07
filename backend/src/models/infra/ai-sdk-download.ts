/**
 * The AI SDK's media download, routed through the shared safe fetch.
 *
 * When a prompt carries an image or file part by URL and the model cannot take the
 * URL itself, the AI SDK downloads it in this Lambda. The URL is caller-supplied, so
 * that download gets the same treatment as every other untrusted fetch here
 * (`safe-fetch.ts`): https only, public addresses only with the connection pinned,
 * re-validated redirects, a deadline, and a byte cap.
 *
 * The cap replaces the SDK default of 2 GiB with {@link AI_SDK_MEDIA_MAX_BYTES}
 * (25 MiB): the largest inline media any provider on this path accepts is Bedrock
 * Converse's 25 MB video, so anything bigger would be refused by the provider after
 * being downloaded and base64-inflated in memory. URLs the model supports natively
 * are passed through untouched (`null`), as the SDK's default does — the provider
 * fetches those from its own network.
 *
 */

import { DownloadError, type Experimental_DownloadFunction } from 'ai';
import { SafeFetchError, safeDownload } from './safe-fetch.js';

/** Largest media part the AI SDK may download into this Lambda. */
export const AI_SDK_MEDIA_MAX_BYTES = 25 * 1024 * 1024;

/** Deadline for one media part, from first request to last byte. */
export const AI_SDK_MEDIA_TIMEOUT_MS = 60_000;

/** Pass as `experimental_download` to `generateText` / `streamText`. */
export const safeAiSdkDownload: Experimental_DownloadFunction = (requests) =>
    Promise.all(
        requests.map(async ({ url, isUrlSupportedByModel }) => {
            if (isUrlSupportedByModel) return null;
            try {
                const downloaded = await safeDownload(url.toString(), {
                    maxBytes: AI_SDK_MEDIA_MAX_BYTES,
                    timeoutMs: AI_SDK_MEDIA_TIMEOUT_MS,
                });
                return {
                    data: new Uint8Array(downloaded.bytes),
                    mediaType: downloaded.contentType?.split(';')[0].trim() || undefined,
                };
            } catch (error) {
                if (!(error instanceof SafeFetchError)) throw error;
                // The origin only: a presigned query string is a bearer credential.
                throw new DownloadError({
                    url: url.origin,
                    statusCode: error.upstreamStatus,
                    message: `Could not download the media part from ${url.hostname}: ${error.message}`,
                    cause: error,
                });
            }
        }),
    );
