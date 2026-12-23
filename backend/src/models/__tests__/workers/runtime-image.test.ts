/**
 * Tests for self-hosted image generation (`internal` + `diffusers-async`).
 *
 * The lifecycle is the audio SageMaker one (routed, pinned before submit, parked, polled on
 * the pinned Deployment); these cover what is image-specific: the request contract, staging
 * the source image under the Deployment's input prefix, and reading the result only from the
 * job's own result prefix with each PNG checked against its recorded SHA-256.
 */

import { createHash } from 'node:crypto';

import { GetObjectCommand, PutObjectCommand } from '@aws-sdk/client-s3';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DescribeEndpointCommand, SageMakerClient } from '@aws-sdk/client-sagemaker';
import { mockClient } from 'aws-sdk-client-mock';
import { resetServingInstanceCache } from '../../infra/serving-instance.js';

import type { JobRouting, RoutePinStore } from '../../application/pinned-route.js';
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

const {
    processRuntimeImageStep,
    _setRuntimeImageDeps,
    _resetRuntimeImageDeps,
    RuntimeImageFailedError,
    RuntimeImageRequestError,
} = await import('../../workers/async-job-worker/runtime-image.js');
const { processImageGenerationStep } =
    await import('../../workers/async-job-worker/image-generator.js');
const { deadlineMsFor, AUDIO_MAX_POLL_ATTEMPTS, AUDIO_REQUEUE_DELAY_SECONDS } =
    await import('../../domain/job-deadlines.js');

const MODEL = 'huggingface/black-forest-labs/FLUX.1-schnell#default';
const DEPLOYMENT = '01JC8ZK00000000000000000FX';
const ROOT = 's3://b/runtime/hf-flux/';
const RESULTS = `${ROOT}async-output/results/job-1/`;


// A pooled Deployment lists two instance types; SageMaker serves from the second.
let pooledDeployment = false;
const sagemakerMock = mockClient(SageMakerClient);
function poolBilling<T extends Record<string, string | undefined>>(billing: T): T {
    return pooledDeployment
        ? { ...billing, instanceType: 'ml.p5.4xlarge', instanceTypes: 'ml.p5.4xlarge,ml.p4de.24xlarge' }
        : billing;
}
function servedByPool() {
    pooledDeployment = true;
    resetServingInstanceCache();
    sagemakerMock.reset();
    sagemakerMock.on(DescribeEndpointCommand).resolves({
        ProductionVariants: [
            {
                VariantName: 'AllTraffic',
                InstancePools: [
                    { InstanceType: 'ml.p5.4xlarge', CurrentInstanceCount: 0 },
                    { InstanceType: 'ml.p4de.24xlarge', CurrentInstanceCount: 1 },
                ],
            },
        ],
    });
}
afterEach(() => {
    pooledDeployment = false;
    sagemakerMock.reset();
    resetServingInstanceCache();
});

