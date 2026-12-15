/**
 * The seedvr-async contract adapter: the request is validated before a Deployment is chosen,
 * and the container's result.json is checked as untrusted before any output is read.
 */

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

import { UpscaleRequestSchema } from '../../api/models.js';
import {
    MAX_UPSCALE_INPUT_VIDEO_BYTES,
    MAX_UPSCALE_OUTPUT_BYTES,
    SEEDVR_LIMITS,
    SeedvrContractError,
    UPSCALE_TASKS,
    buildSeedvrRequest,
    parseSeedvrResult,
    upscaleSource,
} from '../../infra/profiles/seedvr-async.js';

const PREFIX = 's3://io/runtime/seedvr/async-output/results/job-1/';
const base = { tenantId: 't', jobId: 'job-1', sourceUri: 's3://io/in/src', resultPrefix: PREFIX };
const video = { task: 'video-upscale' as const, video: { kind: 'asset', assetId: 'a' } };

describe('buildSeedvrRequest', () => {
    it('builds the container request for a video and a factor', () => {
        expect(
            buildSeedvrRequest({
                ...base,
                request: { ...video, options: { scale: 2, seed: 7, colorFix: 'adain' } },
            }),
        ).toEqual({
            schema: 'video.upscale-request.v1',
            tenantId: 't',
            jobId: 'job-1',
            input: { task: 'video-upscale', videoUri: 's3://io/in/src' },
            options: { scale: 2, seed: 7, colorFix: 'adain' },
            output: { resultPrefix: PREFIX },
        });
    });

    it('names the image under imageUri and takes a target resolution', () => {
        const req = buildSeedvrRequest({
            ...base,
            request: {
                task: 'image-upscale',
                image: { kind: 'url', url: 'https://x/y.png' },
                options: { resolution: 1080, maxResolution: 1920 },
            },
        });
        expect(req.input).toEqual({ task: 'image-upscale', imageUri: 's3://io/in/src' });
        expect(req.options).toEqual({ resolution: 1080, maxResolution: 1920 });
    });

    it.each([
        [{ ...video, options: {} }, 'exactly one'],
        [{ ...video, options: { scale: 2, resolution: 720 } }, 'exactly one'],
        [{ ...video, options: { scale: 0.9 } }, 'options.scale'],
        [{ ...video, options: { scale: 4.1 } }, 'options.scale'],
        [{ ...video, options: { resolution: 63 } }, 'options.resolution'],
        [{ ...video, options: { resolution: 2161 } }, 'options.resolution'],
        [{ ...video, options: { resolution: 720.5 } }, 'options.resolution'],
        [{ ...video, options: { scale: 2, seed: -1 } }, 'options.seed'],
        [{ ...video, options: { scale: 2, maxResolution: 3841 } }, 'options.maxResolution'],
        [{ ...video, options: { scale: 2, steps: 5 } }, 'not supported'],
        [{ ...video, options: { scale: 2, colorFix: 'lab' } }, 'colorFix'],
        [{ ...video, image: { kind: 'url', url: 'https://x' }, options: { scale: 2 } }, 'does not belong'],
        [{ task: 'video-upscale' as const, options: { scale: 2 } }, 'input.video is required'],
    ])('refuses %j', (request, message) => {
        expect(() => buildSeedvrRequest({ ...base, request })).toThrow(message);
    });

    it('wants a staged s3 source', () => {
        expect(() =>
            buildSeedvrRequest({
                ...base,
                sourceUri: 'https://x',
                request: { ...video, options: { scale: 2 } },
            }),
        ).toThrow('staged');
    });

    it('names the source the task needs, read from the asset original first', () => {
        expect(upscaleSource({ ...video })).toEqual({
            ...video.video,
            accepts: ['source/original', 'proxy/viewing'],
        });
        expect(() => upscaleSource({ task: 'text-to-video' as never })).toThrow(SeedvrContractError);
    });

    it('reads an image asset from its original first too', () => {
        expect(
            upscaleSource({ task: 'image-upscale', image: { kind: 'asset', assetId: 'i' } }).accepts,
        ).toEqual(['source/original', 'proxy/viewing', 'still/thumbnail']);
    });

    it("keeps the caller's own accepts and leaves a URL source alone", () => {
        const own = { kind: 'asset', assetId: 'a', accepts: ['proxy/viewing'] };
        expect(upscaleSource({ task: 'video-upscale', video: own })).toEqual(own);
        const url = { kind: 'url', url: 'https://x/clip.mp4' };
        expect(upscaleSource({ task: 'video-upscale', video: url })).toEqual(url);
    });
});

