/**
 * TwelveLabs Pegasus on Amazon Bedrock — the request builder, transport and
 * normalizer.
 *
 * Distinct from `pegasus-adapter.ts`, which speaks the TwelveLabs SaaS API. The two
 * share the request model (`PegasusRequest`) and the result model (`PegasusResult`),
 * so everything after the transport — cost, the invocation record, the response
 * envelope, the analyze-video node — is one code path for both.
 *
 * What Bedrock's Pegasus 1.5 actually accepts was established by live probes
 * (2026-10-09), not only from the model card, and several facts differ from it:
 *
 *   - The model is `INFERENCE_PROFILE`-only (`us.` or `global.`), reached with
 *     `InvokeModel` / `InvokeModelWithResponseStream`. There is no asynchronous
 *     API: `StartAsyncInvoke` answers "doesn't support async inference". One call
 *     runs for the whole analysis — about six minutes for a two-hour programme
 *     with three segment definitions.
 *   - `mediaSource.s3Location` needs `bucketOwner`, the object must be in the
 *     Region the call is made from, and an object over 2 GiB is refused.
 *   - Unknown TOP-LEVEL keys are refused ("Extra inputs are not permitted"), but
 *     keys inside a segment definition are not validated: an unknown one is
 *     silently ignored. That is why per-definition `time_ranges` (accepted, not
 *     honoured) are refused here rather than passed through.
 *   - `min_segment_duration`, `max_segment_duration`, `start_time` and `end_time`
 *     are accepted at the top level and honoured.
 *   - `responseFormat` needs `type` (`json_schema` or `segment_definitions`); the
 *     documented `responseFormat.jsonSchema` alone is refused.
 *   - Reference images go in `prompt_v2.media_sources` (general) or a definition's
 *     `media_sources`, as `s3Location` or `base64String`.
 *   - A segment carries `start_sec` / `end_sec` and its fields at the top level,
 *     and `_definition_id` ONLY when the request had more than one definition.
 *   - A definition whose answer was cut off returns no segments, `stopReason:
 *     "stop"` (not `length`) and an entry in `definition_errors` —
 *     `JSON parse failed: Unterminated string …`. Treated as a failure here.
 *   - Streaming sends an empty keep-alive chunk about every 30 s and the whole
 *     segmentation answer in the last chunk, which keeps a long call's connection
 *     busy.
 *
 */

import {
    BedrockRuntimeClient,
    InvokeModelCommand,
    InvokeModelWithResponseStreamCommand,
} from '@aws-sdk/client-bedrock-runtime';
import { Logger } from '@aws-lambda-powertools/logger';
import { selectInferenceTarget, type InferenceRoute } from '../domain/inference-profile.js';
import type { PegasusSegmentDefinition as SegmentDefinition } from '../domain/prompt-ir.js';
import {
    analysisModeOf,
    MAX_REFERENCE_IMAGES,
    passCountOf,
    PegasusError,
    SEGMENTATION_DEFAULT_MAX_TOKENS,
    toSegmentField,
    type PegasusRequest,
    type PegasusResult,
    type PegasusSegment,
} from './pegasus-adapter.js';
import { SafeFetchError, safeDownload } from './safe-fetch.js';

const logger = new Logger({ serviceName: 'models-bedrock-pegasus' });

/** Bedrock's floor and ceiling for `maxOutputTokens`. */
export const BEDROCK_PEGASUS_MIN_OUTPUT_TOKENS = 512;
export const BEDROCK_PEGASUS_MAX_OUTPUT_TOKENS = 98_304;

/** The longest video (or analysis window) one request may cover, in seconds. */
export const BEDROCK_PEGASUS_MAX_SECONDS = 2 * 60 * 60;

/** The largest S3 object Bedrock will read for Pegasus (verified: 2,147,483,648 bytes). */
export const BEDROCK_PEGASUS_MAX_OBJECT_BYTES = 2 * 1024 ** 3;

/** A reference image fetched over HTTPS and sent inline. */
const MAX_INLINE_IMAGE_BYTES = 5 * 1024 * 1024;

