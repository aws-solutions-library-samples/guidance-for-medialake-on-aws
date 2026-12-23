/**
 * Tests for self-hosted upscaling (`internal` + `seedvr-async`).
 *
 * The lifecycle is the image one (routed, pinned before submit, parked, polled on the pinned
 * Deployment); these cover what is upscale-specific: the request contract, the source video or
 * image staged under the Deployment's input prefix, and the MP4 or PNG read only from the job's
 * own result prefix, checked against its recorded SHA-256, stored with its type and priced on
 * compute seconds.
 */

import { createHash } from 'node:crypto';

import { GetObjectCommand, PutObjectCommand } from '@aws-sdk/client-s3';
import { DescribeEndpointCommand, SageMakerClient } from '@aws-sdk/client-sagemaker';
import { mockClient } from 'aws-sdk-client-mock';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { JobRouting, RoutePinStore } from '../../application/pinned-route.js';
import { resetServingInstanceCache } from '../../infra/serving-instance.js';
import type { RuntimeDescriptorClient, RuntimeModelView } from '../../infra/runtime-descriptors.js';
import type { HydratedJobPayload } from '../../infra/sqs-client.js';
import { singleTypeFixtureView } from '../infra/runtime-fixture.js';

const submitAsyncRequest = vi.hoisted(() => vi.fn());
const pollAsyncInference = vi.hoisted(() => vi.fn());
const readInputVideo = vi.hoisted(() => vi.fn());

vi.mock('../../infra/drivers/sagemaker-async.js', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../infra/drivers/sagemaker-async.js')>()),
    submitAsyncRequest,
    pollAsyncInference,
}));
vi.mock('../../infra/asset-resolver.js', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../infra/asset-resolver.js')>()),
    readInputVideo,
}));

const { processRuntimeUpscaleStep, RuntimeUpscaleFailedError, RuntimeUpscaleRequestError } =
    await import('../../workers/async-job-worker/runtime-upscale.js');
const { _setRuntimeImageDeps, _resetRuntimeImageDeps } =
    await import('../../workers/async-job-worker/runtime-image.js');
const { PROCESSORS } = await import('../../workers/async-job-worker/processors/index.js');
const { deadlineMsFor, AUDIO_MAX_POLL_ATTEMPTS, AUDIO_REQUEUE_DELAY_SECONDS } =
    await import('../../domain/job-deadlines.js');

const MODEL = 'huggingface/Comfy-Org/SeedVR2#3b';
const DEPLOYMENT = '01JC8ZK00000000000000000SV';
const ROOT = 's3://b/runtime/hf-seedvr/';
const RESULTS = `${ROOT}async-output/results/job-1/`;

let pooledDeployment = false;
const sagemakerMock = mockClient(SageMakerClient);
afterEach(() => {
    pooledDeployment = false;
    sagemakerMock.reset();
    resetServingInstanceCache();
});

function view(): RuntimeModelView {
    const base = singleTypeFixtureView();
    const d = base.deployments[0]!;
    const billing = d.targetDescriptor!.billing;
    return {
        model: { ...base.model, providerModelId: MODEL },
        deployments: [
            {
                ...d,
                deploymentId: DEPLOYMENT,
                targetDescriptor: {
                    ...d.targetDescriptor!,
                    deploymentId: DEPLOYMENT,
                    endpointName: 'ml-dev-hf-seedvr',
                    billing: pooledDeployment
                        ? {
                              ...billing,
                              instanceType: 'ml.g6e.xlarge',
                              instanceTypes: 'ml.g6e.xlarge,ml.g6e.2xlarge',
                          }
                        : billing,
                    io: {
                        bucket: 'b',
                        inputPrefix: 'runtime/hf-seedvr/async-input',
                        outputPrefix: 'runtime/hf-seedvr/async-output',
                        failurePrefix: 'runtime/hf-seedvr/async-failure',
                    },
                },
            },
        ],
    } as RuntimeModelView;
}