function view(): RuntimeModelView {
    const base = singleTypeFixtureView();
    const d = base.deployments[0]!;
    return {
        model: { ...base.model, providerModelId: MODEL },
        deployments: [
            {
                ...d,
                deploymentId: DEPLOYMENT,
                targetDescriptor: {
                    ...d.targetDescriptor!,
                    deploymentId: DEPLOYMENT,
                    endpointName: 'ml-dev-hf-flux',
                    billing: poolBilling(d.targetDescriptor!.billing),
                    io: {
                        bucket: 'b',
                        inputPrefix: 'runtime/hf-flux/async-input',
                        outputPrefix: 'runtime/hf-flux/async-output',
                        failurePrefix: 'runtime/hf-flux/async-failure',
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

const PNG = Buffer.from('not-really-a-png-but-bytes');
const PNG_SHA = createHash('sha256').update(PNG).digest('hex');

let objects: Map<string, Buffer>;
let puts: { bucket: string; key: string; type?: string }[];
let stored: { name: string; bytes: Buffer }[];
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
    request: Record<string, unknown> = { prompt: 'a lighthouse' },
): HydratedJobPayload {
    return {
        jobId: 'job-1',
        tenantId: 't-1',
        userId: 'u-1',
        provider: 'internal',
        providerModelId: MODEL,
        invocationType: 'image_generation',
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

function resultJson(image: Record<string, unknown> = {}) {
    return Buffer.from(
        JSON.stringify({
            schema: 'image.diffusers-result.v1',
            task: 'text-to-image',
            pipeline: 'FluxPipeline',
            images: [
                {
                    uri: `${RESULTS}images/0.png`,
                    contentType: 'image/png',
                    width: 1024,
                    height: 1024,
                    sizeBytes: PNG.length,
                    sha256: PNG_SHA,
                    ...image,
                },
            ],
            seed: 7,
            steps: 4,
            guidanceScale: 0,
            computeSeconds: 2.5,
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
        store: (async (_t: string, _j: string, name: string, bytes: Buffer) => {
            stored.push({ name, bytes });
            return { bucket: 'media', key: `jobs/job-1/${name}` };
        }) as never,
    });
    submitAsyncRequest.mockResolvedValue({
        inferenceId: 'inf-1',
        outputLocation: HANDLE.outputS3Uri,
        failureLocation: `${ROOT}async-failure/assigned-9-error.out`,
        resultPrefix: RESULTS,
        endpointName: 'ml-dev-hf-flux',
    });
});

afterEach(() => _resetRuntimeImageDeps());

const STEP = { providerInvocations: [], pollAttempts: 0, remainingMs: 600_000 };

describe('the first pickup', () => {
    it('submits the diffusers contract to the routed Deployment and parks', async () => {
        const outcome = await processRuntimeImageStep(
            payload({
                prompt: 'a lighthouse',
                config: { size: '1024x1024', steps: 4 },
                options: { seed: 7 },
            }),
            STEP,
        );
        expect(outcome.outcome).toBe('pending');
        if (outcome.outcome !== 'pending') return;
        expect(outcome.requeueDelaySeconds).toBe(AUDIO_REQUEUE_DELAY_SECONDS);
        expect(outcome.providerInvocations[0]).toMatchObject({
            invocationArn: 'inf-1',
            outputS3Uri: HANDLE.outputS3Uri,
            routing: { deploymentId: DEPLOYMENT },
        });
        const call = submitAsyncRequest.mock.calls[0]![0];
        expect(call.target.deploymentId).toBe(DEPLOYMENT);
        expect(call.body(RESULTS)).toEqual({
            schema: 'image.diffusers-request.v1',
            tenantId: 't-1',
            jobId: 'job-1',
            input: { prompt: 'a lighthouse' },
            options: { width: 1024, height: 1024, steps: 4, seed: 7 },
            output: { resultPrefix: RESULTS },
        });
        expect(puts).toEqual([]);
    });

    it('stages an image-to-image source under the Deployment input prefix', async () => {
        await processRuntimeImageStep(
            payload({
                prompt: 'night',
                image: { kind: 'asset', assetId: 'a-1' },
                options: { strength: 0.4 },
            }),
            STEP,
        );
        expect(readImage).toHaveBeenCalledWith({ kind: 'asset', assetId: 'a-1' }, 't-1');
        expect(puts).toEqual([
            {
                bucket: 'b',
                key: 'runtime/hf-flux/async-input/sources/job-1',
                type: 'image/jpeg',
            },
        ]);
        const body = submitAsyncRequest.mock.calls[0]![0].body(RESULTS);
        expect(body.input).toEqual({
            prompt: 'night',
            imageUri: 's3://b/runtime/hf-flux/async-input/sources/job-1',
            strength: 0.4,
        });
    });

    it('stages a ControlNet control image and passes its mode and scale', async () => {
        await processRuntimeImageStep(
            payload({
                prompt: 'a castle',
                controlImage: { kind: 'asset', assetId: 'edges-1' },
                options: { controlMode: 2, controlnetConditioningScale: 0.7 },
            }),
            STEP,
        );
        expect(readImage).toHaveBeenCalledWith({ kind: 'asset', assetId: 'edges-1' }, 't-1');
        expect(puts).toEqual([
            { bucket: 'b', key: 'runtime/hf-flux/async-input/controls/job-1', type: 'image/jpeg' },
        ]);
        const body = submitAsyncRequest.mock.calls[0]![0].body(RESULTS);
        expect(body.input).toEqual({
            prompt: 'a castle',
            controlImageUri: 's3://b/runtime/hf-flux/async-input/controls/job-1',
        });
        expect(body.options).toEqual({ controlMode: 2, controlnetConditioningScale: 0.7 });
    });

    it('refuses a control image together with a source image, before any Deployment', async () => {
        await expect(
            processRuntimeImageStep(
                payload({
                    prompt: 'p',
                    image: { kind: 'asset', assetId: 'a-1' },
                    controlImage: { kind: 'asset', assetId: 'a-2' },
                }),
                STEP,
            ),
        ).rejects.toBeInstanceOf(RuntimeImageRequestError);
        expect(submitAsyncRequest).not.toHaveBeenCalled();
    });

    it('transfers a source for a location Deployment through the broker and records it', async () => {
        const gateway = {
            functionArn: 'arn:aws:lambda:eu-central-1:111122223333:function:gw',
            region: 'eu-central-1',
        };
        const transfer = vi.fn(async () => ({
            direction: 'input' as const,
            sourceUri: 's3://home-pipeline/modelctl-transfer/t-1/job-1/source',
            targetUri: `s3://loc-io/models-io/${DEPLOYMENT}/job-1/input/source`,
            sourceLocationId: 'home',
            targetLocationId: 'loc-a',
            bytes: 3,
            sha256: 'c2hh',
            estimatedCostUsd: null,
            copiedAt: '2026-11-16T00:00:00Z',
        }));
        const recordTransfer = vi.fn(async () => true);
        const remote = view();
        remote.deployments[0] = {
            ...remote.deployments[0]!,
            locationId: 'loc-a',
            targetDescriptor: { ...remote.deployments[0]!.targetDescriptor!, locationId: 'loc-a', gateway },
        };
        remote.model = {
            ...remote.model,
            placement: {
                ...remote.model.placement,
                members: [{ ...remote.model.placement.members[0]!, locationId: 'loc-a' }],
            },
        };
        _setRuntimeImageDeps({
            descriptors: () =>
                ({ byProviderModelId: async () => remote }) as unknown as RuntimeDescriptorClient,
            pinStore: () => new FakeStore(),
            s3: fakeS3() as never,
            readImage: readImage as never,
            transfer: transfer as never,
            recordTransfer: recordTransfer as never,
            stagingBucket: () => 'home-pipeline',
        });
        await processRuntimeImageStep(
            payload({ prompt: 'night', image: { kind: 'asset', assetId: 'a-1' } }),
            STEP,
        );
        // Staged under home's transfer prefix, not the location's bucket.
        expect(puts).toEqual([
            { bucket: 'home-pipeline', key: 'modelctl-transfer/t-1/job-1/source', type: 'image/jpeg' },
        ]);
        expect(transfer).toHaveBeenCalledWith(
            expect.objectContaining({ jobId: 'job-1', deploymentId: DEPLOYMENT }),
        );
        expect(recordTransfer).toHaveBeenCalledWith('t-1', 'job-1', expect.any(String), expect.anything());
        const body = submitAsyncRequest.mock.calls[0]![0].body(RESULTS);
        expect(body.input.imageUri).toBe(`s3://loc-io/models-io/${DEPLOYMENT}/job-1/input/source`);
    });

    it('refuses a bad request before any Deployment is chosen', async () => {
        await expect(
            processRuntimeImageStep(payload({ prompt: 'p', options: { scheduler: 'ddim' } }), STEP),
        ).rejects.toBeInstanceOf(RuntimeImageRequestError);
        expect(submitAsyncRequest).not.toHaveBeenCalled();
    });

    it('is reached from the image processor for the internal provider', async () => {
        const outcome = await processImageGenerationStep(payload(), STEP);
        expect(outcome.outcome).toBe('pending');
        expect(submitAsyncRequest).toHaveBeenCalledOnce();
    });
});

describe('a later pickup', () => {
    const later = {
        providerInvocations: [HANDLE],
        pollAttempts: 3,
        remainingMs: 600_000,
    };

    it('stays pending while the endpoint works', async () => {
        pollAsyncInference.mockResolvedValue({ status: 'pending' });
        const outcome = await processRuntimeImageStep(payload(), later);
        expect(outcome.outcome).toBe('pending');
        expect(pollAsyncInference).toHaveBeenCalledWith({
            outputLocation: HANDLE.outputS3Uri,
            failureLocation: `${ROOT}async-failure/assigned-9-error.out`,
            resultPrefix: RESULTS,
        });
        expect(submitAsyncRequest).not.toHaveBeenCalled();
    });

    it('stores each image after checking it against result.json', async () => {
        pollAsyncInference.mockResolvedValue({
            status: 'succeeded',
            resultUri: `${RESULTS}result.json`,
        });
        objects.set(`${RESULTS}result.json`, resultJson());
        objects.set(`${RESULTS}images/0.png`, PNG);
        const outcome = await processRuntimeImageStep(payload(), later);
        expect(outcome.outcome).toBe('done');
        if (outcome.outcome !== 'done') return;
        expect(stored).toEqual([{ name: 'image-0.png', bytes: PNG }]);
        expect(outcome.generated.mediaOutputs).toEqual([
            expect.objectContaining({
                s3Uri: 's3://media/jobs/job-1/image-0.png',
                contentType: 'image/png',
                width: 1024,
                height: 1024,
                sha256: PNG_SHA,
            }),
        ]);
        expect(outcome.generated.usage).toEqual({
            images: 1,
            megapixels: (1024 * 1024) / 1e6,
            inferenceSteps: 4,
            computeSeconds: 2.5,
        });
        expect(outcome.generated.result).toMatchObject({
            seed: 7,
            pipeline: 'FluxPipeline',
            provider: {
                profile: 'diffusers-async',
                deploymentId: DEPLOYMENT,
                endpointName: 'ml-dev-hf-flux',
            },
        });
        expect(outcome.providerInvocations[0]!.status).toBe('Completed');
    });

    it('reports and prices the pool that served a pooled Deployment', async () => {
        servedByPool();
        pollAsyncInference.mockResolvedValue({
            status: 'succeeded',
            resultUri: `${RESULTS}result.json`,
        });
        objects.set(`${RESULTS}result.json`, resultJson());
        objects.set(`${RESULTS}images/0.png`, PNG);
        const outcome = await processRuntimeImageStep(payload(), later);
        if (outcome.outcome !== 'done') throw new Error('expected done');
        expect(outcome.generated.result).toMatchObject({
            provider: { instanceType: 'ml.p4de.24xlarge' },
        });
        expect(outcome.generated.pricedInstance).toMatchObject({
            instanceType: 'ml.p4de.24xlarge',
        });
    });

    it('does not price a single-type Deployment against the list price', async () => {
        pollAsyncInference.mockResolvedValue({
            status: 'succeeded',
            resultUri: `${RESULTS}result.json`,
        });
        objects.set(`${RESULTS}result.json`, resultJson());
        objects.set(`${RESULTS}images/0.png`, PNG);
        const outcome = await processRuntimeImageStep(payload(), later);
        if (outcome.outcome !== 'done') throw new Error('expected done');
        expect(outcome.generated.pricedInstance).toBeUndefined();
        expect(sagemakerMock.commandCalls(DescribeEndpointCommand)).toHaveLength(0);
    });

    it('copies an output over the gateway fetch limit home through the broker', async () => {
        const big = Buffer.alloc(5_000_000, 7);
        const bigSha = createHash('sha256').update(big).digest('hex');
        const gateway = {
            functionArn: 'arn:aws:lambda:eu-central-1:111122223333:function:gw',
            region: 'eu-central-1',
        };
        const remote = view();
        remote.deployments[0] = {
            ...remote.deployments[0]!,
            locationId: 'loc-a',
            targetDescriptor: { ...remote.deployments[0]!.targetDescriptor!, locationId: 'loc-a', gateway },
        };
        const store = new FakeStore();
        store.routing = {
            ...HANDLE.routing,
            locationId: 'loc-a',
            installationId: 'iid-1',
            attempt: 0,
            acceptance: 'accepted',
            decidedAt: '2026-11-17T00:00:00Z',
        };
        const home = 's3://home-pipeline/modelctl-transfer/t-1/job-1/output/images/0.png';
        const transfer = vi.fn(async () => ({
            direction: 'output' as const,
            sourceUri: `${RESULTS}images/0.png`,
            targetUri: home,
            sourceLocationId: 'loc-a',
            targetLocationId: 'home',
            bytes: big.length,
            sha256: 'x',
            estimatedCostUsd: 0.0001,
            copiedAt: '2026-11-17T00:00:00Z',
        }));
        const recordTransfer = vi.fn(async () => true);
        _setRuntimeImageDeps({
            descriptors: () =>
                ({ byProviderModelId: async () => remote }) as unknown as RuntimeDescriptorClient,
            pinStore: () => store,
            s3: fakeS3() as never,
            readImage: readImage as never,
            transfer: transfer as never,
            recordTransfer: recordTransfer as never,
            store: (async (_t: string, _j: string, name: string, bytes: Buffer) => {
                stored.push({ name, bytes });
                return { bucket: 'media', key: `jobs/job-1/${name}` };
            }) as never,
        });
        pollAsyncInference.mockResolvedValue({ status: 'succeeded', resultUri: `${RESULTS}result.json` });
        // result.json is small and comes through the gateway; the image does not fit it.
        readTargetObject.mockImplementation(async (_e: unknown, bucket: string, key: string) => {
            if (key.endsWith('result.json')) {
                return new Uint8Array(resultJson({ sizeBytes: big.length, sha256: bigSha }));
            }
            throw new Error(`the gateway was asked for s3://${bucket}/${key}`);
        });
        objects.set(home, big);
        const outcome = await processRuntimeImageStep(payload(), later);
        expect(outcome.outcome).toBe('done');
        expect(transfer).toHaveBeenCalledWith(
            expect.objectContaining({
                direction: 'output',
                sourceUri: `${RESULTS}images/0.png`,
                deploymentId: DEPLOYMENT,
                installationId: 'iid-1',
            }),
        );
        expect(recordTransfer).toHaveBeenCalledWith('t-1', 'job-1', 'rd-1', expect.objectContaining({ direction: 'output' }));
        expect(stored.map((s) => s.name)).toEqual(['image-0.png']);
        expect(createHash('sha256').update(stored[0]!.bytes).digest('hex')).toBe(bigSha);
    });

    it('refuses an image whose bytes do not match result.json', async () => {
        pollAsyncInference.mockResolvedValue({
            status: 'succeeded',
            resultUri: `${RESULTS}result.json`,
        });
        objects.set(`${RESULTS}result.json`, resultJson());
        objects.set(`${RESULTS}images/0.png`, Buffer.from('tampered-bytes-of-same-len'));
        await expect(processRuntimeImageStep(payload(), later)).rejects.toThrow('SHA-256');
        expect(stored).toEqual([]);
    });

    it('never reads a result outside the job prefix', async () => {
        pollAsyncInference.mockResolvedValue({
            status: 'succeeded',
            resultUri: 's3://b/other/result.json',
        });
        await expect(processRuntimeImageStep(payload(), later)).rejects.toBeInstanceOf(
            RuntimeImageFailedError,
        );
        pollAsyncInference.mockResolvedValue({
            status: 'succeeded',
            resultUri: `${RESULTS}result.json`,
        });
        objects.set(`${RESULTS}result.json`, resultJson({ uri: 's3://b/secrets/key.png' }));
        await expect(processRuntimeImageStep(payload(), later)).rejects.toThrow('contract');
        expect(stored).toEqual([]);
    });

    it('fails the job when the endpoint reports failure', async () => {
        pollAsyncInference.mockResolvedValue({
            status: 'failed',
            reason: 'CUDA out of memory',
        });
        await expect(processRuntimeImageStep(payload(), later)).rejects.toThrow(
            'CUDA out of memory',
        );
    });
});

describe('the deadline', () => {
    it('covers a scale-to-zero cold start for internal image jobs only', () => {
        expect(deadlineMsFor('image_generation', 'internal')).toBeGreaterThan(
            AUDIO_MAX_POLL_ATTEMPTS * AUDIO_REQUEUE_DELAY_SECONDS * 1000,
        );
        expect(deadlineMsFor('image_generation', 'fal')).toBeLessThan(
            deadlineMsFor('image_generation', 'internal'),
        );
    });
});