/** Below this much remaining budget a call is not started at all. */
const MIN_CALL_BUDGET_MS = 5_000;

/** One segment definition Bedrock could not complete. */
export interface PegasusDefinitionError {
    definition: string | null;
    error: string;
    chunkStartSec: number | null;
    chunkEndSec: number | null;
}

/** The normalized answer plus what only the Bedrock transport knows. */
export interface BedrockPegasusResult extends PegasusResult {
    /** The id actually sent to Bedrock (an inference-profile id). */
    invokedModelId: string;
    inferenceRoute: InferenceRoute;
    /** False when Bedrock reported no count; the usage must then be left absent, not 0. */
    inputTokensMeasured: boolean;
    outputTokensMeasured: boolean;
    /** The `maxOutputTokens` sent, when one was. */
    maxOutputTokens?: number;
}

export interface BedrockPegasusCall {
    request: PegasusRequest;
    /** Account that owns the media buckets; Bedrock requires it on every S3 location. */
    bucketOwner: string | undefined;
    /** Epoch milliseconds by which the call must have been abandoned. */
    deadlineAt: number;
    /** Use InvokeModelWithResponseStream (long calls: keeps the connection busy). */
    stream: boolean;
    /** Duration of the video, when the caller knows it, for the length guard. */
    mediaDurationSec?: number;
}

// ─── Transport ────────────────────────────────────────────────────────

/**
 * One client per Region, with SDK retries OFF.
 *
 * A Pegasus call can run for minutes and is billed per second of video; the SDK's
 * default three attempts would silently re-send it after a socket error or a 5xx,
 * paying twice for one answer. Throttling is retried at the job layer instead,
 * where a re-drive is cheap and bounded.
 */
const clients = new Map<string, BedrockRuntimeClient>();
let injectedClient: BedrockRuntimeClient | null = null;

function getClient(region: string): BedrockRuntimeClient {
    if (injectedClient) return injectedClient;
    const resolved = region || process.env.AWS_REGION || 'us-east-1';
    let client = clients.get(resolved);
    if (!client) {
        client = new BedrockRuntimeClient({ region: resolved, maxAttempts: 1 });
        clients.set(resolved, client);
    }
    return client;
}

/** Visible for testing. @internal */
export function _setBedrockPegasusClient(client: BedrockRuntimeClient | null): void {
    injectedClient = client;
    clients.clear();
}

/** A test double for the reference-image fetch, or null for the real (pinned) one. */
let fetchOverride: typeof globalThis.fetch | null = null;

/** Visible for testing. @internal */
export function _setBedrockPegasusFetch(fn: typeof globalThis.fetch | null): void {
    fetchOverride = fn;
}

// ─── Request ──────────────────────────────────────────────────────────

function s3Location(uri: string, bucketOwner: string | undefined): Record<string, unknown> {
    if (!bucketOwner) {
        // Refused here rather than sent: Bedrock reports a missing owner as a schema
        // failure of the whole request, which names no configuration to fix.
        throw new PegasusError(
            'MEDIA_BUCKET_OWNER_ACCOUNT_ID is not configured for the Models Service, so the ' +
                'video cannot be described to Amazon Bedrock (s3Location requires bucketOwner)',
            500,
            false,
            'PEGASUS_CONFIGURATION',
        );
    }
    return { s3Location: { uri, bucketOwner } };
}

