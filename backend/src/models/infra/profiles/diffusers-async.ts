/**
 * The `diffusers-async` profile's contract adapter.
 *
 * Pure: it turns the Models Service's image request into the `hf-diffusers-serving`
 * container's `image.diffusers-request.v1`, and checks the container's `result.json`
 * (`image.diffusers-result.v1`) before anything reads the images it names. Transport, routing
 * and storage are the caller's (`workers/async-job-worker/runtime-image.ts`).
 *
 * The container's output is model output, so it is checked as untrusted: every image URI must
 * be an object under this job's own result prefix in the Deployment's bucket, and the counts
 * and sizes must be in range. A result naming any other object is refused rather than read.
 */

import { parseReportedHardware, type ReportedHardware } from '../reported-hardware.js';

/** The request schema `hf-diffusers-serving` accepts. */
export const DIFFUSERS_REQUEST_SCHEMA = 'image.diffusers-request.v1';
/** The `result.json` schema it writes. */
export const DIFFUSERS_RESULT_SCHEMA = 'image.diffusers-result.v1';
/** The profile this adapter belongs to. */
export const DIFFUSERS_ASYNC_PROFILE = 'diffusers-async';

/** Limits shared with the container (`src/serve.py`); a contract test pins them. */
export const DIFFUSERS_LIMITS = {
    maxPromptChars: 4000,
    minSide: 256,
    maxSide: 2048,
    sideStep: 16,
    maxSteps: 100,
    maxImages: 4,
} as const;

export class DiffusersContractError extends Error {
    constructor(message: string) {
        super(message);
        this.name = 'DiffusersContractError';
    }
}

/** The image request as the Models Service stores it (`/images` and `/invoke` image jobs). */
export interface StoredImageRequest {
    prompt: string;
    options?: Record<string, unknown>;
    config?: { size?: string; steps?: number };
}

export interface DiffusersRequest {
    schema: typeof DIFFUSERS_REQUEST_SCHEMA;
    tenantId: string;
    jobId: string;
    correlationId?: string;
    input: {
        prompt: string;
        negativePrompt?: string;
        imageUri?: string;
        /** A ControlNet model's control image, staged like `imageUri`. */
        controlImageUri?: string;
        strength?: number;
    };
    options: {
        controlMode?: number;
        controlnetConditioningScale?: number;
        width?: number;
        height?: number;
        steps?: number;
        guidanceScale?: number;
        numImages?: number;
        seed?: number;
    };
    output: { resultPrefix: string };
}

function integerIn(value: unknown, name: string, low: number, high: number): number {
    if (typeof value !== 'number' || !Number.isInteger(value) || value < low || value > high) {
        throw new DiffusersContractError(`${name} must be an integer in [${low}, ${high}]`);
    }
    return value;
}

function numberIn(value: unknown, name: string, low: number, high: number): number {
    if (typeof value !== 'number' || !Number.isFinite(value) || value < low || value > high) {
        throw new DiffusersContractError(`${name} must be a number in [${low}, ${high}]`);
    }
    return value;
}

function side(value: number, name: string): number {
    const { minSide, maxSide, sideStep } = DIFFUSERS_LIMITS;
    integerIn(value, name, minSide, maxSide);
    if (value % sideStep !== 0) {
        throw new DiffusersContractError(`${name} must be a multiple of ${sideStep}`);
    }
    return value;
}

/**
 * Build the container request. Everything is validated here, before a Deployment is
 * chosen, so a request that cannot succeed never occupies one.
 *
 * `config.size` is `WIDTHxHEIGHT`; `config.steps` the step count. `options` may carry
 * `negativePrompt`, `strength` (image-to-image), `guidanceScale`, `numImages` and `seed`;
 * other keys are refused, because the container would refuse them too and a silently
 * dropped option is a different image than the caller asked for.
 */