class FakeStore implements RoutePinStore {
    routing: JobRouting | null = null;
    async read() {
        return this.routing;
    }
    async pin(routing: JobRouting) {
        this.routing ??= { ...routing };
        return this.routing;
    }
    async recordAcceptance(id: string, acceptance: 'accepted' | 'ambiguous' | 'not_accepted') {
        if (this.routing?.routingDecisionId !== id) return false;
        this.routing = { ...this.routing, acceptance };
        return true;
    }
}

const MP4 = Buffer.from('\u0000\u0000\u0000\u0018ftypmp42-not-really-a-video');
const MP4_SHA = createHash('sha256').update(MP4).digest('hex');
const PNG = Buffer.from('\u0089PNG-not-really-an-image');
const PNG_SHA = createHash('sha256').update(PNG).digest('hex');

let objects: Map<string, Buffer>;
let puts: { bucket: string; key: string; type?: string }[];
let stored: { name: string; bytes: Buffer; type: string | null }[];
let readImage: ReturnType<typeof vi.fn>;

function fakeS3() {
    return {
        send: vi.fn(async (command: unknown) => {
            if (command instanceof PutObjectCommand) {
                const { Bucket, Key, ContentType } = command.input;
                puts.push({ bucket: Bucket!, key: Key!, type: ContentType });
                return {};
            }
            if (command instanceof GetObjectCommand) {
                const body = objects.get(`s3://${command.input.Bucket}/${command.input.Key}`);
                if (!body) throw Object.assign(new Error('NoSuchKey'), { name: 'NoSuchKey' });
                return {
                    ContentLength: body.length,
                    Body: { transformToByteArray: async () => new Uint8Array(body) },
                };
            }
            throw new Error('unexpected command');
        }),
    };
}

const VIDEO_REQUEST = {
    task: 'video-upscale',
    video: { kind: 'asset', assetId: 'a-1' },
    options: { scale: 2 },
};
const IMAGE_REQUEST = {
    task: 'image-upscale',
    image: { kind: 'url', url: 'https://example.com/a.png' },
    options: { resolution: 1080, seed: 3 },
};

function payload(request: Record<string, unknown> = VIDEO_REQUEST): HydratedJobPayload {
    return {
        jobId: 'job-1',
        tenantId: 't-1',
        userId: 'u-1',
        provider: 'internal',
        providerModelId: MODEL,
        invocationType: 'media_upscale',
        requestPayload: request,
    } as unknown as HydratedJobPayload;
}

const HANDLE = {
    itemIndex: 0,
    itemId: 'job-1',
    invocationArn: 'inf-1',
    outputS3Uri: `${ROOT}async-output/assigned-9.out`,
    status: 'InProgress' as const,
    routing: {
        deploymentId: DEPLOYMENT,
        locationId: 'home',
        driverId: 'sagemaker-async',
        driverVersion: '1.0.0',
        routingDecisionId: 'rd-1',
    },
};

function resultJson(over: Record<string, unknown> = {}, output: Record<string, unknown> = {}) {
    const video = (over.task ?? 'video-upscale') === 'video-upscale';
    return Buffer.from(
        JSON.stringify({
            schema: 'video.upscale-result.v1',
            task: video ? 'video-upscale' : 'image-upscale',
            family: 'seedvr2',
            model: 'seedvr2-3b',
            input: {
                width: 960,
                height: 540,
                frames: video ? 48 : 1,
                fps: video ? 24 : 0,
                durationSeconds: video ? 2 : 0,
            },
            output: {
                uri: `${RESULTS}${video ? 'output.mp4' : 'output.png'}`,
                contentType: video ? 'video/mp4' : 'image/png',
                width: 1920,
                height: 1080,
                frames: video ? 48 : 1,
                fps: video ? 24 : 0,
                durationSeconds: video ? 2 : 0,
                hasAudio: false,
                sizeBytes: video ? MP4.length : PNG.length,
                sha256: video ? MP4_SHA : PNG_SHA,
                ...output,
            },
            resolution: 1080,
            seed: 42,
            colorFix: 'wavelet',
            batches: 16,
            computeSeconds: 321.5,
            provenance: { image: 'seedvr-serving@1.0.0' },
            ...over,
        }),
    );
}