async function referenceImage(
    source: { name: string; url: string },
    bucketOwner: string | undefined,
): Promise<Record<string, unknown>> {
    if (source.url.startsWith('s3://')) {
        return { name: source.name, media_type: 'image', ...s3Location(source.url, bucketOwner) };
    }
    if (!/^https:\/\//i.test(source.url)) {
        throw new PegasusError(
            `Reference image '${source.name}' must be an s3:// URI or an https URL`,
            422,
            false,
            'PEGASUS_MEDIA_SOURCE_UNSUPPORTED',
        );
    }
    // An https reference (a presigned asset URL, an external portrait) cannot be an
    // s3Location, so it is fetched and sent inline — verified accepted by Bedrock.
    // The URL is caller-supplied, so it goes through the shared safe fetch: public
    // addresses only with the connection pinned, re-validated redirects, a deadline
    // and the inline-image cap enforced while streaming.
    let bytes: Uint8Array;
    try {
        const override = fetchOverride;
        const downloaded = await safeDownload(source.url, {
            maxBytes: MAX_INLINE_IMAGE_BYTES,
            timeoutMs: 10_000,
            ...(override ? { transport: (url, init) => override(url, init) } : {}),
        });
        bytes = new Uint8Array(downloaded.bytes);
    } catch (error) {
        if (!(error instanceof SafeFetchError)) throw error;
        if (error.code === 'TOO_LARGE') {
            throw new PegasusError(
                `Reference image '${source.name}' is larger than ${MAX_INLINE_IMAGE_BYTES} bytes; ` +
                    'inline images are limited to that size. Reference it by s3:// URI instead.',
                422,
                false,
                'PEGASUS_MEDIA_SOURCE_UNSUPPORTED',
            );
        }
        throw new PegasusError(
            error.code === 'HTTP_STATUS'
                ? `Reference image '${source.name}' could not be read (HTTP ${error.upstreamStatus})`
                : `Reference image '${source.name}' could not be read: ${error.message}`,
            422,
            false,
            'PEGASUS_MEDIA_SOURCE_UNSUPPORTED',
        );
    }
    return {
        name: source.name,
        media_type: 'image',
        base64String: Buffer.from(bytes).toString('base64'),
    };
}

function clampOutputTokens(maxTokens: number): number {
    return Math.min(
        BEDROCK_PEGASUS_MAX_OUTPUT_TOKENS,
        Math.max(BEDROCK_PEGASUS_MIN_OUTPUT_TOKENS, Math.floor(maxTokens)),
    );
}

/** A definition's range as `[start, end]` seconds, or null when it is not two numbers. */
function rangeOf(range: Record<string, unknown>): [number, number] | null {
    const start = range.start_time ?? range.startTime ?? range.start ?? range.start_sec;
    const end = range.end_time ?? range.endTime ?? range.end ?? range.end_sec;
    return typeof start === 'number' && typeof end === 'number' ? [start, end] : null;
}

/**
 * Fold per-definition time ranges into the request-level window, or refuse them.
 *
 * Bedrock accepts `time_ranges` inside a definition but ignores it (verified: the
 * answer covered the whole clip), so passing it through would analyse — and bill —
 * spans the author excluded. When every definition names the SAME single range it
 * is exactly a request-level window, which Bedrock does honour; anything else is
 * refused with the reason.
 */
function windowFromDefinitionRanges(
    definitions: readonly SegmentDefinition[],
    request: PegasusRequest,
): [number, number] | null {
    const withRanges = definitions.filter((d) => (d.timeRanges ?? []).length > 0);
    if (withRanges.length === 0) return null;
    const ranges = definitions.map((d) => (d.timeRanges ?? []).map(rangeOf));
    const first = ranges[0]?.[0];
    const shared =
        first !== null &&
        first !== undefined &&
        ranges.every((r) => r.length === 1 && r[0] !== null && r[0][0] === first[0] && r[0][1] === first[1]);
    if (!shared || request.startTime !== undefined || request.endTime !== undefined) {
        throw new PegasusError(
            'Pegasus on Amazon Bedrock does not support per-definition time ranges ' +
                `(${withRanges.map((d) => d.name).join(', ')}). Give every definition the same ` +
                'single range, or set the analysis window (analysisStartSec / analysisEndSec) instead.',
            422,
            false,
            'PEGASUS_UNSUPPORTED_PARAMETER',
        );
    }
    return first;
}

/**
 * Build the Bedrock request body.
 *
 * Exported so the shape is testable without a transport.
 *
 * @throws {PegasusError} on a mode conflict, an over-limit definition set, a media
 *   source Bedrock cannot read, or a parameter Bedrock does not support
 */