describe('the API schema', () => {
    const body = (input: Record<string, unknown>) => ({
        model: { providerId: 'internal', providerModelId: 'huggingface/Comfy-Org/SeedVR2#3b' },
        input,
    });

    it('accepts a video job and an image job', () => {
        expect(
            UpscaleRequestSchema.safeParse(
                body({ task: 'video-upscale', video: { kind: 'asset', assetId: 'a' }, options: { scale: 2 } }),
            ).success,
        ).toBe(true);
        expect(
            UpscaleRequestSchema.safeParse(
                body({ task: 'image-upscale', image: { kind: 'url', url: 'https://x/y.png' }, options: { resolution: 1440 } }),
            ).success,
        ).toBe(true);
    });

    it.each([
        { task: 'video-upscale', video: { kind: 'asset', assetId: 'a' }, options: {} },
        { task: 'video-upscale', video: { kind: 'asset', assetId: 'a' }, options: { scale: 2, resolution: 720 } },
        { task: 'video-upscale', video: { kind: 'asset', assetId: 'a' }, options: { scale: 5 } },
        { task: 'video-upscale', video: { kind: 'asset', assetId: 'a' }, options: { scale: 2, x: 1 } },
        { task: 'dub', video: { kind: 'asset', assetId: 'a' }, options: { scale: 2 } },
        { task: 'video-upscale', video: { kind: 'asset', assetId: 'a' } },
    ])('rejects %j', (input) => {
        expect(UpscaleRequestSchema.safeParse(body(input)).success).toBe(false);
    });
});

function result(over: Record<string, unknown> = {}, output: Record<string, unknown> = {}) {
    return {
        schema: 'video.upscale-result.v1',
        task: 'video-upscale',
        family: 'seedvr2',
        model: 'seedvr2-3b',
        input: { width: 960, height: 540, frames: 48, fps: 24, durationSeconds: 2 },
        output: {
            uri: `${PREFIX}output.mp4`,
            contentType: 'video/mp4',
            width: 1920,
            height: 1080,
            frames: 48,
            fps: 24,
            durationSeconds: 2,
            hasAudio: false,
            sizeBytes: 1000,
            sha256: 'a'.repeat(64),
            ...output,
        },
        resolution: 1080,
        seed: 42,
        colorFix: 'wavelet',
        batches: 16,
        computeSeconds: 12.5,
        hardware: { gpuName: 'NVIDIA L40S', gpuCount: 1, gpuMemoryBytes: 46e9, hostMemoryBytes: 32e9 },
        provenance: { image: 'seedvr-serving@1.0.0' },
        ...over,
    };
}

