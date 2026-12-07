/**
 * Meta Muse Image (`muse-image-*`) over the Responses API in background mode.
 *
 * Contract, from dev.meta.ai (image-generation, protocols/responses,
 * pricing-rate-limits, error-handling, file-handling):
 *
 * - `POST /v1/responses` with `background: true` returns at once with
 *   `status: "queued"` and an `id`; `GET /v1/responses/{id}` reads it until
 *   `completed` | `failed` | `cancelled` | `incomplete`;
 *   `POST /v1/responses/{id}/cancel` cancels it. Meta has no webhooks, so the job
 *   is woken only by the backstop poll.
 * - The image is base64 in `output[].result` of each `image_generation_call` item.
 * - A background body is capped at 1 MiB (413), so a reference image is uploaded
 *   to the Files API (`purpose=user_data`, expiring after an hour) and referenced by
 *   `file_id` rather than inlined.
 * - Muse Image is agentic: by default it searches the web, searches images and runs
 *   code before rendering. Here every one of those tools is OFF unless the request
 *   opts in (`options.tools.{webSearch,imageSearch,shell}`), so a tenant's prompt
 *   does not drive live web lookups without someone deciding it should.
 * - Abuse attribution: a pseudonymous `safety_identifier` (domain/end-user.ts).
 * - Limits: 429 (rate, or the 600/min background-submission cap) and 503
 *   (`service_overloaded`, `backend_unavailable`) carry `Retry-After`; both park
 *   the job as throttled. $0.01 per returned image; failed or filtered images free.
 * - No idempotency key exists: the response id is saved the moment Meta accepts a
 *   request, and only a lost create call can lead to a second generation.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import type { ProviderCredentials, ResolvedModel } from '../domain/models.js';
import { endUserFields } from '../domain/end-user.js';
import {
    MediaGenerationError,
    retryAfterSeconds,
    type MediaGenerationResult,
} from './fal-media-adapter.js';

const logger = new Logger({ serviceName: 'models-meta-image' });

const META_BASE = 'https://api.meta.ai/v1';
const META_HOST = 'api.meta.ai';
/** Reference images expire from Meta's file store after an hour (the minimum). */
const INPUT_FILE_TTL_SECONDS = 3600;

let fetchFn: typeof globalThis.fetch = globalThis.fetch;
export function _setFetchFn(fn: typeof globalThis.fetch): void {
    fetchFn = fn;
}
export function _resetFetchFn(): void {
    fetchFn = globalThis.fetch;
}

/** Tools Muse Image may use. All default to false here (opt-in). */
export interface MetaImageTools {
    webSearch?: boolean;
    imageSearch?: boolean;
    shell?: boolean;
}

export interface MetaImageInput {
    prompt: string;
    /** Reference images, as bytes (uploaded to the Files API before submitting). */
    images?: { bytes: Uint8Array; contentType: string }[];
    /** `WxH`; sets the aspect ratio only (output resolution is fixed). */
    size?: string;
    reasoningStrength?: 'low' | 'high';
    outputFormat?: 'webp' | 'png' | 'jpeg';
    tools?: MetaImageTools;
    /** For the pseudonymous `safety_identifier`. */
    tenantId: string;
    userId?: string | null;
}

export interface MetaImageHandle {
    requestId: string;
    statusUrl: string;
    cancelUrl: string;
}

function base(credentials: ProviderCredentials | undefined): string {
    return (credentials?.endpoint ?? META_BASE).replace(/\/+$/, '');
}

function apiKeyOf(credentials: ProviderCredentials | undefined): string {
    if (!credentials?.apiKey) {
        throw new MediaGenerationError(
            'Meta provider requires an API key from the Integration Service',
            {
                statusCode: 422,
            },
        );
    }
    return credentials.apiKey;
}

/** The status/cancel URLs carry the key; only ever send it to Meta's own host. */
function assertMetaUrl(raw: string, credentials: ProviderCredentials | undefined): string {
    const url = new URL(raw);
    const allowed = new URL(base(credentials)).host;
    if (url.protocol !== 'https:' || (url.host !== allowed && url.host !== META_HOST)) {
        throw new MediaGenerationError(`Meta URL is not on ${allowed}`);
    }
    return url.toString();
}

