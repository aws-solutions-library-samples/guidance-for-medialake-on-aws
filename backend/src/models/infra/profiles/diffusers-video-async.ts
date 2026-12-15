/**
 * The `diffusers-video-async` profile's contract adapter.
 *
 * Pure: it turns the Models Service's video request into the `hf-diffusers-serving`
 * container's `video.diffusers-request.v1`, and checks the container's `result.json`
 * (`video.diffusers-result.v1`) before anything reads the MP4 it names. Transport, routing and
 * storage are the caller's (`workers/async-job-worker/runtime-video.ts`).
 *
 * The container's output is model output, so it is checked as untrusted: the video URI must be
 * an object under this job's own result prefix in the Deployment's bucket, and the counts and
 * sizes must be in range. A result naming any other object is refused rather than read.
 */

import { parseReportedHardware, type ReportedHardware } from '../reported-hardware.js';

/** The request schema `hf-diffusers-serving` accepts for a video model. */
export const DIFFUSERS_VIDEO_REQUEST_SCHEMA = 'video.diffusers-request.v1';
/** The `result.json` schema it writes. */
export const DIFFUSERS_VIDEO_RESULT_SCHEMA = 'video.diffusers-result.v1';
/** The profile this adapter belongs to. */
export const DIFFUSERS_VIDEO_ASYNC_PROFILE = 'diffusers-video-async';

/**
 * Limits shared with the container (`src/serve.py`, `VIDEO_*`); a contract test pins them.
 * The container also caps frames x pixels x steps, which needs the model family's defaults and
 * so is checked there.
 */
export const DIFFUSERS_VIDEO_LIMITS = {
    maxPromptChars: 4000,
    minSide: 256,
    maxSide: 1280,
    sideStep: 16,
    maxPixels: 1280 * 720,
    minFrames: 9,
    maxFrames: 129,
    minFps: 8,
    maxFps: 30,
    maxSeconds: 10,
    maxSteps: 60,
} as const;

/** The largest MP4 the worker will copy (the container refuses to write a larger one). */
export const MAX_GENERATED_VIDEO_BYTES = 200 * 1024 * 1024;

export class DiffusersVideoContractError extends Error {
    constructor(message: string) {
        super(message);
        this.name = 'DiffusersVideoContractError';
    }
}

/** The video request as the Models Service stores it (`/generate/video` jobs). */
export interface StoredVideoRequest {
    prompt?: string;
    /** HTTPS URL of the first frame; a `data:` URI is not read here (use `image`). */
    imageUrl?: string;
    image?: { kind?: string; assetId?: string; accepts?: readonly string[]; url?: string };
    durationSeconds?: number;
    options?: Record<string, unknown>;
}

export interface DiffusersVideoRequest {
    schema: typeof DIFFUSERS_VIDEO_REQUEST_SCHEMA;
    tenantId: string;
    jobId: string;
    correlationId?: string;
    input: { prompt: string; negativePrompt?: string; imageUri?: string };
    options: {
        width?: number;
        height?: number;
        numFrames?: number;
        fps?: number;
        durationSeconds?: number;
        steps?: number;
        guidanceScale?: number;
        seed?: number;
    };
    output: { resultPrefix: string };
}

function integerIn(value: unknown, name: string, low: number, high: number): number {
    if (typeof value !== 'number' || !Number.isInteger(value) || value < low || value > high) {
        throw new DiffusersVideoContractError(`${name} must be an integer in [${low}, ${high}]`);
    }
    return value;
}

function numberIn(value: unknown, name: string, low: number, high: number): number {
    if (typeof value !== 'number' || !Number.isFinite(value) || value < low || value > high) {
        throw new DiffusersVideoContractError(`${name} must be a number in [${low}, ${high}]`);
    }
    return value;
}

function side(value: unknown, name: string): number {
    const { minSide, maxSide, sideStep } = DIFFUSERS_VIDEO_LIMITS;
    const n = integerIn(value, name, minSide, maxSide);
    if (n % sideStep !== 0) {
        throw new DiffusersVideoContractError(`${name} must be a multiple of ${sideStep}`);
    }
    return n;
}

/** The source image the request names, as a reference the worker can read (or none). */
export function videoSourceImage(
    request: StoredVideoRequest,
): NonNullable<StoredVideoRequest['image']> | undefined {
    if (request.image) return request.image;
    if (request.imageUrl === undefined) return undefined;
    if (!/^https:\/\//i.test(request.imageUrl)) {
        throw new DiffusersVideoContractError(
            'input.imageUrl must be an https URL; send a data URI or an asset as input.image',
        );
    }
    return { kind: 'url', url: request.imageUrl };
}