describe('parseSeedvrResult', () => {
    it('accepts a good result and keeps its facts', () => {
        const parsed = parseSeedvrResult(result(), PREFIX);
        expect(parsed.output).toMatchObject({
            bucket: 'io',
            key: 'runtime/seedvr/async-output/results/job-1/output.mp4',
            width: 1920,
            frames: 48,
        });
        expect(parsed.computeSeconds).toBe(12.5);
        expect(parsed.hardware?.gpuName).toBe('NVIDIA L40S');
        expect(parsed.batches).toBe(16);
    });

    it('reports whether the output carries the input audio', () => {
        expect(parseSeedvrResult(result({}, { hasAudio: true }), PREFIX).output.hasAudio).toBe(true);
        expect(parseSeedvrResult(result(), PREFIX).output.hasAudio).toBe(false);
    });

    it('accepts an image result and requires a single frame', () => {
        const image = result(
            { task: 'image-upscale', input: { width: 64, height: 48, frames: 1, fps: 0, durationSeconds: 0 } },
            { uri: `${PREFIX}output.png`, contentType: 'image/png', frames: 1, fps: 0, durationSeconds: 0 },
        );
        expect(parseSeedvrResult(image, PREFIX).output.contentType).toBe('image/png');
        expect(() => parseSeedvrResult({ ...image, output: { ...(image.output as object), frames: 2 } }, PREFIX)).toThrow('frames');
    });

    it.each([
        [{ schema: 'other' }, {}, 'schema'],
        [{ task: 'text-to-video' }, {}, 'task'],
        [{}, { uri: 's3://other/results/job-1/output.mp4' }, 'result prefix'],
        [{}, { uri: `${PREFIX}../secrets.mp4` }, 'result prefix'],
        [{}, { uri: 'https://x/output.mp4' }, 'result prefix'],
        [{}, { contentType: 'video/webm' }, 'video/mp4'],
        [{}, { sha256: 'xyz' }, 'SHA-256'],
        [{}, { sizeBytes: MAX_UPSCALE_OUTPUT_BYTES + 1 }, 'sizeBytes'],
        [{}, { width: 8000 }, 'width'],
        [{}, { frames: 241 }, 'frames'],
        [{ seed: -1 }, {}, 'seed'],
        [{ batches: 0 }, {}, 'batches'],
    ])('refuses %j %j', (over, output, message) => {
        expect(() => parseSeedvrResult(result(over, output), PREFIX)).toThrow(message);
    });

    it('refuses a non-object', () => {
        expect(() => parseSeedvrResult('x', PREFIX)).toThrow(SeedvrContractError);
    });
});

describe('the limits shared with the container', () => {
    const source = readFileSync(
        resolve(__dirname, '../../../../../extensions/images/seedvr-serving/1.0.0/src/serve.py'),
        'utf-8',
    );
    const grab = (name: string) => {
        const m = new RegExp(`^${name}\\s*=\\s*(.+)$`, 'm').exec(source);
        if (!m) throw new Error(`${name} not found`);
        return m[1]!.replace(/_/g, '');
    };

    it('equal the constants in serve.py', () => {
        expect(Number(grab('MIN_RESOLUTION'))).toBe(SEEDVR_LIMITS.minResolution);
        expect(Number(grab('MAX_RESOLUTION'))).toBe(SEEDVR_LIMITS.maxResolution);
        expect(Number(grab('MAX_LONG_SIDE'))).toBe(SEEDVR_LIMITS.maxLongSide);
        expect(Number(grab('MIN_SCALE'))).toBe(SEEDVR_LIMITS.minScale);
        expect(Number(grab('MAX_SCALE'))).toBe(SEEDVR_LIMITS.maxScale);
        expect(Number(grab('MAX_FRAMES'))).toBe(SEEDVR_LIMITS.maxFrames);
        expect(Number(grab('MAX_FPS'))).toBe(SEEDVR_LIMITS.maxFps);
        expect(grab('MAX_INPUT_VIDEO_BYTES')).toBe('200 * 1024 * 1024');
        expect(MAX_UPSCALE_INPUT_VIDEO_BYTES).toBe(200 * 1024 * 1024);
        expect(grab('MAX_OUTPUT_BYTES')).toBe('200 * 1024 * 1024');
        expect(MAX_UPSCALE_OUTPUT_BYTES).toBe(200 * 1024 * 1024);
    });

    it('name the same tasks, colour fixes and request schema', () => {
        expect(grab('TASKS')).toBe(`(${UPSCALE_TASKS.map((t) => `"${t}"`).join(', ')})`);
        expect(grab('COLOR_FIXES')).toBe('("wavelet", "adain", "none")');
        expect(grab('REQUEST_SCHEMA')).toBe('"video.upscale-request.v1"');
        expect(grab('RESULT_SCHEMA')).toBe('"video.upscale-result.v1"');
    });
});
