/**
 * Contract tests for the `diffusers-async` profile adapter.
 *
 * The other side of the contract is `extensions/images/hf-diffusers-serving/1.0.0/src/serve.py`.
 * Its schemas and limits are read from that file here, so the two cannot drift: a request this
 * adapter builds is one the container accepts, and a result the container writes is one this
 * adapter reads.
 */

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

import {
    DIFFUSERS_LIMITS,
    DIFFUSERS_REQUEST_SCHEMA,
    DIFFUSERS_RESULT_SCHEMA,
    DiffusersContractError,
    buildDiffusersRequest,
    parseDiffusersResult,
} from '../../infra/profiles/diffusers-async.js';

const SERVE = readFileSync(
    resolve(__dirname, '../../../../../extensions/images/hf-diffusers-serving/1.0.0/src/serve.py'),
    'utf-8',
);

function pyConst(name: string): string {
    const match = new RegExp(`^${name} = (.+)$`, 'm').exec(SERVE);
    if (!match) throw new Error(`serve.py has no ${name}`);
    return match[1]!.trim();
}

describe('the adapter and the container agree', () => {
    it('on the schemas', () => {
        expect(pyConst('REQUEST_SCHEMA')).toBe(`"${DIFFUSERS_REQUEST_SCHEMA}"`);
        expect(pyConst('RESULT_SCHEMA')).toBe(`"${DIFFUSERS_RESULT_SCHEMA}"`);
    });

    it('on the limits', () => {
        expect(pyConst('MAX_PROMPT_CHARS')).toBe(String(DIFFUSERS_LIMITS.maxPromptChars));
        expect(pyConst('MIN_SIDE, MAX_SIDE, SIDE_STEP')).toBe(
            `${DIFFUSERS_LIMITS.minSide}, ${DIFFUSERS_LIMITS.maxSide}, ${DIFFUSERS_LIMITS.sideStep}`,
        );
        expect(pyConst('MAX_STEPS')).toBe(String(DIFFUSERS_LIMITS.maxSteps));
        expect(pyConst('MAX_IMAGES')).toBe(String(DIFFUSERS_LIMITS.maxImages));
    });
});

const BASE = {
    tenantId: 't-1',
    jobId: 'job-1',
    resultPrefix: 's3://b/hf/async-output/results/job-1/',
};

describe('buildDiffusersRequest', () => {
    it('maps size, steps and options into the container request', () => {
        const body = buildDiffusersRequest({
            ...BASE,
            correlationId: 'c-1',
            request: {
                prompt: 'a lighthouse',
                config: { size: '1024x768', steps: 4 },
                options: { seed: 42, numImages: 2, guidanceScale: 0 },
            },
        });
        expect(body).toEqual({
            schema: DIFFUSERS_REQUEST_SCHEMA,
            tenantId: 't-1',
            jobId: 'job-1',
            correlationId: 'c-1',
            input: { prompt: 'a lighthouse' },
            options: {
                width: 1024,
                height: 768,
                steps: 4,
                seed: 42,
                numImages: 2,
                guidanceScale: 0,
            },
            output: { resultPrefix: BASE.resultPrefix },
        });
    });

    it('carries an image-to-image source and strength', () => {
        const body = buildDiffusersRequest({
            ...BASE,
            imageUri: 's3://b/hf/async-input/sources/job-1',
            request: {
                prompt: 'make it night',
                options: { strength: 0.5, negativePrompt: 'blur' },
            },
        });
        expect(body.input).toEqual({
            prompt: 'make it night',
            imageUri: 's3://b/hf/async-input/sources/job-1',
            strength: 0.5,
            negativePrompt: 'blur',
        });
        expect(body.options).toEqual({});
    });

    it('carries a ControlNet control image, mode and scale', () => {
        const body = buildDiffusersRequest({
            ...BASE,
            controlImageUri: 's3://b/hf/async-input/controls/job-1',
            request: { prompt: 'p', options: { controlMode: 1, controlnetConditioningScale: 0.6 } },
        });
        expect(body.input.controlImageUri).toBe('s3://b/hf/async-input/controls/job-1');
        expect(body.options).toEqual({ controlMode: 1, controlnetConditioningScale: 0.6 });
    });

    it('refuses control options without a control image, and a control image with a source', () => {
        expect(() =>
            buildDiffusersRequest({ ...BASE, request: { prompt: 'p', options: { controlMode: 1 } } }),
        ).toThrow(DiffusersContractError);
        expect(() =>
            buildDiffusersRequest({
                ...BASE,
                imageUri: 's3://b/a',
                controlImageUri: 's3://b/c',
                request: { prompt: 'p' },
            }),
        ).toThrow(DiffusersContractError);
        expect(() =>
            buildDiffusersRequest({
                ...BASE,
                controlImageUri: 'https://x/c.png',
                request: { prompt: 'p' },
            }),
        ).toThrow(DiffusersContractError);
        expect(() =>
            buildDiffusersRequest({
                ...BASE,
                controlImageUri: 's3://b/c',
                request: { prompt: 'p', options: { controlnetConditioningScale: 3 } },
            }),
        ).toThrow(DiffusersContractError);
    });

    it.each([
        [{ prompt: '' }, 'prompt is required'],
        [{ prompt: 'x'.repeat(4001) }, 'at most 4000'],
        [{ prompt: 'p', config: { size: 'big' } }, 'WIDTHxHEIGHT'],
        [{ prompt: 'p', config: { size: '1000x1000' } }, 'multiple of 16'],
        [{ prompt: 'p', config: { size: '4096x1024' } }, 'width'],
        [{ prompt: 'p', config: { steps: 0 } }, 'config.steps'],
        [{ prompt: 'p', options: { numImages: 5 } }, 'numImages'],
        [{ prompt: 'p', options: { seed: -1 } }, 'seed'],
        [{ prompt: 'p', options: { scheduler: 'ddim' } }, 'not supported'],
        [{ prompt: 'p', options: { strength: 0.5 } }, 'only to image-to-image'],
    ])('refuses %j', (request, message) => {
        expect(() => buildDiffusersRequest({ ...BASE, request })).toThrow(
            expect.objectContaining({
                name: 'DiffusersContractError',
                message: expect.stringContaining(message),
            }),
        );
    });

    it('refuses a source that was not staged to S3', () => {
        expect(() =>
            buildDiffusersRequest({
                ...BASE,
                imageUri: 'https://x/y.png',
                request: { prompt: 'p' },
            }),
        ).toThrow(DiffusersContractError);
    });
});