/**
 * Build the container request. Everything is validated here, before a Deployment is chosen,
 * so a request that cannot succeed never occupies one.
 *
 * `durationSeconds` and `options.fps` give the length; `options.numFrames` sets it directly.
 * `options` may also carry `negativePrompt`, `width` and `height` (both or neither),
 * `size` (`WIDTHxHEIGHT`), `steps`, `guidanceScale` and `seed`; other keys are refused,
 * because the container would refuse them too and a silently dropped option is a different
 * video than the caller asked for.
 */
export function buildDiffusersVideoRequest(params: {
    tenantId: string;
    jobId: string;
    correlationId?: string;
    request: StoredVideoRequest;
    imageUri?: string;
    resultPrefix: string;
}): DiffusersVideoRequest {
    const { request } = params;
    const { prompt } = request;
    if (typeof prompt !== 'string' || !prompt.trim()) {
        throw new DiffusersVideoContractError('prompt is required');
    }
    if (prompt.length > DIFFUSERS_VIDEO_LIMITS.maxPromptChars) {
        throw new DiffusersVideoContractError(
            `prompt must be at most ${DIFFUSERS_VIDEO_LIMITS.maxPromptChars} characters`,
        );
    }
    const input: DiffusersVideoRequest['input'] = { prompt };
    const options: DiffusersVideoRequest['options'] = {};
    if (request.durationSeconds !== undefined) {
        options.durationSeconds = integerIn(
            request.durationSeconds,
            'durationSeconds',
            1,
            DIFFUSERS_VIDEO_LIMITS.maxSeconds,
        );
    }
    let width: unknown;
    let height: unknown;
    for (const [key, value] of Object.entries(request.options ?? {})) {
        switch (key) {
            case 'negativePrompt':
                if (
                    typeof value !== 'string' ||
                    value.length > DIFFUSERS_VIDEO_LIMITS.maxPromptChars
                ) {
                    throw new DiffusersVideoContractError(
                        'options.negativePrompt must be a short string',
                    );
                }
                input.negativePrompt = value;
                break;
            case 'size': {
                const match = /^(\d+)\s*[x×]\s*(\d+)$/.exec(String(value).trim());
                if (!match) {
                    throw new DiffusersVideoContractError(
                        `options.size must be WIDTHxHEIGHT, not '${String(value)}'`,
                    );
                }
                width = Number(match[1]);
                height = Number(match[2]);
                break;
            }
            case 'width':
                width = value;
                break;
            case 'height':
                height = value;
                break;
            case 'numFrames':
                options.numFrames = integerIn(
                    value,
                    'options.numFrames',
                    DIFFUSERS_VIDEO_LIMITS.minFrames,
                    DIFFUSERS_VIDEO_LIMITS.maxFrames,
                );
                break;
            case 'fps':
                options.fps = integerIn(
                    value,
                    'options.fps',
                    DIFFUSERS_VIDEO_LIMITS.minFps,
                    DIFFUSERS_VIDEO_LIMITS.maxFps,
                );
                break;
            case 'steps':
                options.steps = integerIn(value, 'options.steps', 1, DIFFUSERS_VIDEO_LIMITS.maxSteps);
                break;
            case 'guidanceScale':
                options.guidanceScale = numberIn(value, 'options.guidanceScale', 0, 30);
                break;
            case 'seed':
                options.seed = integerIn(value, 'options.seed', 0, 2 ** 32 - 1);
                break;
            default:
                throw new DiffusersVideoContractError(
                    `options.${key} is not supported by the ${DIFFUSERS_VIDEO_ASYNC_PROFILE} profile`,
                );
        }
    }
    if ((width === undefined) !== (height === undefined)) {
        throw new DiffusersVideoContractError('options.width and options.height go together');
    }
    if (width !== undefined) {
        options.width = side(width, 'options.width');
        options.height = side(height, 'options.height');
        if (options.width * options.height > DIFFUSERS_VIDEO_LIMITS.maxPixels) {
            throw new DiffusersVideoContractError(
                `a frame of ${options.width}x${options.height} exceeds ${DIFFUSERS_VIDEO_LIMITS.maxPixels} pixels (1280x720)`,
            );
        }
    }
    // Without `fps` the model family's own fps applies and the container checks the length.
    if (
        options.numFrames === undefined &&
        options.durationSeconds !== undefined &&
        options.fps !== undefined &&
        options.durationSeconds * options.fps > DIFFUSERS_VIDEO_LIMITS.maxFrames
    ) {
        throw new DiffusersVideoContractError(
            `${options.durationSeconds} s at ${options.fps} fps is ${
                options.durationSeconds * options.fps
            } frames (limit ${DIFFUSERS_VIDEO_LIMITS.maxFrames})`,
        );
    }
    if (params.imageUri) {
        if (!params.imageUri.startsWith('s3://')) {
            throw new DiffusersVideoContractError('the source image must be staged to s3:// first');
        }
        input.imageUri = params.imageUri;
    }
    return {
        schema: DIFFUSERS_VIDEO_REQUEST_SCHEMA,
        tenantId: params.tenantId,
        jobId: params.jobId,
        ...(params.correlationId ? { correlationId: params.correlationId } : {}),
        input,
        options,
        output: { resultPrefix: params.resultPrefix },
    };
}

