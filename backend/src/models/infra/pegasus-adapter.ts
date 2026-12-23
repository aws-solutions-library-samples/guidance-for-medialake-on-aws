/**
 * TwelveLabs Pegasus adapter — video understanding and time-coded segmentation
 * against the TwelveLabs SaaS API (v1.3).
 *
 * Pegasus does not fit `toAiSdkModel`. It has no messages array, no roles, and no
 * tool protocol: it takes one video, one prompt (optionally with reference
 * images), and — for segmentation — a list of segment definitions. So this is a
 * direct HTTP adapter over `twelvelabs-client.ts`, the same precedent
 * `transcription-adapters.ts` set for fal.
 *
 * Two request shapes, mutually exclusive, and they reach DIFFERENT endpoints:
 *
 *   - **General analysis** (`prompt` / `prompt_v2`) — one answer over the whole
 *     asset. Synchronous `POST /analyze` (≤ 1 hour of video), or an async task.
 *   - **Segmentation** (`analysis_mode: time_based_metadata`) — an array of
 *     segment definitions, each billed as an INDEPENDENT FULL PASS over the
 *     media, answered as `{definitionId: [{start_time, end_time, metadata}]}`.
 *     TwelveLabs serves this ONLY as an async task (`POST /analyze/tasks`, then
 *     `GET /analyze/tasks/{id}`), so an inline request for it is refused with
 *     `PEGASUS_ASYNC_REQUIRED` before anything is billed.
 *
 * The 20/20/100 hard limits are re-checked here even though the Prompt Service
 * validates them at publish: a segment definition array can also arrive from a
 * caller that never went through a stored prompt, and TwelveLabs rejects an
 * over-limit request with an opaque 400.
 *
 * **twelvelabs-saas**
 */

import { Logger } from '@aws-lambda-powertools/logger';
import type { ProviderCredentials, ResolvedModel } from '../domain/models.js';
import type { PegasusSegmentDefinition as SegmentDefinition } from '../domain/prompt-ir.js';
import {
    _resetTwelveLabsFetchFn,
    _setTwelveLabsFetchFn,
    toFetchableUrl,
    twelveLabsRequest,
    TwelveLabsApiError,
} from './twelvelabs-client.js';

const logger = new Logger({ serviceName: 'models-pegasus' });

/**
 * Pegasus hard limits, mirroring the Prompt Service's `validation.py`.
 *
 * Duplicated deliberately rather than shared: the two services deploy
 * independently, and a limit the destination enforces must be checked at the
 * destination boundary. They are asserted equal by the round-trip test.
 */
export const MAX_SEGMENT_DEFINITIONS = 20;
export const MAX_ENUM_VALUES_PER_SEGMENT = 100;
export const MAX_FIELDS_PER_SEGMENT = 20;

/** Reference images a single prompt or definition may carry (TwelveLabs limit). */
export const MAX_REFERENCE_IMAGES = 4;

/**
 * Default `max_tokens` for segmentation.
 *
 * The Pegasus 1.5 output ceiling (98,304), as TwelveLabs recommends for segmentation
 * ("Prompt Engineering Techniques for Pegasus 1.5"): a segmentation task that
 * runs out of tokens FAILS with no partial output, and output is billed per token
 * produced, so the ceiling costs nothing a smaller cap would save. The limit applies
 * per segment definition, not per request.
 */
export const SEGMENTATION_DEFAULT_MAX_TOKENS = 98_304;

/** The field types TwelveLabs accepts on a segment definition. */
const SEGMENT_FIELD_TYPES = new Set(['string', 'boolean', 'number', 'integer', 'array', 'timestamp']);

/** Visible for testing — inject a mock fetch. */
export function _setFetchFn(fn: typeof globalThis.fetch): void {
    _setTwelveLabsFetchFn(fn);
}

/** Reset to the real fetch. */
export function _resetFetchFn(): void {
    _resetTwelveLabsFetchFn();
}

/**
 * A Pegasus call failed.
 *
 * `retryable` distinguishes "try another route" from "this request is wrong",
 * which is what lets the alias failover logic decide whether to advance.
 */
