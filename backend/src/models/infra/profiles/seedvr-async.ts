/**
 * The `seedvr-async` profile's contract adapter.
 *
 * Pure: it turns the Models Service's upscale request into the `seedvr-serving` container's
 * `video.upscale-request.v1`, and checks the container's `result.json`
 * (`video.upscale-result.v1`) before anything reads the MP4 or PNG it names. Transport, routing
 * and storage are the caller's (`workers/async-job-worker/runtime-upscale.ts`).
 *
 * The container's output is model output, so it is checked as untrusted: the output URI must be
 * an object under this job's own result prefix in the Deployment's bucket, and the counts and
 * sizes must be in range. A result naming any other object is refused rather than read.
 */

import { parseReportedHardware, type ReportedHardware } from '../reported-hardware.js';

/** The request schema `seedvr-serving` accepts. */
export const SEEDVR_REQUEST_SCHEMA = 'video.upscale-request.v1';
/** The `result.json` schema it writes. */
export const SEEDVR_RESULT_SCHEMA = 'video.upscale-result.v1';
/** The profile this adapter belongs to. */
export const SEEDVR_ASYNC_PROFILE = 'seedvr-async';

export type UpscaleTask = 'video-upscale' | 'image-upscale';
export const UPSCALE_TASKS: readonly UpscaleTask[] = ['video-upscale', 'image-upscale'];
export const UPSCALE_COLOR_FIXES = ['wavelet', 'adain', 'none'] as const;

/**
 * Limits shared with the container (`src/serve.py`); a contract test pins them to the source.
 * The container enforces the frame, pixel and byte limits on the media itself, which only it
 * can read; the ones here are those a request can be checked against before a job exists.
 */
export const SEEDVR_LIMITS = {
    minResolution: 64,
    maxResolution: 2160,
    maxLongSide: 3840,
    minScale: 1,
    maxScale: 4,
    maxFrames: 240,
    maxFps: 60,
} as const;

/** The largest input the worker stages, and the largest output it copies back. */
export const MAX_UPSCALE_INPUT_VIDEO_BYTES = 200 * 1024 * 1024;
export const MAX_UPSCALE_OUTPUT_BYTES = 200 * 1024 * 1024;

export class SeedvrContractError extends Error {
    constructor(message: string) {
        super(message);
        this.name = 'SeedvrContractError';
    }
}

/** A source media reference, as carried on the job payload. */
export interface UpscaleMediaRef {
    kind?: string;
    assetId?: string;
    accepts?: readonly string[];
    url?: string;
}

/** The upscale request as the Models Service stores it (`/upscale` jobs). */
export interface StoredUpscaleRequest {
    task: UpscaleTask;
    video?: UpscaleMediaRef;
    image?: UpscaleMediaRef;
    options?: Record<string, unknown>;
}

export interface SeedvrRequest {
    schema: typeof SEEDVR_REQUEST_SCHEMA;
    tenantId: string;
    jobId: string;
    correlationId?: string;
    input: { task: UpscaleTask; videoUri?: string; imageUri?: string };
    options: {
        resolution?: number;
        scale?: number;
        maxResolution?: number;
        seed?: number;
        colorFix?: (typeof UPSCALE_COLOR_FIXES)[number];
    };
    output: { resultPrefix: string };
}

function integerIn(value: unknown, name: string, low: number, high: number): number {
    if (typeof value !== 'number' || !Number.isInteger(value) || value < low || value > high) {
        throw new SeedvrContractError(`${name} must be an integer in [${low}, ${high}]`);
    }
    return value;
}

function numberIn(value: unknown, name: string, low: number, high: number): number {
    if (typeof value !== 'number' || !Number.isFinite(value) || value < low || value > high) {
        throw new SeedvrContractError(`${name} must be a number in [${low}, ${high}]`);
    }
    return value;
}