beforeEach(() => {
    submitAsyncRequest.mockReset();
    pollAsyncInference.mockReset();
    readInputVideo.mockReset();
    readInputVideo.mockResolvedValue({ bytes: new Uint8Array([9, 9]), contentType: 'video/mp4' });
    objects = new Map();
    puts = [];
    stored = [];
    readImage = vi.fn(async () => ({ bytes: new Uint8Array([1, 2, 3]), contentType: 'image/png' }));
    const store = new FakeStore();
    _setRuntimeImageDeps({
        descriptors: () =>
            ({
                byProviderModelId: async (id: string) => (id === MODEL ? view() : null),
            }) as unknown as RuntimeDescriptorClient,
        pinStore: () => store,
        s3: fakeS3() as never,
        readImage: readImage as never,
        store: (async (_t: string, _j: string, name: string, bytes: Buffer, type: string | null) => {
            stored.push({ name, bytes, type });
            return { bucket: 'media', key: `jobs/job-1/${name}` };
        }) as never,
    });
    submitAsyncRequest.mockResolvedValue({
        inferenceId: 'inf-1',
        outputLocation: HANDLE.outputS3Uri,
        failureLocation: `${ROOT}async-failure/assigned-9.out`,
        resultPrefix: RESULTS,
        endpointName: 'ml-dev-hf-seedvr',
    });
});

afterEach(() => _resetRuntimeImageDeps());

const STEP = { providerInvocations: [], pollAttempts: 0, remainingMs: 600_000 };

describe('the first pickup', () => {
    it('stages the video and submits the upscale contract to the routed Deployment', async () => {
        const outcome = await processRuntimeUpscaleStep(payload(), STEP);
        expect(outcome.outcome).toBe('pending');
        if (outcome.outcome !== 'pending') return;
        expect(outcome.requeueDelaySeconds).toBe(AUDIO_REQUEUE_DELAY_SECONDS);
        // The asset is read from its original first, not its viewing proxy.
        expect(readInputVideo).toHaveBeenCalledWith(
            { kind: 'asset', assetId: 'a-1', accepts: ['source/original', 'proxy/viewing'] },
            't-1',
        );
        expect(readImage).not.toHaveBeenCalled();
        expect(puts).toEqual([
            { bucket: 'b', key: 'runtime/hf-seedvr/async-input/sources/job-1', type: 'video/mp4' },
        ]);
        const call = submitAsyncRequest.mock.calls[0]![0];
        expect(call.target.deploymentId).toBe(DEPLOYMENT);
        expect(call.body(RESULTS)).toEqual({
            schema: 'video.upscale-request.v1',
            tenantId: 't-1',
            jobId: 'job-1',
            input: {
                task: 'video-upscale',
                videoUri: 's3://b/runtime/hf-seedvr/async-input/sources/job-1',
            },
            options: { scale: 2 },
            output: { resultPrefix: RESULTS },
        });
    });

    it('stages an image through the image reader', async () => {
        await processRuntimeUpscaleStep(payload(IMAGE_REQUEST), STEP);
        expect(readImage).toHaveBeenCalledWith(
            { kind: 'url', url: 'https://example.com/a.png' },
            't-1',
        );
        expect(readInputVideo).not.toHaveBeenCalled();
        const body = submitAsyncRequest.mock.calls[0]![0].body(RESULTS);
        expect(body.input).toEqual({
            task: 'image-upscale',
            imageUri: 's3://b/runtime/hf-seedvr/async-input/sources/job-1',
        });
        expect(body.options).toEqual({ resolution: 1080, seed: 3 });
    });

    it.each([
        [{ task: 'video-upscale', options: { scale: 2 } }, 'input.video is required'],
        [{ ...VIDEO_REQUEST, image: { kind: 'url', url: 'https://x/y.png' } }, 'does not belong'],
        [{ ...VIDEO_REQUEST, options: {} }, 'exactly one'],
        [{ ...VIDEO_REQUEST, options: { scale: 2, resolution: 1080 } }, 'exactly one'],
        [{ ...VIDEO_REQUEST, options: { scale: 5 } }, 'options.scale'],
        [{ ...VIDEO_REQUEST, options: { resolution: 30 } }, 'options.resolution'],
        [{ ...VIDEO_REQUEST, options: { scale: 2, steps: 50 } }, 'not supported'],
        [{ ...VIDEO_REQUEST, options: { scale: 2, colorFix: 'x' } }, 'colorFix'],
        [{ ...VIDEO_REQUEST, task: 'text-to-video' }, 'input.task'],
    ])('refuses a bad request before any Deployment is chosen (%j)', async (request, message) => {
        await expect(processRuntimeUpscaleStep(payload(request), STEP)).rejects.toThrow(message);
        await expect(processRuntimeUpscaleStep(payload(request), STEP)).rejects.toBeInstanceOf(
            RuntimeUpscaleRequestError,
        );
        expect(submitAsyncRequest).not.toHaveBeenCalled();
    });

    it('turns an unreadable source into a request error', async () => {
        readInputVideo.mockRejectedValue(new Error('Could not read the input video: HTTP 404'));
        await expect(processRuntimeUpscaleStep(payload(), STEP)).rejects.toMatchObject({
            statusCode: 422,
            message: expect.stringContaining('input video'),
        });
    });

    it('is registered for the media_upscale job type', () => {
        expect(PROCESSORS.media_upscale).toBeDefined();
    });
});