export class PegasusError extends Error {
    readonly statusCode: number;
    readonly retryable: boolean;
    readonly code: string;
    /** TwelveLabs' `Retry-After`, in seconds, when a refusal carried one. */
    readonly retryAfterSeconds?: number;

    constructor(
        message: string,
        statusCode: number,
        retryable: boolean,
        code = 'PEGASUS_ERROR',
        retryAfterSeconds?: number,
    ) {
        super(message);
        this.name = 'PegasusError';
        this.statusCode = statusCode;
        this.retryable = retryable;
        this.code = code;
        if (retryAfterSeconds !== undefined) this.retryAfterSeconds = retryAfterSeconds;
    }
}

/** A named media source Pegasus can reference as `<@name>` in the prompt. */
export interface PegasusMediaSource {
    name: string;
    /** An https URL or an s3:// URI; s3 is presigned before it leaves the service. */
    url: string;
    /** `video` for the asset under analysis, `image` for a reference entity. */
    type: 'video' | 'image';
}

export interface PegasusRequest {
    model: ResolvedModel;
    credentials: ProviderCredentials;
    /** The flattened prompt (general analysis). */
    prompt?: string;
    /** Segment definitions (`time_based_metadata`). */
    segmentDefinitions?: SegmentDefinition[];
    mediaSources: PegasusMediaSource[];
    /** A TwelveLabs asset id (from a direct or multipart upload). */
    videoId?: string;
    maxTokens?: number;
    temperature?: number;
    /** Analysis window, in seconds of the video's own timeline. */
    startTime?: number;
    endTime?: number;
    /** Segment length bounds, in seconds (segmentation only). */
    minSegmentDuration?: number;
    maxSegmentDuration?: number;
    /** JSON Schema for a structured general-analysis answer. */
    responseSchema?: Record<string, unknown>;
}

/** One time-coded result Pegasus returned. */
export interface PegasusSegment {
    /** Seconds from the start of the asset. */
    startSeconds: number | null;
    endSeconds: number | null;
    /** The definition that produced this segment, when in segment mode. */
    definitionName: string | null;
    /** The extracted fields, keys exactly as the definition declared them. */
    fields: Record<string, unknown>;
}

export interface PegasusResult {
    /** Free-text answer (general analysis); empty in segment mode. */
    text: string;
    segments: PegasusSegment[];
    usage: { promptTokens: number; completionTokens: number; totalTokens: number };
    /** How many full passes over the media this request billed. */
    passCount: number;
    /** `stop` or `length`; `length` means the answer was truncated. */
    finishReason: string | null;
    /** The raw provider body, retained for audit and for fields not yet mapped. */
    raw: unknown;
}

/** Status of an async analysis task, normalized. */
export type PegasusTaskStatus = 'pending' | 'processing' | 'ready' | 'failed';

export interface PegasusTaskState {
    taskId: string;
    status: PegasusTaskStatus;
    /** Present when `status` is `ready`. */
    result?: PegasusResult;
    /** Present when `status` is `failed`. */
    failureMessage?: string;
}

/**
 * Validate a segment-definition array against the Pegasus hard limits.
 *
 * Returned as a list rather than thrown one-at-a-time so an author fixing a
 * 20-definition contract sees every problem in one pass.
 */
export function validateSegmentDefinitions(definitions: SegmentDefinition[]): string[] {
    const errors: string[] = [];

    if (definitions.length > MAX_SEGMENT_DEFINITIONS) {
        errors.push(
            `${definitions.length} segment definitions exceeds the Pegasus limit of ${MAX_SEGMENT_DEFINITIONS}`,
        );
    }

    for (const definition of definitions) {
        const fields = definition.fields ?? {};
        const fieldNames = Object.keys(fields);
        if (fieldNames.length > MAX_FIELDS_PER_SEGMENT) {
            errors.push(
                `segment definition '${definition.name}' declares ${fieldNames.length} fields, above the limit of ${MAX_FIELDS_PER_SEGMENT}`,
            );
        }
        for (const [fieldName, spec] of Object.entries(fields)) {
            const enumValues = extractEnumValues(spec);
            if (enumValues !== null && enumValues.length > MAX_ENUM_VALUES_PER_SEGMENT) {
                errors.push(
                    `field '${definition.name}.${fieldName}' declares ${enumValues.length} enum values, above the limit of ${MAX_ENUM_VALUES_PER_SEGMENT}`,
                );
            }
        }
    }

    return errors;
}