export async function buildBedrockPegasusBody(
    request: PegasusRequest,
    bucketOwner: string | undefined,
): Promise<{ body: Record<string, unknown>; maxOutputTokens?: number }> {
    const mode = analysisModeOf(request);

    if (request.temperature !== undefined && (request.temperature < 0 || request.temperature > 1)) {
        throw new PegasusError(
            `Pegasus on Amazon Bedrock accepts a temperature between 0 and 1; got ${request.temperature}`,
            422,
            false,
            'PEGASUS_UNSUPPORTED_PARAMETER',
        );
    }

    const video = request.mediaSources.find((source) => source.type === 'video');
    if (!video) {
        throw new PegasusError(
            request.videoId
                ? 'A TwelveLabs asset id cannot be analysed on Amazon Bedrock; pass input.videoS3Uri'
                : 'Pegasus requires a video: pass input.videoS3Uri',
            422,
            false,
            request.videoId ? 'PEGASUS_MEDIA_SOURCE_UNSUPPORTED' : 'PEGASUS_NO_VIDEO',
        );
    }
    if (!video.url.startsWith('s3://')) {
        throw new PegasusError(
            'Pegasus on Amazon Bedrock reads the video from S3 in the Region it is called from; ' +
                'pass input.videoS3Uri (an s3:// URI) rather than a URL',
            422,
            false,
            'PEGASUS_MEDIA_SOURCE_UNSUPPORTED',
        );
    }

    const imageSources = request.mediaSources.filter((source) => source.type === 'image');
    if (imageSources.length > MAX_REFERENCE_IMAGES) {
        throw new PegasusError(
            `Pegasus accepts at most ${MAX_REFERENCE_IMAGES} reference images; got ${imageSources.length}`,
            422,
            false,
            'PEGASUS_LIMIT_EXCEEDED',
        );
    }
    const images = await Promise.all(imageSources.map((source) => referenceImage(source, bucketOwner)));

    const body: Record<string, unknown> = {
        mediaSource: s3Location(video.url, bucketOwner),
        ...(request.temperature !== undefined ? { temperature: request.temperature } : {}),
    };

    if (mode === 'segments') {
        const definitions = request.segmentDefinitions ?? [];
        const window = windowFromDefinitionRanges(definitions, request);
        const maxOutputTokens = clampOutputTokens(request.maxTokens ?? SEGMENTATION_DEFAULT_MAX_TOKENS);
        body.analysis_mode = 'time_based_metadata';
        body.maxOutputTokens = maxOutputTokens;
        body.segment_definitions = definitions.map((definition) => ({
            id: definition.name,
            description: definition.prompt || definition.name,
            fields: Object.entries(definition.fields ?? {}).map(([name, spec]) => toSegmentField(name, spec)),
            ...(images.length ? { media_sources: images } : {}),
        }));
        const start = window ? window[0] : request.startTime;
        const end = window ? window[1] : request.endTime;
        if (start !== undefined) body.start_time = start;
        if (end !== undefined) body.end_time = end;
        if (request.minSegmentDuration !== undefined) body.min_segment_duration = request.minSegmentDuration;
        if (request.maxSegmentDuration !== undefined) body.max_segment_duration = request.maxSegmentDuration;
        return { body, maxOutputTokens };
    }

    if (images.length) {
        body.prompt_v2 = { input_text: request.prompt, media_sources: images };
    } else {
        body.inputPrompt = request.prompt;
    }
    if (request.startTime !== undefined) body.start_time = request.startTime;
    if (request.endTime !== undefined) body.end_time = request.endTime;
    if (request.responseSchema) {
        body.responseFormat = { type: 'json_schema', jsonSchema: request.responseSchema };
    }
    const maxOutputTokens =
        request.maxTokens !== undefined ? clampOutputTokens(request.maxTokens) : undefined;
    if (maxOutputTokens !== undefined) body.maxOutputTokens = maxOutputTokens;
    return { body, ...(maxOutputTokens !== undefined ? { maxOutputTokens } : {}) };
}