function result(overrides: Record<string, unknown> = {}, image: Record<string, unknown> = {}) {
    return {
        schema: DIFFUSERS_RESULT_SCHEMA,
        task: 'text-to-image',
        pipeline: 'FluxPipeline',
        images: [
            {
                uri: 's3://b/hf/async-output/results/job-1/images/0.png',
                contentType: 'image/png',
                width: 1024,
                height: 1024,
                sizeBytes: 1_234_567,
                sha256: 'a'.repeat(64),
                ...image,
            },
        ],
        seed: 7,
        steps: 4,
        guidanceScale: 0,
        computeSeconds: 3.2,
        provenance: { image: 'hf-diffusers-serving@1.0.0' },
        ...overrides,
    };
}

describe('parseDiffusersResult', () => {
    it('reads a result the container writes', () => {
        const parsed = parseDiffusersResult(result(), BASE.resultPrefix);
        expect(parsed.images[0]).toMatchObject({
            bucket: 'b',
            key: 'hf/async-output/results/job-1/images/0.png',
            width: 1024,
        });
        expect(parsed).toMatchObject({
            task: 'text-to-image',
            seed: 7,
            steps: 4,
            computeSeconds: 3.2,
        });
    });

    it('carries the hardware block the container reports, and drops a malformed one', () => {
        const hardware = {
            gpuName: 'NVIDIA L4',
            gpuCount: 1,
            gpuMemoryBytes: 23_000_000_000,
            hostMemoryBytes: 32_000_000_000,
        };
        expect(parseDiffusersResult(result({ hardware }), BASE.resultPrefix).hardware).toEqual(
            hardware,
        );
        expect(
            parseDiffusersResult(result({ hardware: { gpuCount: 'x' } }), BASE.resultPrefix),
        ).not.toHaveProperty('hardware');
        expect(parseDiffusersResult(result(), BASE.resultPrefix)).not.toHaveProperty('hardware');
    });

    it.each([
        [{ uri: 's3://other/hf/async-output/results/job-1/images/0.png' }, 'result prefix'],
        [{ uri: 's3://b/hf/async-output/results/job-2/images/0.png' }, 'result prefix'],
        [{ uri: 's3://b/hf/async-output/results/job-1/../job-2/0.png' }, 'result prefix'],
        [{ uri: 'https://example.com/0.png' }, 'result prefix'],
        [{ contentType: 'image/svg+xml' }, 'image/png'],
        [{ sizeBytes: 10 ** 9 }, 'sizeBytes'],
        [{ sha256: 'nope' }, 'sha256'],
    ])('refuses an image %j', (image, message) => {
        expect(() => parseDiffusersResult(result({}, image), BASE.resultPrefix)).toThrow(message);
    });

    it.each([
        [{ schema: 'audio.separation-result.v1' }, 'schema'],
        [{ task: 'video' }, 'task'],
        [{ images: [] }, '1 to 4 images'],
        [{ steps: 0 }, 'steps'],
    ])('refuses a result %j', (overrides, message) => {
        expect(() => parseDiffusersResult(result(overrides), BASE.resultPrefix)).toThrow(message);
    });
});