/** The enum values a field spec declares, or null when it declares none. */
function extractEnumValues(spec: unknown): unknown[] | null {
    if (!spec || typeof spec !== 'object') return null;
    const record = spec as Record<string, unknown>;
    // Both spellings appear: JSON Schema uses `enum`, the older Pegasus field
    // syntax uses `values`.
    for (const key of ['enum', 'values']) {
        const candidate = record[key];
        if (Array.isArray(candidate)) return candidate;
    }
    return null;
}

/**
 * Convert one author-declared field into a TwelveLabs `SegmentField`.
 *
 * Authors write fields as a map (`{headline: {type, description}}`) because
 * that is the shape the Prompt Service stores and validates; TwelveLabs takes a
 * list with the name inside each entry. A bare string spec is read as the
 * field's description with type `string`, the common case for a quick draft.
 */
export function toSegmentField(name: string, spec: unknown): Record<string, unknown> {
    if (typeof spec === 'string') {
        return { name, type: 'string', description: spec };
    }
    const record = spec && typeof spec === 'object' ? (spec as Record<string, unknown>) : {};
    const declaredType = typeof record.type === 'string' ? record.type.toLowerCase() : 'string';
    const type = SEGMENT_FIELD_TYPES.has(declaredType) ? declaredType : 'string';
    const description =
        typeof record.description === 'string' && record.description.trim()
            ? record.description
            : name.replace(/[_-]+/g, ' ');

    const field: Record<string, unknown> = { name, type, description };
    const enumValues = extractEnumValues(record);
    if (enumValues && type !== 'timestamp') field.enum = enumValues.map(String);
    if (type === 'array') {
        const items = record.items as Record<string, unknown> | undefined;
        const itemType = typeof items?.type === 'string' ? items.type : 'string';
        field.items = { type: ['string', 'number', 'boolean', 'integer'].includes(itemType) ? itemType : 'string' };
    }
    if (type === 'timestamp') {
        field.format = typeof record.format === 'string' ? record.format : 'seconds';
    }
    return field;
}

/** Normalize a time range to TwelveLabs' `{start_time, end_time}`. */
function toTimeRange(range: Record<string, unknown>): Record<string, number> | null {
    const start = range.start_time ?? range.startTime ?? range.start ?? range.start_sec;
    const end = range.end_time ?? range.endTime ?? range.end ?? range.end_sec;
    if (typeof start !== 'number' || typeof end !== 'number') return null;
    return { start_time: start, end_time: end };
}

/** Mode of a request, with the conflict and limit checks applied. */
export function analysisModeOf(request: PegasusRequest): 'general' | 'segments' {
    const hasSegments = (request.segmentDefinitions?.length ?? 0) > 0;
    const hasPrompt = Boolean(request.prompt?.trim());

    // The two modes are exclusive at the API level. Sending both would let the
    // provider silently pick one, and the caller would be billed for a pass count
    // that does not match what it asked for.
    if (hasSegments && hasPrompt) {
        throw new PegasusError(
            'Pegasus accepts either a prompt (general analysis) or segment definitions (time_based_metadata), not both',
            422,
            false,
            'PEGASUS_MODE_CONFLICT',
        );
    }
    if (!hasSegments && !hasPrompt) {
        throw new PegasusError('Pegasus requires either a prompt or segment definitions', 422, false);
    }
    if (hasSegments) {
        const errors = validateSegmentDefinitions(request.segmentDefinitions ?? []);
        if (errors.length > 0) {
            throw new PegasusError(
                `Segment definitions violate Pegasus limits: ${errors.join('; ')}`,
                422,
                false,
                'PEGASUS_LIMIT_EXCEEDED',
            );
        }
        return 'segments';
    }
    return 'general';
}