// ─── Response ─────────────────────────────────────────────────────────

/** Keys of a Bedrock segment that are bounds or labels rather than extracted fields. */
const SEGMENT_RESERVED_KEYS = new Set([
    'start_sec',
    'end_sec',
    'start_time',
    'end_time',
    'start',
    'end',
    '_definition_id',
    'definition_id',
]);

function seconds(value: unknown): number | null {
    if (typeof value === 'number') return Number.isFinite(value) ? value : null;
    if (typeof value === 'string') {
        const match = /^(\d+):(\d{2}):(\d{2}(?:\.\d+)?)$/.exec(value.trim());
        if (match) return Number(match[1]) * 3600 + Number(match[2]) * 60 + Number(match[3]);
        const numeric = Number(value);
        if (value.trim() !== '' && Number.isFinite(numeric)) return numeric;
    }
    return null;
}

function nonEmptyString(...values: unknown[]): string | null {
    for (const value of values) {
        if (typeof value === 'string' && value.trim()) return value;
    }
    return null;
}

function toSegment(raw: unknown, soleDefinition: string | null): PegasusSegment {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
        return { startSeconds: null, endSeconds: null, definitionName: soleDefinition, fields: {} };
    }
    const record = raw as Record<string, unknown>;
    const fields: Record<string, unknown> =
        record.metadata && typeof record.metadata === 'object' && !Array.isArray(record.metadata)
            ? { ...(record.metadata as Record<string, unknown>) }
            : Object.fromEntries(Object.entries(record).filter(([key]) => !SEGMENT_RESERVED_KEYS.has(key)));
    return {
        startSeconds: seconds(record.start_sec ?? record.start_time ?? record.start),
        endSeconds: seconds(record.end_sec ?? record.end_time ?? record.end),
        // `_definition_id` is present only when the request had more than one
        // definition; with one, every segment belongs to it.
        definitionName: nonEmptyString(record._definition_id, record.definition_id) ?? soleDefinition,
        fields,
    };
}

function definitionErrorsOf(body: Record<string, unknown>): PegasusDefinitionError[] {
    const raw = body.definition_errors;
    if (!Array.isArray(raw)) return [];
    return raw.map((entry) => {
        const record = entry && typeof entry === 'object' ? (entry as Record<string, unknown>) : {};
        return {
            definition: nonEmptyString(record.definition_id, record.id, record.name),
            error: nonEmptyString(record.error, record.message) ?? JSON.stringify(entry),
            chunkStartSec: seconds(record.chunk_start),
            chunkEndSec: seconds(record.chunk_end),
        };
    });
}

/**
 * Fold a Bedrock Pegasus body into {@link PegasusResult}.
 *
 * Exported for tests. `definitionNames` are the request's definitions in order —
 * needed because a single-definition answer carries no `_definition_id`.
 */
export function normalizeBedrockPegasusResponse(
    body: Record<string, unknown>,
    options: { mode: 'general' | 'segments'; definitionNames: readonly string[]; passCount: number },
): {
    result: PegasusResult;
    definitionErrors: PegasusDefinitionError[];
    inputTokensMeasured: boolean;
    outputTokensMeasured: boolean;
} {
    const soleDefinition = options.definitionNames.length === 1 ? options.definitionNames[0] : null;
    const segments =
        options.mode === 'segments' && Array.isArray(body.segments)
            ? body.segments.map((raw) => toSegment(raw, soleDefinition))
            : [];
    const message = body.message;
    const text =
        options.mode === 'general'
            ? typeof message === 'string'
                ? message
                : message === undefined || message === null
                  ? ''
                  : JSON.stringify(message)
            : '';
    const inputTokens = typeof body.input_tokens === 'number' ? body.input_tokens : null;
    const outputTokens = typeof body.output_tokens === 'number' ? body.output_tokens : null;
    return {
        result: {
            text,
            segments,
            usage: {
                promptTokens: inputTokens ?? 0,
                completionTokens: outputTokens ?? 0,
                totalTokens: (inputTokens ?? 0) + (outputTokens ?? 0),
            },
            passCount: options.passCount,
            finishReason: nonEmptyString(body.stopReason, body.finish_reason, body.finishReason),
            raw: body,
        },
        definitionErrors: definitionErrorsOf(body),
        inputTokensMeasured: inputTokens !== null,
        outputTokensMeasured: outputTokens !== null,
    };
}