/** The source the request names for its task, or a refusal (never both, never neither). */
export function upscaleSource(request: StoredUpscaleRequest): UpscaleMediaRef {
    if (!UPSCALE_TASKS.includes(request.task)) {
        throw new SeedvrContractError(`input.task must be one of ${UPSCALE_TASKS.join(', ')}`);
    }
    const video = request.task === 'video-upscale';
    const [wanted, other] = video ? [request.video, request.image] : [request.image, request.video];
    if (other !== undefined) {
        throw new SeedvrContractError(
            `input.${video ? 'image' : 'video'} does not belong to ${request.task}`,
        );
    }
    if (!wanted) {
        throw new SeedvrContractError(`input.${video ? 'video' : 'image'} is required`);
    }
    // An asset is upscaled from its original, not its viewing proxy: the proxy is a lossy
    // re-encode, often LARGER than a small source (dev17: a 768x512 clip had a 1080p proxy,
    // so a 720p upscale was refused as a downscale). A caller's own `accepts` still wins.
    if (wanted.kind === 'asset' && !wanted.accepts) {
        return { ...wanted, accepts: [...UPSCALE_ASSET_ACCEPTS[video ? 'video' : 'image']] };
    }
    return wanted;
}

/** Representation purposes an upscale reads an asset from, best first. */
export const UPSCALE_ASSET_ACCEPTS = {
    video: ['source/original', 'proxy/viewing'],
    image: ['source/original', 'proxy/viewing', 'still/thumbnail'],
} as const;

/**
 * Build the container request. Everything is validated here, before a Deployment is chosen, so
 * a request that cannot succeed never occupies one. Give exactly one of `options.resolution`
 * (the short side in pixels) and `options.scale`; other keys are refused, because the container
 * would refuse them too and a silently dropped option is a different video than asked for.
 */
export function buildSeedvrRequest(params: {
    tenantId: string;
    jobId: string;
    correlationId?: string;
    request: StoredUpscaleRequest;
    sourceUri: string;
    resultPrefix: string;
}): SeedvrRequest {
    const { request } = params;
    upscaleSource(request);
    if (!params.sourceUri.startsWith('s3://')) {
        throw new SeedvrContractError('the source must be staged to s3:// first');
    }
    const options: SeedvrRequest['options'] = {};
    for (const [key, value] of Object.entries(request.options ?? {})) {
        switch (key) {
            case 'resolution':
                options.resolution = integerIn(
                    value,
                    'options.resolution',
                    SEEDVR_LIMITS.minResolution,
                    SEEDVR_LIMITS.maxResolution,
                );
                break;
            case 'scale':
                options.scale = numberIn(
                    value,
                    'options.scale',
                    SEEDVR_LIMITS.minScale,
                    SEEDVR_LIMITS.maxScale,
                );
                break;
            case 'maxResolution':
                options.maxResolution = integerIn(
                    value,
                    'options.maxResolution',
                    SEEDVR_LIMITS.minResolution,
                    SEEDVR_LIMITS.maxLongSide,
                );
                break;
            case 'seed':
                options.seed = integerIn(value, 'options.seed', 0, 2 ** 32 - 1);
                break;
            case 'colorFix':
                if (!UPSCALE_COLOR_FIXES.includes(value as never)) {
                    throw new SeedvrContractError(
                        `options.colorFix must be one of ${UPSCALE_COLOR_FIXES.join(', ')}`,
                    );
                }
                options.colorFix = value as (typeof UPSCALE_COLOR_FIXES)[number];
                break;
            default:
                throw new SeedvrContractError(
                    `options.${key} is not supported by the ${SEEDVR_ASYNC_PROFILE} profile`,
                );
        }
    }
    if ((options.resolution === undefined) === (options.scale === undefined)) {
        throw new SeedvrContractError('give exactly one of options.resolution and options.scale');
    }
    const video = request.task === 'video-upscale';
    return {
        schema: SEEDVR_REQUEST_SCHEMA,
        tenantId: params.tenantId,
        jobId: params.jobId,
        ...(params.correlationId ? { correlationId: params.correlationId } : {}),
        input: {
            task: request.task,
            ...(video ? { videoUri: params.sourceUri } : { imageUri: params.sourceUri }),
        },
        options,
        output: { resultPrefix: params.resultPrefix },
    };
}

export interface SeedvrOutput {
    uri: string;
    bucket: string;
    key: string;
    contentType: 'video/mp4' | 'image/png';
    width: number;
    height: number;
    frames: number;
    fps: number;
    durationSeconds: number;
    hasAudio: boolean;
    sizeBytes: number;
    sha256: string;
}

export interface SeedvrResult {
    task: UpscaleTask;
    model: string;
    family: string;
    input: { width: number; height: number; frames: number; fps: number; durationSeconds: number };
    output: SeedvrOutput;
    resolution: number;
    seed: number;
    colorFix: string;
    batches: number;
    computeSeconds?: number;
    /** The machine the container ran on. */
    hardware?: ReportedHardware;
    provenance: Record<string, unknown>;
}