/** How many full passes over the media a request bills. */
export function passCountOf(request: Pick<PegasusRequest, 'segmentDefinitions'>): number {
    const count = request.segmentDefinitions?.length ?? 0;
    return count > 0 ? count : 1;
}

/**
 * Build the TwelveLabs request body.
 *
 * Exported so the sync and async paths build exactly the same body, and so the
 * shape is testable without a transport.
 *
 * @throws {PegasusError} on a mode conflict, an over-limit definition set, or a
 *   request with no video
 */
export async function buildAnalyzeBody(request: PegasusRequest): Promise<Record<string, unknown>> {
    const mode = analysisModeOf(request);

    const videoSource = request.mediaSources.find((source) => source.type === 'video');
    const imageSources = request.mediaSources.filter((source) => source.type === 'image');

    let video: Record<string, unknown>;
    if (videoSource) {
        video = { type: 'url', url: await toFetchableUrl(videoSource.url) };
    } else if (request.videoId) {
        video = { type: 'asset_id', asset_id: request.videoId };
    } else {
        throw new PegasusError(
            'Pegasus requires a video: supply a video media source or a TwelveLabs asset id',
            422,
            false,
            'PEGASUS_NO_VIDEO',
        );
    }

    if (imageSources.length > MAX_REFERENCE_IMAGES) {
        throw new PegasusError(
            `Pegasus accepts at most ${MAX_REFERENCE_IMAGES} reference images; got ${imageSources.length}`,
            422,
            false,
            'PEGASUS_LIMIT_EXCEEDED',
        );
    }
    const referenceImages = await Promise.all(
        imageSources.map(async (source) => ({
            name: source.name,
            media_type: 'image',
            url: await toFetchableUrl(source.url),
        })),
    );

    const body: Record<string, unknown> = {
        model_name: request.model.providerModelId,
        video,
        ...(request.temperature !== undefined ? { temperature: request.temperature } : {}),
    };

    if (mode === 'segments') {
        const perDefinitionRanges = (request.segmentDefinitions ?? []).some(
            (definition) => definition.timeRanges.length > 0,
        );
        body.analysis_mode = 'time_based_metadata';
        body.max_tokens = request.maxTokens ?? SEGMENTATION_DEFAULT_MAX_TOKENS;
        body.response_format = {
            type: 'segment_definitions',
            // Always seconds: the normalizer reads numbers, and `hh:mm:ss` would
            // round a boundary to the nearest second.
            segment_time_format: 'seconds',
            segment_definitions: (request.segmentDefinitions ?? []).map((definition) => {
                const timeRanges = definition.timeRanges
                    .map(toTimeRange)
                    .filter((range: Record<string, number> | null): range is Record<string, number> => range !== null);
                return {
                    id: definition.name,
                    description: definition.prompt || definition.name,
                    fields: Object.entries(definition.fields ?? {}).map(([name, spec]) =>
                        toSegmentField(name, spec),
                    ),
                    ...(referenceImages.length ? { media_sources: referenceImages } : {}),
                    ...(timeRanges.length ? { time_ranges: timeRanges } : {}),
                };
            }),
        };
        // Per-definition time ranges are mutually exclusive with the top-level
        // window and with the segment-length bounds — TwelveLabs rejects the
        // combination — so the window and bounds are sent only when no definition
        // narrows itself.
        if (!perDefinitionRanges) {
            if (request.minSegmentDuration !== undefined) body.min_segment_duration = request.minSegmentDuration;
            if (request.maxSegmentDuration !== undefined) body.max_segment_duration = request.maxSegmentDuration;
            if (request.startTime !== undefined) body.start_time = request.startTime;
            if (request.endTime !== undefined) body.end_time = request.endTime;
        }
        return body;
    }

    if (referenceImages.length) {
        body.prompt_v2 = { input_text: request.prompt, media_sources: referenceImages };
    } else {
        body.prompt = request.prompt;
    }
    if (request.maxTokens !== undefined) body.max_tokens = request.maxTokens;
    if (request.startTime !== undefined) body.start_time = request.startTime;
    if (request.endTime !== undefined) body.end_time = request.endTime;
    if (request.responseSchema) {
        body.response_format = { type: 'json_schema', json_schema: request.responseSchema };
    }
    return body;
}

