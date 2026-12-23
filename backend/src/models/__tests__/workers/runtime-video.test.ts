/**
 * Tests for self-hosted video generation (`internal` + `diffusers-video-async`).
 *
 * The lifecycle is the image one (routed, pinned before submit, parked, polled on the pinned
 * Deployment); these cover what is video-specific: the request contract, the first frame staged
 * under the Deployment's input prefix, and the MP4 read only from the job's own result prefix and
 * checked against its recorded SHA-256, stored as `video/mp4`, and priced on compute seconds.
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
const readTargetObject = vi.hoisted(() => vi.fn());

vi.mock('../../infra/drivers/sagemaker-async.js', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../infra/drivers/sagemaker-async.js')>()),
    submitAsyncRequest,
    pollAsyncInference,
    readTargetObject,
}));

const { processRuntimeVideoStep, RuntimeVideoFailedError, RuntimeVideoRequestError } =
    await import('../../workers/async-job-worker/runtime-video.js');
const { _setRuntimeImageDeps, _resetRuntimeImageDeps } =
    await import('../../workers/async-job-worker/runtime-image.js');
const { processMediaGenerationStep } =
    await import('../../workers/async-job-worker/media-generator.js');
const { deadlineMsFor, AUDIO_MAX_POLL_ATTEMPTS, AUDIO_REQUEUE_DELAY_SECONDS } =
    await import('../../domain/job-deadlines.js');

const MODEL = 'huggingface/Wan-AI/Wan2.2-TI2V-5B-Diffusers#default';
const DEPLOYMENT = '01JC8ZK00000000000000000WN';
const ROOT = 's3://b/runtime/hf-wan/';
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
                    endpointName: 'ml-dev-hf-wan',
                    billing: pooledDeployment
                        ? {
                              ...billing,
                              instanceType: 'ml.g6e.xlarge',
                              instanceTypes: 'ml.g6e.xlarge,ml.g6e.2xlarge',
                          }
                        : billing,
                    io: {
                        bucket: 'b',
                        inputPrefix: 'runtime/hf-wan/async-input',
                        outputPrefix: 'runtime/hf-wan/async-output',
                        failurePrefix: 'runtime/hf-wan/async-failure',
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

function payload(
    request: Record<string, unknown> = { prompt: 'a lighthouse at dusk' },
): HydratedJobPayload {
    return {
        jobId: 'job-1',
        tenantId: 't-1',
        userId: 'u-1',
        provider: 'internal',
        providerModelId: MODEL,
        invocationType: 'video_generation',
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

function resultJson(video: Record<string, unknown> = {}) {
    return Buffer.from(
        JSON.stringify({
            schema: 'video.diffusers-result.v1',
            task: 'text-to-video',
            pipeline: 'WanPipeline',
            family: 'wan-ti2v',
            video: {
                uri: `${RESULTS}video.mp4`,
                contentType: 'video/mp4',
                width: 1280,
                height: 704,
                frames: 121,
                fps: 24,
                durationSeconds: 5.042,
                hasAudio: false,
                sizeBytes: MP4.length,
                sha256: MP4_SHA,
                ...video,
            },
            seed: 7,
            steps: 50,
            guidanceScale: 5,
            computeSeconds: 412.5,
            provenance: { image: 'hf-diffusers-serving@1.0.0' },
        }),
    );
}

beforeEach(() => {
    submitAsyncRequest.mockReset();
    pollAsyncInference.mockReset();
    objects = new Map();
    puts = [];
    stored = [];
    readImage = vi.fn(async () => ({
        bytes: new Uint8Array([1, 2, 3]),
        contentType: 'image/jpeg',
    }));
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
        endpointName: 'ml-dev-hf-wan',
    });
});

afterEach(() => _resetRuntimeImageDeps());

const STEP = { providerInvocations: [], pollAttempts: 0, remainingMs: 600_000 };

describe('the first pickup', () => {
    it('submits the video contract to the routed Deployment and parks', async () => {
        const outcome = await processRuntimeVideoStep(
            payload({
                prompt: 'a lighthouse at dusk',
                durationSeconds: 3,
                options: { size: '1280x704', fps: 24, steps: 30, seed: 7, negativePrompt: 'blur' },
            }),
            STEP,
        );
        expect(outcome.outcome).toBe('pending');
        if (outcome.outcome !== 'pending') return;
        expect(outcome.requeueDelaySeconds).toBe(AUDIO_REQUEUE_DELAY_SECONDS);
        const call = submitAsyncRequest.mock.calls[0]![0];
        expect(call.target.deploymentId).toBe(DEPLOYMENT);
        expect(call.body(RESULTS)).toEqual({
            schema: 'video.diffusers-request.v1',
            tenantId: 't-1',
            jobId: 'job-1',
            input: { prompt: 'a lighthouse at dusk', negativePrompt: 'blur' },
            options: {
                durationSeconds: 3,
                width: 1280,
                height: 704,
                fps: 24,
                steps: 30,
                seed: 7,
            },
            output: { resultPrefix: RESULTS },
        });
        expect(puts).toEqual([]);
    });

    it('stages a first frame under the Deployment input prefix', async () => {
        await processRuntimeVideoStep(
            payload({ prompt: 'pan left', image: { kind: 'asset', assetId: 'a-1' } }),
            STEP,
        );
        expect(readImage).toHaveBeenCalledWith({ kind: 'asset', assetId: 'a-1' }, 't-1');
        expect(puts).toEqual([
            { bucket: 'b', key: 'runtime/hf-wan/async-input/sources/job-1', type: 'image/jpeg' },
        ]);
        const body = submitAsyncRequest.mock.calls[0]![0].body(RESULTS);
        expect(body.input.imageUri).toBe('s3://b/runtime/hf-wan/async-input/sources/job-1');
    });

    it('reads an https imageUrl as the first frame', async () => {
        await processRuntimeVideoStep(
            payload({ prompt: 'zoom', imageUrl: 'https://example.com/a.png' }),
            STEP,
        );
        expect(readImage).toHaveBeenCalledWith(
            { kind: 'url', url: 'https://example.com/a.png' },
            't-1',
        );
    });

    it.each([
        [{ prompt: 'p', imageUrl: 'data:image/png;base64,AAAA' }, 'https URL'],
        [{ prompt: 'p', options: { scheduler: 'ddim' } }, 'not supported'],
        [{ prompt: 'p', options: { numFrames: 500 } }, 'numFrames'],
        [{ prompt: 'p', options: { size: '2560x1440' } }, 'width'],
        [{ prompt: 'p', options: { width: 704 } }, 'go together'],
        [{ prompt: 'p', durationSeconds: 10, options: { fps: 30 } }, 'frames'],
        [{ imageUrl: 'https://example.com/a.png' }, 'prompt is required'],
    ])('refuses a bad request before any Deployment is chosen (%j)', async (request, message) => {
        await expect(processRuntimeVideoStep(payload(request), STEP)).rejects.toThrow(message);
        await expect(processRuntimeVideoStep(payload(request), STEP)).rejects.toBeInstanceOf(
            RuntimeVideoRequestError,
        );
        expect(submitAsyncRequest).not.toHaveBeenCalled();
    });

    it('is reached from the media processor for the internal provider', async () => {
        const outcome = await processMediaGenerationStep(payload(), 'video', {
            ...STEP,
            allowQueue: true,
        });
        expect(outcome.outcome).toBe('pending');
        expect(submitAsyncRequest).toHaveBeenCalledOnce();
    });

    it('is queue-only and video-only for the internal provider', async () => {
        await expect(
            processMediaGenerationStep(payload(), 'video', { ...STEP, allowQueue: false }),
        ).rejects.toThrow('queued job');
        await expect(
            processMediaGenerationStep(payload(), 'audio', { ...STEP, allowQueue: true }),
        ).rejects.toThrow('video here');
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
        const outcome = await processRuntimeVideoStep(payload(), later);
        expect(outcome.outcome).toBe('pending');
        expect(submitAsyncRequest).not.toHaveBeenCalled();
    });

    it('stores the MP4 after checking it against result.json', async () => {
        succeeded();
        objects.set(`${RESULTS}result.json`, resultJson());
        objects.set(`${RESULTS}video.mp4`, MP4);
        const outcome = await processRuntimeVideoStep(payload(), later);
        if (outcome.outcome !== 'done') throw new Error('expected done');
        expect(stored).toEqual([{ name: 'video-0.mp4', bytes: MP4, type: 'video/mp4' }]);
        expect(outcome.generated.mediaOutputs).toEqual([
            expect.objectContaining({
                s3Uri: 's3://media/jobs/job-1/video-0.mp4',
                contentType: 'video/mp4',
                width: 1280,
                height: 704,
                frames: 121,
                fps: 24,
                durationSeconds: 5.042,
                sha256: MP4_SHA,
            }),
        ]);
        expect(outcome.generated.usage).toEqual({
            outputs: 1,
            videoSeconds: 5.042,
            computeSeconds: 412.5,
        });
        expect(outcome.generated.result).toMatchObject({
            videoCount: 1,
            seed: 7,
            pipeline: 'WanPipeline',
            provider: { profile: 'diffusers-video-async', deploymentId: DEPLOYMENT },
        });
        expect(outcome.providerInvocations[0]!.status).toBe('Completed');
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
        objects.set(`${RESULTS}video.mp4`, MP4);
        const outcome = await processRuntimeVideoStep(payload(), later);
        if (outcome.outcome !== 'done') throw new Error('expected done');
        expect(outcome.generated.pricedInstance).toMatchObject({ instanceType: 'ml.g6e.2xlarge' });
        expect(outcome.generated.result).toMatchObject({
            provider: { instanceType: 'ml.g6e.2xlarge' },
        });
    });

    it('refuses a video whose bytes do not match result.json', async () => {
        succeeded();
        objects.set(`${RESULTS}result.json`, resultJson());
        objects.set(`${RESULTS}video.mp4`, Buffer.from('tampered-bytes-of-the-same-length!!'.slice(0, MP4.length)));
        await expect(processRuntimeVideoStep(payload(), later)).rejects.toThrow('SHA-256');
        expect(stored).toEqual([]);
    });

    it('never reads a result or a video outside the job prefix', async () => {
        pollAsyncInference.mockResolvedValue({
            status: 'succeeded',
            resultUri: 's3://b/other/result.json',
        });
        await expect(processRuntimeVideoStep(payload(), later)).rejects.toBeInstanceOf(
            RuntimeVideoFailedError,
        );
        succeeded();
        objects.set(`${RESULTS}result.json`, resultJson({ uri: 's3://b/secrets/key.mp4' }));
        await expect(processRuntimeVideoStep(payload(), later)).rejects.toThrow('contract');
        expect(stored).toEqual([]);
    });

    it('refuses a result that is not an MP4', async () => {
        succeeded();
        objects.set(`${RESULTS}result.json`, resultJson({ contentType: 'video/webm' }));
        await expect(processRuntimeVideoStep(payload(), later)).rejects.toThrow('video/mp4');
    });

    it('fails the job when the endpoint reports failure', async () => {
        pollAsyncInference.mockResolvedValue({ status: 'failed', reason: 'CUDA out of memory' });
        await expect(processRuntimeVideoStep(payload(), later)).rejects.toThrow(
            'Video generation failed',
        );
    });
});

describe('the deadline', () => {
    it('covers a scale-to-zero cold start for internal video jobs only', () => {
        expect(deadlineMsFor('video_generation', 'internal')).toBeGreaterThan(
            AUDIO_MAX_POLL_ATTEMPTS * AUDIO_REQUEUE_DELAY_SECONDS * 1000,
        );
        expect(deadlineMsFor('video_generation', 'fal')).toBeLessThan(
            deadlineMsFor('video_generation', 'internal'),
        );
    });
});