/** Collect a streamed answer into one body: concatenated `message`, the last non-empty value of every other key. */
async function readStream(
    stream: AsyncIterable<Record<string, unknown>>,
): Promise<Record<string, unknown>> {
    let message = '';
    const merged: Record<string, unknown> = {};
    const segments: unknown[] = [];
    let metrics: Record<string, unknown> | undefined;
    for await (const event of stream) {
        const chunk = event.chunk as { bytes?: Uint8Array } | undefined;
        if (chunk?.bytes) {
            const piece = JSON.parse(new TextDecoder().decode(chunk.bytes)) as Record<string, unknown>;
            for (const [key, value] of Object.entries(piece)) {
                if (key === 'message') {
                    if (typeof value === 'string') message += value;
                } else if (key === 'amazon-bedrock-invocationMetrics') {
                    metrics = value as Record<string, unknown>;
                } else if (key === 'segments') {
                    if (Array.isArray(value)) segments.push(...value);
                } else if (value !== '' && value !== null && value !== undefined) {
                    merged[key] = value;
                }
            }
            continue;
        }
        // A modeled exception delivered as an event rather than thrown.
        const [name, detail] = Object.entries(event)[0] ?? [];
        if (name) {
            const error = new Error(
                (detail as { message?: string } | undefined)?.message ?? `Bedrock stream ${name}`,
            );
            error.name = name.charAt(0).toUpperCase() + name.slice(1);
            throw error;
        }
    }
    const body: Record<string, unknown> = { ...merged, message };
    if (segments.length > 0 || 'definition_errors' in merged) body.segments = segments;
    if (body.output_tokens === undefined && typeof metrics?.outputTokenCount === 'number') {
        body.output_tokens = metrics.outputTokenCount;
    }
    return body;
}

// ─── Errors ───────────────────────────────────────────────────────────