/** Re-type a transport error as the Pegasus error the invocation layer maps. */
function asPegasusError(error: unknown): unknown {
    if (error instanceof TwelveLabsApiError) {
        return new PegasusError(
            error.message.replace(/^TwelveLabs/, 'TwelveLabs Pegasus'),
            error.statusCode,
            error.retryable,
            error.code === 'TWELVELABS_API_ERROR' ? 'PEGASUS_ERROR' : error.code,
            error.retryAfterSeconds,
        );
    }
    return error;
}

/**
 * Invoke Pegasus synchronously (general analysis only).
 *
 * @throws {PegasusError} with `PEGASUS_ASYNC_REQUIRED` for a segmentation
 *   request — TwelveLabs serves it only as a task, and submitting one here would
 *   bill a task nothing would collect.
 * @throws {PegasusError} on any non-2xx response
 */
export async function invokePegasus(request: PegasusRequest): Promise<PegasusResult> {
    if (!request.credentials?.apiKey) {
        throw new PegasusError(
            'TwelveLabs API key is not configured for this tenant',
            422,
            false,
            'MISSING_CREDENTIALS',
        );
    }
    const mode = analysisModeOf(request);
    if (mode === 'segments') {
        throw new PegasusError(
            'Pegasus segmentation (time_based_metadata) runs only as an asynchronous task. ' +
                'Resubmit with "async": true and collect the result from GET /v1/models/jobs/{jobId}.',
            409,
            false,
            'PEGASUS_ASYNC_REQUIRED',
        );
    }

    logger.info('Invoking Pegasus (sync analyze)', {
        model: request.model.providerModelId,
        mediaSourceCount: request.mediaSources.length,
    });

    try {
        // Inside the try: presigning a media reference can fail, and that failure
        // must reach the caller as the same typed PegasusError as a provider refusal.
        const body = await buildAnalyzeBody(request);
        body.stream = false;
        const parsed = await twelveLabsRequest({
            credentials: request.credentials,
            method: 'POST',
            path: '/analyze',
            body,
            operation: 'TwelveLabs analyze',
            // Inline analysis is answered inside API Gateway's 29 s window, so it gets
            // the most of it that still leaves time to return a typed error.
            timeoutMs: 25_000,
        });
        return normalizePegasusResponse(parsed, 1, 'general');
    } catch (error) {
        throw asPegasusError(error);
    }
}

/**
 * Submit an asynchronous analysis task (general analysis or segmentation).
 *
 * @param idempotencyKey - Stable per logical job, so an SQS redelivery between
 *   submit and persisting the task id does not start a second billable task.
 */
export async function submitPegasusTask(
    request: PegasusRequest,
    idempotencyKey?: string,
): Promise<{ taskId: string; status: PegasusTaskStatus; passCount: number }> {
    // Checked before the body is built, so a tenant with no credential is refused
    // without presigning anything — the same refusal the inline path gives.
    if (!request.credentials?.apiKey) {
        throw new PegasusError(
            'TwelveLabs API key is not configured for this tenant',
            422,
            false,
            'MISSING_CREDENTIALS',
        );
    }
    const passCount = passCountOf(request);

    try {
        const body = await buildAnalyzeBody(request);
        logger.info('Submitting Pegasus analysis task', {
            model: request.model.providerModelId,
            mode: body.analysis_mode ?? 'general',
            passCount,
        });
        const parsed = await twelveLabsRequest<{ task_id?: string; _id?: string; status?: string }>({
            credentials: request.credentials,
            method: 'POST',
            path: '/analyze/tasks',
            body,
            idempotencyKey,
            operation: 'TwelveLabs analyze task submit',
        });
        const taskId = parsed.task_id ?? parsed._id;
        if (!taskId) {
            throw new PegasusError('TwelveLabs accepted the analysis task but returned no task_id', 502, true);
        }
        return { taskId, status: normalizeTaskStatus(parsed.status), passCount };
    } catch (error) {
        throw asPegasusError(error);
    }
}