/** Classify a non-2xx from Meta into the media error contract. */
function metaError(what: string, response: Response, raw: string): MediaGenerationError {
    let code = '';
    let message = raw.slice(0, 300);
    try {
        const body = JSON.parse(raw) as { error?: { code?: string; message?: string } };
        code = body.error?.code ?? '';
        message = body.error?.message ?? message;
    } catch {
        // not JSON
    }
    const status = response.status;
    const throttled =
        status === 429 ||
        (status === 503 &&
            ['service_overloaded', 'backend_unavailable', 'server_shutting_down', ''].includes(
                code,
            ));
    return new MediaGenerationError(
        `Meta ${what} returned ${status}${code ? ` (${code})` : ''}: ${message}`,
        {
            statusCode: status,
            throttled,
            retryable: throttled || status >= 500,
            retryAfterSeconds: retryAfterSeconds(response),
        },
    );
}

async function metaFetch(
    url: string,
    init: RequestInit,
    what: string,
): Promise<Record<string, unknown>> {
    let response: Response;
    try {
        response = await fetchFn(url, init);
    } catch (err) {
        throw new MediaGenerationError(`Meta ${what} failed: ${String(err)}`, { retryable: true });
    }
    const raw = await response.text();
    if (!response.ok) throw metaError(what, response, raw);
    try {
        return JSON.parse(raw) as Record<string, unknown>;
    } catch {
        throw new MediaGenerationError(`Meta ${what} returned non-JSON: ${raw.slice(0, 200)}`);
    }
}

/** Upload one reference image; returns its `file_id`. */
export async function uploadMetaInputImage(
    credentials: ProviderCredentials | undefined,
    image: { bytes: Uint8Array; contentType: string },
): Promise<string> {
    const form = new FormData();
    // Field order matters for latency (docs: send purpose and expires_after first).
    form.append('purpose', 'user_data');
    form.append('expires_after[anchor]', 'created_at');
    form.append('expires_after[seconds]', String(INPUT_FILE_TTL_SECONDS));
    const extension = image.contentType.split('/')[1]?.split(';')[0] || 'png';
    form.append(
        'file',
        new Blob([image.bytes as Uint8Array<ArrayBuffer>], { type: image.contentType }),
        `input.${extension}`,
    );
    const body = await metaFetch(
        `${base(credentials)}/files`,
        {
            method: 'POST',
            headers: { Authorization: `Bearer ${apiKeyOf(credentials)}` },
            body: form,
        },
        'file upload',
    );
    if (typeof body.id !== 'string')
        throw new MediaGenerationError('Meta file upload returned no id');
    return body.id;
}

/** The `image_generation` tool block: every built-in tool off unless opted in. */
export function imageGenerationTool(input: MetaImageInput): Record<string, unknown> {
    return {
        type: 'image_generation',
        enable_web_search: input.tools?.webSearch === true,
        enable_image_search: input.tools?.imageSearch === true,
        enable_shell: input.tools?.shell === true,
        ...(input.reasoningStrength ? { reasoning_strength: input.reasoningStrength } : {}),
        ...(input.size ? { size: input.size } : {}),
        ...(input.outputFormat ? { output_format: input.outputFormat } : {}),
    };
}

/** Submit in background mode. Returns as soon as Meta accepts (`queued`). */
export async function submitMetaImage(
    resolvedModel: ResolvedModel,
    credentials: ProviderCredentials | undefined,
    input: MetaImageInput,
): Promise<MetaImageHandle> {
    const fileIds: string[] = [];
    for (const image of input.images ?? []) {
        fileIds.push(await uploadMetaInputImage(credentials, image));
    }
    const content: Record<string, unknown>[] = [
        { type: 'input_text', text: input.prompt },
        ...fileIds.map((id) => ({ type: 'input_image', file_id: id })),
    ];
    const body = {
        model: resolvedModel.providerModelId,
        background: true,
        input: [{ role: 'user', content }],
        tools: [imageGenerationTool(input)],
        ...endUserFields('meta', 'responses', input.tenantId, input.userId),
    };
    logger.info('Submitting Muse Image (background)', {
        model: resolvedModel.providerModelId,
        referenceImages: fileIds.length,
        tools: body.tools[0],
    });
    const created = await metaFetch(
        `${base(credentials)}/responses`,
        {
            method: 'POST',
            headers: {
                Authorization: `Bearer ${apiKeyOf(credentials)}`,
                'Content-Type': 'application/json',
            },
            body: JSON.stringify(body),
        },
        'background submit',
    );
    const id = created.id;
    if (typeof id !== 'string' || !id) {
        throw new MediaGenerationError('Meta background submit returned no response id');
    }
    return {
        requestId: id,
        statusUrl: `${base(credentials)}/responses/${encodeURIComponent(id)}`,
        cancelUrl: `${base(credentials)}/responses/${encodeURIComponent(id)}/cancel`,
    };
}