/** Map a Bedrock SDK failure onto the PegasusError the invocation layer understands. */
function toPegasusError(
    error: unknown,
    context: { region: string; modelId: string; budgetMs: number; aborted: boolean },
): unknown {
    if (error instanceof PegasusError) return error;
    const name = (error as { name?: string } | null)?.name ?? '';
    const message = (error as { message?: string } | null)?.message ?? String(error);
    const status = (error as { $metadata?: { httpStatusCode?: number } } | null)?.$metadata?.httpStatusCode;
    const said = message ? ` Bedrock said: ${message}` : '';

    if (context.aborted || name === 'AbortError' || name === 'TimeoutError') {
        return new PegasusError(
            `Pegasus on Amazon Bedrock did not finish within the ${Math.round(context.budgetMs / 1000)} s ` +
                'this call could run. Analyse a shorter window, or split the segment definitions across runs.',
            504,
            false,
            'PEGASUS_TIMEOUT',
        );
    }
    switch (name) {
        case 'ValidationException':
            if (/different region/i.test(message)) {
                return new PegasusError(
                    `The video must be in an S3 bucket in ${context.region}, the Region this deployment ` +
                        `calls Amazon Bedrock from.${said}`,
                    422,
                    false,
                    'PEGASUS_MEDIA_REGION_MISMATCH',
                );
            }
            if (/input size|exceeded the quota|payload/i.test(message)) {
                return new PegasusError(
                    'Pegasus on Amazon Bedrock reads videos under 2 GiB, and this one is larger. Analyse a ' +
                        `smaller representation of the asset (a lower-bitrate proxy).${said}`,
                    422,
                    false,
                    'PEGASUS_MEDIA_TOO_LARGE',
                );
            }
            if (/on-demand throughput|model identifier is invalid|inference profile/i.test(message)) {
                return new PegasusError(
                    `Amazon Bedrock offers no usable inference profile for ${context.modelId} in ` +
                        `${context.region}. Re-sync the Bedrock provider so its profiles are recorded.${said}`,
                    422,
                    false,
                    'INFERENCE_PROFILE_UNAVAILABLE',
                );
            }
            // Checked before the length rule: Bedrock's wording ("Unprocessable video,
            // please check the video codec or duration") mentions duration, and it was
            // reported as too long for a 55-minute file Bedrock read fine in halves.
            if (/unprocessable video/i.test(message)) {
                return new PegasusError(
                    `Amazon Bedrock could not process this video for Pegasus. It can succeed on a ` +
                        `shorter window of the same file: set windowSeconds on Analyze Video.${said}`,
                    422,
                    false,
                    'PEGASUS_MEDIA_UNPROCESSABLE',
                );
            }
            if (/duration|too long|longer than/i.test(message)) {
                return new PegasusError(
                    `Pegasus on Amazon Bedrock analyses at most two hours per request.${said}`,
                    422,
                    false,
                    'PEGASUS_MEDIA_TOO_LONG',
                );
            }
            return new PegasusError(
                `Amazon Bedrock refused the Pegasus request.${said}`,
                422,
                false,
                'PEGASUS_REQUEST_REJECTED',
            );
        case 'AccessDeniedException':
            return new PegasusError(
                'Amazon Bedrock denied the Pegasus call: check model access for TwelveLabs Pegasus, the ' +
                    `AWS Marketplace subscription, and that the Models Service can read the video.${said}`,
                403,
                false,
                'PEGASUS_ACCESS_DENIED',
            );
        case 'ResourceNotFoundException':
            return new PegasusError(
                `Amazon Bedrock has no ${context.modelId} in ${context.region}.${said}`,
                422,
                false,
                'INFERENCE_PROFILE_UNAVAILABLE',
            );
        case 'ThrottlingException':
        case 'ServiceQuotaExceededException':
        case 'TooManyRequestsException':
            return new PegasusError(
                `Amazon Bedrock is throttling Pegasus requests.${said}`,
                429,
                true,
                'PEGASUS_RATE_LIMITED',
            );
        case 'ServiceUnavailableException':
        case 'ModelNotReadyException':
            return new PegasusError(
                `Amazon Bedrock could not take the Pegasus request.${said}`,
                503,
                true,
                'PEGASUS_UNAVAILABLE',
            );
        case 'ModelTimeoutException':
            return new PegasusError(
                `Pegasus timed out inside Amazon Bedrock.${said}`,
                504,
                false,
                'PEGASUS_TIMEOUT',
            );
        case 'InternalServerException':
        case 'ModelErrorException':
        case 'ModelStreamErrorException':
            // Not retried automatically: the call may have run for minutes and been
            // billed, and nothing says a second identical pass would finish.
            return new PegasusError(
                `Pegasus failed inside Amazon Bedrock.${said}`,
                502,
                false,
                'PEGASUS_PROVIDER_ERROR',
            );
        default:
            if (status === 429) {
                return new PegasusError(`Amazon Bedrock is throttling Pegasus requests.${said}`, 429, true, 'PEGASUS_RATE_LIMITED');
            }
            return error;
    }
}

function failOnDefinitionErrors(errors: readonly PegasusDefinitionError[]): void {
    if (errors.length === 0) return;
    const truncated = errors.some((e) => /json parse|unterminated|expecting|truncat/i.test(e.error));
    const listed = errors
        .slice(0, 5)
        .map((e) => `${e.definition ?? '(unnamed)'}: ${e.error.slice(0, 200)}`)
        .join('; ');
    // A partial answer is not returned as a success: the lanes of the definitions that
    // failed would be written as empty, which reads as "nothing happened in the
    // programme". TwelveLabs' own platform fails a truncated segmentation the same way.
    throw new PegasusError(
        `Pegasus could not complete ${errors.length} segment definition(s) — ${listed}.` +
            (truncated
                ? ' The answer was cut off, most likely at the output-token limit: raise maxTokens ' +
                  `(up to ${BEDROCK_PEGASUS_MAX_OUTPUT_TOKENS}), split the definitions across runs, or analyse a shorter window.`
                : ''),
        422,
        false,
        'PEGASUS_DEFINITION_FAILED',
    );
}