/** Fold TwelveLabs' five task statuses into the four this service reasons about. */
function normalizeTaskStatus(status: unknown): PegasusTaskStatus {
    switch (status) {
        case 'ready':
            return 'ready';
        case 'failed':
            return 'failed';
        case 'processing':
            return 'processing';
        default:
            // `queued` and `pending` both mean "not started yet".
            return 'pending';
    }
}

/** Read the state of an async analysis task, normalizing a finished result. */
export async function getPegasusTask(
    taskId: string,
    credentials: ProviderCredentials,
    passCount: number,
    mode: 'general' | 'segments',
): Promise<PegasusTaskState> {
    try {
        const parsed = await twelveLabsRequest<Record<string, unknown>>({
            credentials,
            method: 'GET',
            path: `/analyze/tasks/${encodeURIComponent(taskId)}`,
            operation: 'TwelveLabs analyze task status',
        });
        const status = normalizeTaskStatus(parsed.status);
        if (status === 'failed') {
            const error = parsed.error as Record<string, unknown> | undefined;
            return {
                taskId,
                status,
                failureMessage: typeof error?.message === 'string' ? error.message : 'no reason reported',
            };
        }
        if (status === 'ready') {
            const result = (parsed.result ?? {}) as Record<string, unknown>;
            return { taskId, status, result: normalizePegasusResponse(result, passCount, mode) };
        }
        return { taskId, status };
    } catch (error) {
        throw asPegasusError(error);
    }
}

/**
 * Fold a Pegasus response into {@link PegasusResult}.
 *
 * TwelveLabs has shipped several shapes across API versions, and all are
 * accepted, because a catalog-driven model picker can hand this adapter any
 * Pegasus generation and silently returning empty on an unrecognized shape would
 * read as "the model found nothing":
 *
 *   - v1.3 general analysis: `data` is the generated text.
 *   - v1.3 segmentation: `data` is a JSON-ENCODED STRING of
 *     `{definitionId: [{start_time, end_time, metadata}]}`.
 *   - older shapes: `data` as an array of segments, or a top-level `segments`.
 *
 * `mode` says which request produced the body. `general` never reads a JSON
 * answer as segments (a structured response is the caller's to parse);
 * `segments` and `auto` do.
 */
export function normalizePegasusResponse(
    body: Record<string, unknown>,
    passCount: number,
    mode: 'general' | 'segments' | 'auto' = 'auto',
): PegasusResult {
    const usage = body.usage as Record<string, unknown> | undefined;
    const segments: PegasusSegment[] = [];
    let text = '';

    const data = body.data;
    if (typeof data === 'string') {
        const keyed = mode === 'general' ? null : parseSegmentMap(data);
        if (keyed) {
            segments.push(...keyed);
        } else {
            text = data;
        }
    } else if (Array.isArray(data)) {
        segments.push(...data.map((raw) => toPegasusSegment(raw, null)));
    } else if (data && typeof data === 'object') {
        segments.push(...segmentsFromMap(data as Record<string, unknown>));
    }

    if (Array.isArray(body.segments)) {
        segments.push(...body.segments.map((raw) => toPegasusSegment(raw, null)));
    }
    if (!text && segments.length === 0 && typeof body.text === 'string') {
        text = body.text;
    }

    const promptTokens = numberOr(usage?.input_tokens ?? usage?.prompt_tokens, 0);
    const completionTokens = numberOr(usage?.output_tokens ?? usage?.completion_tokens, 0);

    return {
        text,
        segments,
        usage: {
            promptTokens,
            completionTokens,
            totalTokens: numberOr(usage?.total_tokens, promptTokens + completionTokens),
        },
        passCount,
        finishReason: typeof body.finish_reason === 'string' ? body.finish_reason : null,
        raw: body,
    };
}

/**
 * A text model's answer to a `transcript_cues` segmentation prompt as normalized
 * segments. The Prompt Service asks for the same
 * `{definitionId: [{start_time, end_time, metadata}]}` shape a Pegasus answer has,
 * with the transcript's cue timecodes as times, so one normalizer serves both
 * methods. Takes the parsed structured object when enforcement produced one, else
 * the raw text; null when the answer is not a segment map.
 */