describe('a later pickup', () => {
    const later = { providerInvocations: [HANDLE], pollAttempts: 3, remainingMs: 600_000 };
    const succeeded = () =>
        pollAsyncInference.mockResolvedValue({
            status: 'succeeded',
            resultUri: `${RESULTS}result.json`,
        });

    it('stays pending while the endpoint works', async () => {
        pollAsyncInference.mockResolvedValue({ status: 'pending' });
        const outcome = await processRuntimeUpscaleStep(payload(), later);
        expect(outcome.outcome).toBe('pending');
        expect(submitAsyncRequest).not.toHaveBeenCalled();
    });

    it('stores the MP4 after checking it against result.json', async () => {
        succeeded();
        objects.set(`${RESULTS}result.json`, resultJson());
        objects.set(`${RESULTS}output.mp4`, MP4);
        const outcome = await processRuntimeUpscaleStep(payload(), later);
        if (outcome.outcome !== 'done') throw new Error('expected done');
        expect(stored).toEqual([{ name: 'upscaled-0.mp4', bytes: MP4, type: 'video/mp4' }]);
        expect(outcome.generated.mediaOutputs).toEqual([
            expect.objectContaining({
                s3Uri: 's3://media/jobs/job-1/upscaled-0.mp4',
                contentType: 'video/mp4',
                width: 1920,
                height: 1080,
                frames: 48,
                fps: 24,
                durationSeconds: 2,
                hasAudio: false,
                sha256: MP4_SHA,
            }),
        ]);
        expect(outcome.generated.usage).toEqual({
            outputs: 1,
            videoSeconds: 2,
            computeSeconds: 321.5,
        });
        expect(outcome.generated.result).toMatchObject({
            task: 'video-upscale',
            family: 'seedvr2',
            seed: 42,
            output: { width: 1920, height: 1080, frames: 48 },
            provider: { profile: 'seedvr-async', deploymentId: DEPLOYMENT },
        });
        expect(outcome.providerInvocations[0]!.status).toBe('Completed');
    });

    it('stores a PNG for an image job and counts one image', async () => {
        succeeded();
        objects.set(`${RESULTS}result.json`, resultJson({ task: 'image-upscale' }));
        objects.set(`${RESULTS}output.png`, PNG);
        const outcome = await processRuntimeUpscaleStep(payload(IMAGE_REQUEST), later);
        if (outcome.outcome !== 'done') throw new Error('expected done');
        expect(stored).toEqual([{ name: 'upscaled-0.png', bytes: PNG, type: 'image/png' }]);
        expect(outcome.generated.usage).toEqual({ outputs: 1, images: 1, computeSeconds: 321.5 });
        expect(outcome.generated.mediaOutputs[0]).not.toHaveProperty('fps');
    });

    it('refuses an answer for the other task', async () => {
        succeeded();
        objects.set(`${RESULTS}result.json`, resultJson({ task: 'image-upscale' }));
        objects.set(`${RESULTS}output.png`, PNG);
        await expect(processRuntimeUpscaleStep(payload(), later)).rejects.toThrow('answered a');
        expect(stored).toEqual([]);
    });

    it('reports and prices the pool that served a pooled Deployment', async () => {
        pooledDeployment = true;
        resetServingInstanceCache();
        sagemakerMock.reset();
        sagemakerMock.on(DescribeEndpointCommand).resolves({
            ProductionVariants: [
                {
                    VariantName: 'AllTraffic',
                    InstancePools: [
                        { InstanceType: 'ml.g6e.xlarge', CurrentInstanceCount: 0 },
                        { InstanceType: 'ml.g6e.2xlarge', CurrentInstanceCount: 1 },
                    ],
                },
            ],
        });
        succeeded();
        objects.set(`${RESULTS}result.json`, resultJson());
        objects.set(`${RESULTS}output.mp4`, MP4);
        const outcome = await processRuntimeUpscaleStep(payload(), later);
        if (outcome.outcome !== 'done') throw new Error('expected done');
        expect(outcome.generated.pricedInstance).toMatchObject({ instanceType: 'ml.g6e.2xlarge' });
        expect(outcome.generated.result).toMatchObject({
            provider: { instanceType: 'ml.g6e.2xlarge' },
        });
    });

    it('refuses output whose bytes do not match result.json', async () => {
        succeeded();
        objects.set(`${RESULTS}result.json`, resultJson());
        objects.set(`${RESULTS}output.mp4`, Buffer.from('x'.repeat(MP4.length)));
        await expect(processRuntimeUpscaleStep(payload(), later)).rejects.toThrow('SHA-256');
        expect(stored).toEqual([]);
    });

    it('never reads a result or an output outside the job prefix', async () => {
        pollAsyncInference.mockResolvedValue({
            status: 'succeeded',
            resultUri: 's3://b/other/result.json',
        });
        await expect(processRuntimeUpscaleStep(payload(), later)).rejects.toBeInstanceOf(
            RuntimeUpscaleFailedError,
        );
        succeeded();
        objects.set(`${RESULTS}result.json`, resultJson({}, { uri: 's3://b/secrets/key.mp4' }));
        await expect(processRuntimeUpscaleStep(payload(), later)).rejects.toThrow('contract');
        expect(stored).toEqual([]);
    });

    it('fails the job when the endpoint reports failure', async () => {
        pollAsyncInference.mockResolvedValue({ status: 'failed', reason: 'CUDA out of memory' });
        await expect(processRuntimeUpscaleStep(payload(), later)).rejects.toThrow(
            'Upscaling failed',
        );
    });
});

describe('the deadline', () => {
    it('covers a scale-to-zero cold start for upscale jobs', () => {
        expect(deadlineMsFor('media_upscale', 'internal')).toBeGreaterThan(
            AUDIO_MAX_POLL_ATTEMPTS * AUDIO_REQUEUE_DELAY_SECONDS * 1000,
        );
    });
});