/** Content type from the first bytes of a base64 image, or null. */
export function sniffImageType(b64: string): string | null {
    const head = Buffer.from(b64.slice(0, 24), 'base64');
    if (head[0] === 0x89 && head[1] === 0x50 && head[2] === 0x4e && head[3] === 0x47)
        return 'image/png';
    if (head[0] === 0xff && head[1] === 0xd8) return 'image/jpeg';
    if (
        head.subarray(0, 4).toString('ascii') === 'RIFF' &&
        head.subarray(8, 12).toString('ascii') === 'WEBP'
    ) {
        return 'image/webp';
    }
    return null;
}

/** Pull images out of a completed response. */
export function normalizeMetaImageResponse(
    body: Record<string, unknown>,
    outputFormat: string = 'webp',
): MediaGenerationResult {
    const output = Array.isArray(body.output) ? (body.output as Record<string, unknown>[]) : [];
    const items = output
        .filter(
            (o) => o.type === 'image_generation_call' && typeof o.result === 'string' && o.result,
        )
        .map((o) => {
            // The bytes say what they are; the requested format is only a fallback
            // (a later pickup does not know what the submit asked for).
            const contentType =
                sniffImageType(o.result as string) ??
                `image/${(typeof o.output_format === 'string' ? o.output_format : outputFormat).replace('jpg', 'jpeg')}`;
            return {
                // The bytes travel as a data URI only in memory: the storage step
                // decodes it and never records it as a provider URL.
                url: `data:${contentType};base64,${o.result as string}`,
                contentType,
                width: null,
                height: null,
                durationSeconds: null,
                sizeBytes: null,
            };
        });
    if (items.length === 0) {
        throw new MediaGenerationError(
            'Muse Image completed without an image (it may have been removed by safety filtering; not billed)',
            { statusCode: 422 },
        );
    }
    const reasoning = output.find((o) => o.type === 'reasoning') as
        | { summary?: { text?: string }[] }
        | undefined;
    return {
        kind: 'image',
        items,
        metadata: {
            responseId: body.id,
            ...(reasoning?.summary?.length
                ? {
                      summary: reasoning.summary
                          .map((s) => s.text)
                          .filter(Boolean)
                          .join(' '),
                  }
                : {}),
            ...(body.usage ? { tokenUsage: body.usage } : {}),
        },
    };
}

export type MetaImageCheck =
    | { state: 'pending'; status: string }
    | { state: 'done'; result: MediaGenerationResult };

/** One read of a background response. */
export async function checkMetaImage(
    credentials: ProviderCredentials | undefined,
    handle: MetaImageHandle,
    outputFormat?: string,
): Promise<MetaImageCheck> {
    const body = await metaFetch(
        assertMetaUrl(handle.statusUrl, credentials),
        { method: 'GET', headers: { Authorization: `Bearer ${apiKeyOf(credentials)}` } },
        'response read',
    );
    const status = String(body.status ?? '');
    if (status === 'queued' || status === 'in_progress') return { state: 'pending', status };
    if (status === 'completed')
        return { state: 'done', result: normalizeMetaImageResponse(body, outputFormat) };
    const error = (body.error ?? body.incomplete_details ?? {}) as {
        code?: string;
        message?: string;
        reason?: string;
    };
    throw new MediaGenerationError(
        `Muse Image response ${handle.requestId} ended '${status}': ` +
            `${error.message ?? error.reason ?? error.code ?? 'no detail'}`,
        { statusCode: error.code === 'content_policy_violation' ? 422 : 502 },
    );
}

/** Cancel a background response. Best-effort: never fails the caller. */
export async function cancelMetaImage(
    credentials: ProviderCredentials | undefined,
    handle: MetaImageHandle,
): Promise<void> {
    try {
        await metaFetch(
            assertMetaUrl(handle.cancelUrl, credentials),
            { method: 'POST', headers: { Authorization: `Bearer ${apiKeyOf(credentials)}` } },
            'cancel',
        );
    } catch (err) {
        logger.info('Meta cancel not accepted; ignoring', {
            requestId: handle.requestId,
            error: err instanceof Error ? err.message : String(err),
        });
    }
}