function splitS3(uri: string): { bucket: string; key: string } | null {
    const match = /^s3:\/\/([^/]+)\/(.+)$/.exec(uri);
    return match ? { bucket: match[1]!, key: match[2]! } : null;
}

function object(raw: unknown, name: string): Record<string, unknown> {
    if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) {
        throw new SeedvrContractError(`result.json ${name} is not an object`);
    }
    return raw as Record<string, unknown>;
}

/** Validate `result.json` against the job's own result prefix (`s3://bucket/.../results/<job>/`). */
export function parseSeedvrResult(raw: unknown, resultPrefix: string): SeedvrResult {
    const prefix = splitS3(resultPrefix.endsWith('/') ? resultPrefix : `${resultPrefix}/`);
    if (!prefix) throw new SeedvrContractError(`not an s3:// result prefix: ${resultPrefix}`);
    const r = object(raw, 'root');
    if (r.schema !== SEEDVR_RESULT_SCHEMA) {
        throw new SeedvrContractError(`result.json schema is ${String(r.schema)}`);
    }
    if (r.task !== 'video-upscale' && r.task !== 'image-upscale') {
        throw new SeedvrContractError(`result.json task is ${String(r.task)}`);
    }
    const task: UpscaleTask = r.task;
    const o = object(r.output, 'output');
    const loc = typeof o.uri === 'string' ? splitS3(o.uri) : null;
    if (
        !loc ||
        loc.bucket !== prefix.bucket ||
        !loc.key.startsWith(prefix.key) ||
        loc.key.includes('..')
    ) {
        throw new SeedvrContractError(`result.json output is not under the job's result prefix`);
    }
    const expectedType = task === 'video-upscale' ? 'video/mp4' : 'image/png';
    if (o.contentType !== expectedType) {
        throw new SeedvrContractError(`result.json output is not ${expectedType}`);
    }
    if (typeof o.sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(o.sha256)) {
        throw new SeedvrContractError('result.json output.sha256 is not a SHA-256');
    }
    const video = task === 'video-upscale';
    const { maxFrames, maxFps, maxLongSide } = SEEDVR_LIMITS;
    const i = object(r.input, 'input');
    const frames = integerIn(o.frames, 'result.json output.frames', 1, video ? maxFrames : 1);
    return {
        task,
        model: typeof r.model === 'string' ? r.model : '',
        family: typeof r.family === 'string' ? r.family : '',
        input: {
            width: integerIn(i.width, 'result.json input.width', 1, 16384),
            height: integerIn(i.height, 'result.json input.height', 1, 16384),
            frames: integerIn(i.frames, 'result.json input.frames', 1, video ? maxFrames : 1),
            fps: numberIn(i.fps, 'result.json input.fps', 0, maxFps),
            durationSeconds: numberIn(i.durationSeconds, 'result.json input.durationSeconds', 0, 3600),
        },
        output: {
            uri: o.uri as string,
            bucket: loc.bucket,
            key: loc.key,
            contentType: expectedType,
            width: integerIn(o.width, 'result.json output.width', 1, maxLongSide),
            height: integerIn(o.height, 'result.json output.height', 1, maxLongSide),
            frames,
            fps: numberIn(o.fps, 'result.json output.fps', 0, maxFps),
            durationSeconds: numberIn(o.durationSeconds, 'result.json output.durationSeconds', 0, 3600),
            hasAudio: o.hasAudio === true,
            sizeBytes: integerIn(o.sizeBytes, 'result.json output.sizeBytes', 1, MAX_UPSCALE_OUTPUT_BYTES),
            sha256: o.sha256,
        },
        resolution: integerIn(r.resolution, 'result.json resolution', 1, SEEDVR_LIMITS.maxResolution),
        seed: integerIn(r.seed, 'result.json seed', 0, 2 ** 32 - 1),
        colorFix: typeof r.colorFix === 'string' ? r.colorFix : '',
        batches: integerIn(r.batches, 'result.json batches', 1, maxFrames),
        ...(typeof r.computeSeconds === 'number' && r.computeSeconds >= 0
            ? { computeSeconds: r.computeSeconds }
            : {}),
        ...(parseReportedHardware(r.hardware) ? { hardware: parseReportedHardware(r.hardware) } : {}),
        provenance:
            typeof r.provenance === 'object' && r.provenance !== null
                ? (r.provenance as Record<string, unknown>)
                : {},
    };
}