// ─── Invoke ───────────────────────────────────────────────────────────

/**
 * Run one Pegasus analysis on Amazon Bedrock and return the normalized answer.
 *
 * @throws {PegasusError} for every refusal and provider failure, with a code the
 *   job layer maps (retryable only for throttling and unavailability, where nothing
 *   ran)
 */
export async function invokeBedrockPegasus(call: BedrockPegasusCall): Promise<BedrockPegasusResult> {
    const { request } = call;
    const model = request.model;
    const target = selectInferenceTarget(model);
    const mode = analysisModeOf(request);

    // The one length check that does not need Bedrock: refused before anything is billed.
    if (call.mediaDurationSec !== undefined) {
        const start = request.startTime ?? 0;
        const end = request.endTime ?? call.mediaDurationSec;
        if (end - start > BEDROCK_PEGASUS_MAX_SECONDS) {
            throw new PegasusError(
                `Pegasus on Amazon Bedrock analyses at most two hours per request; this one covers ` +
                    `${Math.round(end - start)} s. Set analysisStartSec / analysisEndSec to analyse a window.`,
                422,
                false,
                'PEGASUS_MEDIA_TOO_LONG',
            );
        }
    }

    const { body, maxOutputTokens } = await buildBedrockPegasusBody(request, call.bucketOwner);
    const budgetMs = call.deadlineAt - Date.now();
    if (budgetMs < MIN_CALL_BUDGET_MS) {
        throw new PegasusError(
            'Not enough time is left to start a Pegasus call on Amazon Bedrock',
            504,
            false,
            'PEGASUS_TIMEOUT',
        );
    }

    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), budgetMs);
    const passCount = passCountOf(request);
    const definitionNames = (request.segmentDefinitions ?? []).map((d) => d.name);
    logger.info('Invoking Pegasus on Amazon Bedrock', {
        modelId: target.id,
        route: target.route,
        mode,
        definitions: definitionNames.length,
        stream: call.stream,
        budgetMs,
    });

    let parsed: Record<string, unknown>;
    try {
        const client = getClient(model.region);
        const input = {
            modelId: target.id,
            body: new TextEncoder().encode(JSON.stringify(body)),
            contentType: 'application/json',
            accept: 'application/json',
        };
        if (call.stream) {
            const response = await client.send(new InvokeModelWithResponseStreamCommand(input), {
                abortSignal: controller.signal,
            });
            parsed = await readStream(
                (response.body ?? []) as unknown as AsyncIterable<Record<string, unknown>>,
            );
        } else {
            const response = await client.send(new InvokeModelCommand(input), {
                abortSignal: controller.signal,
            });
            parsed = JSON.parse(new TextDecoder().decode(response.body)) as Record<string, unknown>;
        }
    } catch (error) {
        throw toPegasusError(error, {
            region: model.region,
            modelId: target.id,
            budgetMs,
            aborted: controller.signal.aborted,
        });
    } finally {
        clearTimeout(timer);
    }

    const normalized = normalizeBedrockPegasusResponse(parsed, {
        mode,
        definitionNames,
        passCount,
    });
    failOnDefinitionErrors(normalized.definitionErrors);

    return {
        ...normalized.result,
        invokedModelId: target.id,
        inferenceRoute: target.route,
        inputTokensMeasured: normalized.inputTokensMeasured,
        outputTokensMeasured: normalized.outputTokensMeasured,
        ...(maxOutputTokens !== undefined ? { maxOutputTokens } : {}),
    };
}