export function transcriptSegmentsOf(answer: unknown): PegasusSegment[] | null {
    if (typeof answer === 'string') return parseSegmentMap(answer);
    if (!answer || typeof answer !== 'object' || Array.isArray(answer)) return null;
    const values = Object.values(answer as Record<string, unknown>);
    if (values.length === 0 || !values.every(Array.isArray)) return null;
    return segmentsFromMap(answer as Record<string, unknown>);
}

/**
 * Parse a v1.3 segmentation `data` string, or return null when it is prose.
 *
 * Only an object whose values are ALL arrays is read as a segment map, so a
 * general-analysis answer that happens to be JSON (a structured response) stays
 * text for the caller to parse against its own schema.
 */
function parseSegmentMap(data: string): PegasusSegment[] | null {
    const trimmed = data.trim();
    if (!trimmed.startsWith('{')) return null;
    let parsed: unknown;
    try {
        parsed = JSON.parse(trimmed);
    } catch {
        return null;
    }
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null;
    const values = Object.values(parsed as Record<string, unknown>);
    if (values.length === 0 || !values.every(Array.isArray)) return null;
    return segmentsFromMap(parsed as Record<string, unknown>);
}

/** Flatten `{definitionId: segment[]}` into labelled segments, in declaration order. */
function segmentsFromMap(map: Record<string, unknown>): PegasusSegment[] {
    const segments: PegasusSegment[] = [];
    for (const [definitionId, list] of Object.entries(map)) {
        if (!Array.isArray(list)) continue;
        for (const raw of list) segments.push(toPegasusSegment(raw, definitionId));
    }
    return segments;
}

/** Coerce one provider segment into the normalized shape. */
function toPegasusSegment(raw: unknown, definitionId: string | null): PegasusSegment {
    if (!raw || typeof raw !== 'object') {
        return { startSeconds: null, endSeconds: null, definitionName: definitionId, fields: {} };
    }
    const record = raw as Record<string, unknown>;

    // v1.3 nests the author's fields under `metadata`; older shapes put them at
    // the top level alongside the bounds. Everything that is not a time bound or
    // a definition label is an extracted field, so the author's own field names
    // survive verbatim rather than being filtered against a fixed list.
    let fields: Record<string, unknown> = {};
    if (record.metadata && typeof record.metadata === 'object' && !Array.isArray(record.metadata)) {
        fields = { ...(record.metadata as Record<string, unknown>) };
    } else {
        const reserved = new Set([
            'start',
            'end',
            'start_sec',
            'end_sec',
            'start_time',
            'end_time',
            'name',
            'definition_name',
        ]);
        for (const [key, value] of Object.entries(record)) {
            if (!reserved.has(key)) fields[key] = value;
        }
    }

    const label =
        definitionId ??
        (typeof record.definition_name === 'string'
            ? record.definition_name
            : typeof record.name === 'string'
              ? record.name
              : null);

    return {
        startSeconds: seconds(record.start_time ?? record.start ?? record.start_sec),
        endSeconds: seconds(record.end_time ?? record.end ?? record.end_sec),
        definitionName: label,
        fields,
    };
}

function numberOr(value: unknown, fallback: number): number {
    return typeof value === 'number' && Number.isFinite(value) ? value : fallback;
}

/**
 * A time bound in seconds, from a number or an `hh:mm:ss[.fff]` string.
 *
 * Non-numeric, unparseable values are null rather than coerced to 0: a zero
 * start is a real timecode, and inventing one would put the segment at the top
 * of the programme.
 */
function seconds(value: unknown): number | null {
    if (typeof value === 'number') return Number.isFinite(value) ? value : null;
    if (typeof value === 'string') {
        const match = /^(\d+):(\d{2}):(\d{2}(?:\.\d+)?)$/.exec(value.trim());
        if (match) {
            return Number(match[1]) * 3600 + Number(match[2]) * 60 + Number(match[3]);
        }
    }
    return null;
}
