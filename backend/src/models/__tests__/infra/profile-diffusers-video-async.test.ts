/**
 * The `diffusers-video-async` contract adapter: the request it builds, the result it accepts,
 * and the limits it shares with the serving container.
 */

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { describe, expect, it } from 'vitest';

import {
    DIFFUSERS_VIDEO_LIMITS,
    MAX_GENERATED_VIDEO_BYTES,
    DiffusersVideoContractError,
    buildDiffusersVideoRequest,
    parseDiffusersVideoResult,
} from '../../infra/profiles/diffusers-video-async.js';

const PREFIX = 's3://b/results/job-1/';
const SHA = 'a'.repeat(64);

const build = (request: Record<string, unknown>, imageUri?: string) =>
    buildDiffusersVideoRequest({
        tenantId: 't',
        jobId: 'j',
        request: request as never,
        ...(imageUri ? { imageUri } : {}),
        resultPrefix: PREFIX,
    });

describe('buildDiffusersVideoRequest', () => {
    it('maps the stored request onto the container contract', () => {
        expect(
            build({
                prompt: 'p',
                durationSeconds: 4,
                options: { numFrames: 49, fps: 12, width: 832, height: 480, guidanceScale: 3.5 },
            }),
        ).toEqual({
            schema: 'video.diffusers-request.v1',
            tenantId: 't',
            jobId: 'j',
            input: { prompt: 'p' },
            options: {
                durationSeconds: 4,
                numFrames: 49,
                fps: 12,
                width: 832,
                height: 480,
                guidanceScale: 3.5,
            },
            output: { resultPrefix: PREFIX },
        });
    });

    it('accepts WIDTHxHEIGHT as options.size', () => {
        expect(build({ prompt: 'p', options: { size: '1280x720' } }).options).toEqual({
            width: 1280,
            height: 720,
        });
    });

    it.each([
        [{}, 'prompt is required'],
        [{ prompt: 'p', options: { width: 1280, height: 736 } }, 'pixels'],
        [{ prompt: 'p', options: { width: 250, height: 256 } }, 'width'],
        [{ prompt: 'p', options: { width: 1288, height: 256 } }, 'width'],
        [{ prompt: 'p', options: { width: 500, height: 256 } }, 'multiple of 16'],
        [{ prompt: 'p', options: { numFrames: 8 } }, 'numFrames'],
        [{ prompt: 'p', options: { fps: 7 } }, 'fps'],
        [{ prompt: 'p', options: { steps: 61 } }, 'steps'],
        [{ prompt: 'p', options: { seed: -1 } }, 'seed'],
        [{ prompt: 'p', durationSeconds: 11 }, 'durationSeconds'],
        [{ prompt: 'p', options: { loras: [] } }, 'not supported'],
    ])('refuses %j', (request, message) => {
        expect(() => build(request)).toThrow(DiffusersVideoContractError);
        expect(() => build(request)).toThrow(message);
    });

    it('wants the first frame staged to s3 first', () => {
        expect(() => build({ prompt: 'p' }, 'https://x/y.png')).toThrow('s3://');
        expect(build({ prompt: 'p' }, 's3://b/in/src').input.imageUri).toBe('s3://b/in/src');
    });
});

describe('parseDiffusersVideoResult', () => {
    const good = (video: Record<string, unknown> = {}) => ({
        schema: 'video.diffusers-result.v1',
        task: 'image-to-video',
        pipeline: 'WanPipeline',
        family: 'wan-ti2v',
        video: {
            uri: `${PREFIX}video.mp4`,
            contentType: 'video/mp4',
            width: 1280,
            height: 704,
            frames: 121,
            fps: 24,
            durationSeconds: 5.042,
            hasAudio: true,
            sizeBytes: 1000,
            sha256: SHA,
            ...video,
        },
        seed: 1,
        steps: 50,
        guidanceScale: 5,
    });

    it('accepts a result under the job prefix', () => {
        const r = parseDiffusersVideoResult(good(), PREFIX);
        expect(r.video).toMatchObject({ bucket: 'b', key: 'results/job-1/video.mp4', hasAudio: true });
        expect(r.task).toBe('image-to-video');
    });

    it.each([
        [{ uri: 's3://other/results/job-1/video.mp4' }],
        [{ uri: `${PREFIX}../x.mp4` }],
        [{ contentType: 'video/webm' }],
        [{ sha256: 'zz' }],
        [{ frames: 500 }],
        [{ sizeBytes: MAX_GENERATED_VIDEO_BYTES + 1 }],
    ])('refuses a video with %j', (video) => {
        expect(() => parseDiffusersVideoResult(good(video), PREFIX)).toThrow(
            DiffusersVideoContractError,
        );
    });

    it('refuses another schema and task', () => {
        expect(() => parseDiffusersVideoResult({ ...good(), schema: 'image.diffusers-result.v1' }, PREFIX)).toThrow('schema');
        expect(() => parseDiffusersVideoResult({ ...good(), task: 'text-to-image' }, PREFIX)).toThrow('task');
    });
});

describe('the limits shared with the container', () => {
    it('equal the VIDEO_* constants in serve.py', () => {
        const source = readFileSync(
            resolve(
                __dirname,
                '../../../../../extensions/images/hf-diffusers-serving/1.0.0/src/serve.py',
            ),
            'utf-8',
        );
        const grab = (name: string) => {
            const m = new RegExp(`^${name}\\s*=\\s*(.+)$`, 'm').exec(source);
            if (!m) throw new Error(`${name} not found`);
            return m[1]!.replace(/_/g, '');
        };
        const [minSide, maxSide] = grab('VIDEO_MIN_SIDE, VIDEO_MAX_SIDE').split(',').map(Number);
        expect([minSide, maxSide]).toEqual([DIFFUSERS_VIDEO_LIMITS.minSide, DIFFUSERS_VIDEO_LIMITS.maxSide]);
        expect(grab('VIDEO_MAX_PIXELS')).toBe(`${DIFFUSERS_VIDEO_LIMITS.maxSide} * 720`);
        const [minFrames, maxFrames] = grab('VIDEO_MIN_FRAMES, VIDEO_MAX_FRAMES').split(',').map(Number);
        expect([minFrames, maxFrames]).toEqual([DIFFUSERS_VIDEO_LIMITS.minFrames, DIFFUSERS_VIDEO_LIMITS.maxFrames]);
        const [minFps, maxFps] = grab('VIDEO_MIN_FPS, VIDEO_MAX_FPS').split(',').map(Number);
        expect([minFps, maxFps]).toEqual([DIFFUSERS_VIDEO_LIMITS.minFps, DIFFUSERS_VIDEO_LIMITS.maxFps]);
        expect(Number(grab('VIDEO_MAX_SECONDS'))).toBe(DIFFUSERS_VIDEO_LIMITS.maxSeconds);
        expect(Number(grab('VIDEO_MAX_STEPS'))).toBe(DIFFUSERS_VIDEO_LIMITS.maxSteps);
        expect(grab('MAX_VIDEO_BYTES')).toBe('200 * 1024 * 1024');
        expect(MAX_GENERATED_VIDEO_BYTES).toBe(200 * 1024 * 1024);
    });
});