export interface DiffusersVideo {
    uri: string;
    bucket: string;
    key: string;
    contentType: 'video/mp4';
    width: number;
    height: number;
    frames: number;
    fps: number;
    durationSeconds: number;
    hasAudio: boolean;
    sizeBytes: number;
    sha256: string;
}

export interface DiffusersVideoResult {
    task: 'text-to-video' | 'image-to-video';
    pipeline: string;
    family: string;
    video: DiffusersVideo;
    seed: number;
    steps: number;
    guidanceScale: number;
    computeSeconds?: number;
    /** The machine the container ran on; absent from images that predate it. */
    hardware?: ReportedHardware;
    provenance: Record<string, unknown>;
}

function splitS3(uri: string): { bucket: string; key: string } | null {
    const match = /^s3:\/\/([^/]+)\/(.+)$/.exec(uri);
    return match ? { bucket: match[1]!, key: match[2]! } : null;
}

/** Validate `result.json` against the job's own result prefix (`s3://bucket/.../results/<job>/`). */
export function parseDiffusersVideoResult(
    raw: unknown,
    resultPrefix: string,
): DiffusersVideoResult {
    const prefix = splitS3(resultPrefix.endsWith('/') ? resultPrefix : `${resultPrefix}/`);
    if (!prefix) {
        throw new DiffusersVideoContractError(`not an s3:// result prefix: ${resultPrefix}`);
    }
    if (typeof raw !== 'object' || raw === null) {
        throw new DiffusersVideoContractError('result.json is not an object');
    }
    const r = raw as Record<string, unknown>;
    if (r.schema !== DIFFUSERS_VIDEO_RESULT_SCHEMA) {
        throw new DiffusersVideoContractError(`result.json schema is ${String(r.schema)}`);
    }
    if (r.task !== 'text-to-video' && r.task !== 'image-to-video') {
        throw new DiffusersVideoContractError(`result.json task is ${String(r.task)}`);
    }
    const v = (typeof r.video === 'object' && r.video !== null ? r.video : {}) as Record<
        string,
        unknown
    >;
    const loc = typeof v.uri === 'string' ? splitS3(v.uri) : null;
    if (
        !loc ||
        loc.bucket !== prefix.bucket ||
        !loc.key.startsWith(prefix.key) ||
        loc.key.includes('..')
    ) {
        throw new DiffusersVideoContractError(`result.json video is not under the job's result prefix`);
    }
    if (v.contentType !== 'video/mp4') {
        throw new DiffusersVideoContractError('result.json video is not video/mp4');
    }
    if (typeof v.sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(v.sha256)) {
        throw new DiffusersVideoContractError('result.json video.sha256 is not a SHA-256');
    }
    const { maxFrames, maxFps } = DIFFUSERS_VIDEO_LIMITS;
    return {
        task: r.task,
        pipeline: typeof r.pipeline === 'string' ? r.pipeline : '',
        family: typeof r.family === 'string' ? r.family : '',
        video: {
            uri: v.uri as string,
            bucket: loc.bucket,
            key: loc.key,
            contentType: 'video/mp4',
            width: integerIn(v.width, 'result.json video.width', 1, 8192),
            height: integerIn(v.height, 'result.json video.height', 1, 8192),
            frames: integerIn(v.frames, 'result.json video.frames', 1, maxFrames),
            fps: integerIn(v.fps, 'result.json video.fps', 1, maxFps),
            durationSeconds: numberIn(v.durationSeconds, 'result.json video.durationSeconds', 0, 600),
            hasAudio: v.hasAudio === true,
            sizeBytes: integerIn(v.sizeBytes, 'result.json video.sizeBytes', 1, MAX_GENERATED_VIDEO_BYTES),
            sha256: v.sha256,
        },
        seed: integerIn(r.seed, 'result.json seed', 0, 2 ** 32 - 1),
        steps: integerIn(r.steps, 'result.json steps', 1, DIFFUSERS_VIDEO_LIMITS.maxSteps),
        guidanceScale: numberIn(r.guidanceScale, 'result.json guidanceScale', 0, 30),
        ...(typeof r.computeSeconds === 'number' && r.computeSeconds >= 0
            ? { computeSeconds: r.computeSeconds }
            : {}),
        ...(parseReportedHardware(r.hardware)
            ? { hardware: parseReportedHardware(r.hardware) }
            : {}),
        provenance:
            typeof r.provenance === 'object' && r.provenance !== null
                ? (r.provenance as Record<string, unknown>)
                : {},
    };
}