export function buildDiffusersRequest(params: {
    tenantId: string;
    jobId: string;
    correlationId?: string;
    request: StoredImageRequest;
    imageUri?: string;
    controlImageUri?: string;
    resultPrefix: string;
}): DiffusersRequest {
    const { request } = params;
    const prompt = request.prompt;
    if (typeof prompt !== 'string' || !prompt.trim()) {
        throw new DiffusersContractError('prompt is required');
    }
    if (prompt.length > DIFFUSERS_LIMITS.maxPromptChars) {
        throw new DiffusersContractError(
            `prompt must be at most ${DIFFUSERS_LIMITS.maxPromptChars} characters`,
        );
    }
    const options: DiffusersRequest['options'] = {};
    const input: DiffusersRequest['input'] = { prompt };
    const size = request.config?.size;
    if (size !== undefined) {
        const match = /^(\d+)\s*[x×]\s*(\d+)$/.exec(String(size).trim());
        if (!match)
            throw new DiffusersContractError(`config.size must be WIDTHxHEIGHT, not '${size}'`);
        options.width = side(Number(match[1]), 'width');
        options.height = side(Number(match[2]), 'height');
    }
    if (request.config?.steps !== undefined) {
        options.steps = integerIn(
            request.config.steps,
            'config.steps',
            1,
            DIFFUSERS_LIMITS.maxSteps,
        );
    }
    const extra = request.options ?? {};
    for (const [key, value] of Object.entries(extra)) {
        switch (key) {
            case 'negativePrompt':
                if (typeof value !== 'string' || value.length > DIFFUSERS_LIMITS.maxPromptChars) {
                    throw new DiffusersContractError(
                        'options.negativePrompt must be a short string',
                    );
                }
                input.negativePrompt = value;
                break;
            case 'strength':
                input.strength = numberIn(value, 'options.strength', 0.05, 1);
                break;
            case 'guidanceScale':
                options.guidanceScale = numberIn(value, 'options.guidanceScale', 0, 30);
                break;
            case 'numImages':
                options.numImages = integerIn(
                    value,
                    'options.numImages',
                    1,
                    DIFFUSERS_LIMITS.maxImages,
                );
                break;
            case 'seed':
                options.seed = integerIn(value, 'options.seed', 0, 2 ** 32 - 1);
                break;
            case 'controlMode':
                options.controlMode = integerIn(value, 'options.controlMode', 0, 63);
                break;
            case 'controlnetConditioningScale':
                options.controlnetConditioningScale = numberIn(
                    value,
                    'options.controlnetConditioningScale',
                    0,
                    2,
                );
                break;
            default:
                throw new DiffusersContractError(
                    `options.${key} is not supported by the ${DIFFUSERS_ASYNC_PROFILE} profile`,
                );
        }
    }
    if (input.strength !== undefined && !params.imageUri) {
        throw new DiffusersContractError('options.strength applies only to image-to-image');
    }
    const controlled = options.controlMode !== undefined || options.controlnetConditioningScale !== undefined;
    if (controlled && !params.controlImageUri) {
        throw new DiffusersContractError(
            'options.controlMode and options.controlnetConditioningScale need input.controlImage',
        );
    }
    if (params.controlImageUri) {
        if (!params.controlImageUri.startsWith('s3://')) {
            throw new DiffusersContractError('the control image must be staged to s3:// first');
        }
        if (params.imageUri) {
            throw new DiffusersContractError('input.controlImage cannot be combined with input.image');
        }
        input.controlImageUri = params.controlImageUri;
    }
    if (params.imageUri) {
        if (!params.imageUri.startsWith('s3://')) {
            throw new DiffusersContractError('the source image must be staged to s3:// first');
        }
        input.imageUri = params.imageUri;
    }
    return {
        schema: DIFFUSERS_REQUEST_SCHEMA,
        tenantId: params.tenantId,
        jobId: params.jobId,
        ...(params.correlationId ? { correlationId: params.correlationId } : {}),
        input,
        options,
        output: { resultPrefix: params.resultPrefix },
    };
}

export interface DiffusersImage {
    uri: string;
    bucket: string;
    key: string;
    contentType: 'image/png';
    width: number;
    height: number;
    sizeBytes: number;
    sha256: string;
}

export interface DiffusersResult {
    task: 'text-to-image' | 'image-to-image';
    pipeline: string;
    images: DiffusersImage[];
    seed: number;
    steps: number;
    guidanceScale: number;
    strength?: number;
    computeSeconds?: number;
    /** The machine the container ran on; absent from images that predate it. */
    hardware?: ReportedHardware;
    provenance: Record<string, unknown>;
}

/** Maximum size of one generated PNG the worker will copy (a 2048² RGB PNG is ~12 MB). */
export const MAX_GENERATED_IMAGE_BYTES = 40 * 1024 * 1024;

function splitS3(uri: string): { bucket: string; key: string } | null {
    const match = /^s3:\/\/([^/]+)\/(.+)$/.exec(uri);
    return match ? { bucket: match[1]!, key: match[2]! } : null;
}

/**
 * Validate `result.json` against the job's own result prefix (`s3://bucket/.../results/<job>/`).
 */
export function parseDiffusersResult(raw: unknown, resultPrefix: string): DiffusersResult {
    const prefix = splitS3(resultPrefix.endsWith('/') ? resultPrefix : `${resultPrefix}/`);
    if (!prefix) throw new DiffusersContractError(`not an s3:// result prefix: ${resultPrefix}`);
    if (typeof raw !== 'object' || raw === null) {
        throw new DiffusersContractError('result.json is not an object');
    }
    const r = raw as Record<string, unknown>;
    if (r.schema !== DIFFUSERS_RESULT_SCHEMA) {
        throw new DiffusersContractError(`result.json schema is ${String(r.schema)}`);
    }
    if (r.task !== 'text-to-image' && r.task !== 'image-to-image') {
        throw new DiffusersContractError(`result.json task is ${String(r.task)}`);
    }
    if (
        !Array.isArray(r.images) ||
        r.images.length < 1 ||
        r.images.length > DIFFUSERS_LIMITS.maxImages
    ) {
        throw new DiffusersContractError('result.json must list 1 to 4 images');
    }
    const images = r.images.map((value, index): DiffusersImage => {
        const at = `result.json images[${index}]`;
        const img = (typeof value === 'object' && value !== null ? value : {}) as Record<
            string,
            unknown
        >;
        const loc = typeof img.uri === 'string' ? splitS3(img.uri) : null;
        if (
            !loc ||
            loc.bucket !== prefix.bucket ||
            !loc.key.startsWith(prefix.key) ||
            loc.key.includes('..')
        ) {
            throw new DiffusersContractError(`${at} is not under the job's result prefix`);
        }
        if (img.contentType !== 'image/png') {
            throw new DiffusersContractError(`${at} is not image/png`);
        }
        const width = integerIn(img.width, `${at}.width`, 1, 8192);
        const height = integerIn(img.height, `${at}.height`, 1, 8192);
        const sizeBytes = integerIn(img.sizeBytes, `${at}.sizeBytes`, 1, MAX_GENERATED_IMAGE_BYTES);
        if (typeof img.sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(img.sha256)) {
            throw new DiffusersContractError(`${at}.sha256 is not a SHA-256`);
        }
        return {
            uri: img.uri as string,
            bucket: loc.bucket,
            key: loc.key,
            contentType: 'image/png',
            width,
            height,
            sizeBytes,
            sha256: img.sha256,
        };
    });
    return {
        task: r.task,
        pipeline: typeof r.pipeline === 'string' ? r.pipeline : '',
        images,
        seed: integerIn(r.seed, 'result.json seed', 0, 2 ** 32 - 1),
        steps: integerIn(r.steps, 'result.json steps', 1, DIFFUSERS_LIMITS.maxSteps),
        guidanceScale: numberIn(r.guidanceScale, 'result.json guidanceScale', 0, 30),
        ...(typeof r.strength === 'number' ? { strength: r.strength } : {}),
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
