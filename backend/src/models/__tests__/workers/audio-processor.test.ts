/**
 * Tests for the audio-analysis processors (audio-intelligence).
 *
 * The behaviour that matters is the LIFECYCLE across pickups, because that is what
 * makes a 20-minute GPU separation possible without holding a Lambda for it:
 *
 * - the first pickup routes to the model's Deployment (runtime descriptor + route
 *   chooser), PINS the job to it before submitting, submits and returns `pending`,
 *   persisting the inference id, the location SageMaker assigned and the pinned
 *   Deployment on the handle;
 * - later pickups poll through the PINNED Deployment's target descriptor and stay
 *   `pending` until the endpoint answers — never another Deployment;
 * - the poll bound is a bound, not a timeout guess: exceeding it fails the job, and
 *   the job's own deadline is derived from the same number so the two cannot drift.
 *
 * The model views are the Python-generated fixture (MOSS) and a demucs copy of it;
 * nothing reads `SAGEMAKER_ENDPOINT_MAP`.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import type { HydratedJobPayload } from '../../infra/sqs-client.js';
import type { JobRouting, RoutePinStore } from '../../application/pinned-route.js';
import type {
    RuntimeDescriptorClient,
    RuntimeModelView,
} from '../../infra/runtime-descriptors.js';
import { singleTypeFixtureView } from '../infra/runtime-fixture.js';
import { DescribeEndpointCommand, SageMakerClient } from '@aws-sdk/client-sagemaker';
import { mockClient } from 'aws-sdk-client-mock';
import { resetServingInstanceCache } from '../../infra/serving-instance.js';

const sagemakerMock = mockClient(SageMakerClient);

const submitAsyncInference = vi.hoisted(() => vi.fn());
const pollAsyncInference = vi.hoisted(() => vi.fn());

vi.mock('../../infra/drivers/sagemaker-async.js', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../infra/drivers/sagemaker-async.js')>()),
    submitAsyncInference,
    pollAsyncInference,
}));

const { AUDIO_MAX_POLL_ATTEMPTS, AUDIO_REQUEUE_DELAY_SECONDS } = await import(
    '../../domain/job-deadlines.js'
);
const { AudioAnalysisFailedError, processAudioAnalysis, _setAudioRoutingDeps, _resetAudioRoutingDeps } =
    await import('../../workers/async-job-worker/audio-processor.js');
const { SageMakerInvocationError, SageMakerNotConfiguredError, SageMakerRequestError } = await import(
    '../../infra/drivers/sagemaker-async.js'
);
const { ModelUnavailableError } = await import('../../domain/model-unavailable.js');

/** A view of the fixture re-keyed as another installed model (same driver, own prefixes). */
function modelViewFor(modelId: string, deploymentId: string): RuntimeModelView {
    const view = singleTypeFixtureView();
    const d = view.deployments[0]!;
    const root = `audio-models/${modelId}`;
    return {
        model: { ...view.model, providerModelId: modelId, sourceKey: `package:${modelId}#default` },
        deployments: [
            {
                ...d,
                deploymentId,
                targetDescriptor: {
                    ...d.targetDescriptor!,
                    deploymentId,
                    endpointName: `ml-dev-model-${modelId}`,
                    io: {
                        bucket: 'b',
                        inputPrefix: `${root}/async-input`,
                        outputPrefix: `${root}/async-output`,
                        failurePrefix: `${root}/async-failure`,
                    },
                },
            },
        ],
    };
}

const DEMUCS_DEPLOYMENT = '01JC8ZK00000000000000000DM';
let views: Record<string, RuntimeModelView>;
const ENTRY = {
    endpointName: 'ml-dev-model-demucs-htdemucs',
    inputPrefix: 's3://b/audio-models/demucs-htdemucs/async-input/',
    outputPrefix: 's3://b/audio-models/demucs-htdemucs/async-output/',
    failurePrefix: 's3://b/audio-models/demucs-htdemucs/async-failure/',
};

/** The job item's routing, with `pinJobRoute`'s conditional semantics. */
class FakeStore implements RoutePinStore {
    routing: JobRouting | null = null;
    pins: JobRouting[] = [];
    async read() {
        return this.routing;
    }
    async pin(routing: JobRouting, expectedPrevious: string | null) {
        const ok =
            expectedPrevious === null
                ? this.routing === null || this.routing.routingDecisionId === routing.routingDecisionId
                : this.routing?.routingDecisionId === expectedPrevious && this.routing.acceptance === 'not_accepted';
        if (ok) {
            this.routing = { ...routing };
            this.pins.push(routing);
        }
        return this.routing!;
    }
    async recordAcceptance(id: string, acceptance: 'accepted' | 'ambiguous' | 'not_accepted') {
        if (this.routing?.routingDecisionId !== id || this.routing.acceptance !== 'pending') return false;
        this.routing = { ...this.routing, acceptance };
        return true;
    }
}

let store: FakeStore;
let lookups: string[];

function install(): void {
    _setAudioRoutingDeps({
        descriptors: () =>
            ({
                byProviderModelId: async (id: string) => {
                    lookups.push(id);
                    return views[id] ?? null;
                },
            }) as unknown as RuntimeDescriptorClient,
        pinStore: () => store,
    });
}

function payload(overrides: Partial<HydratedJobPayload> = {}): HydratedJobPayload {
    return {
        jobId: 'job-1',
        tenantId: 't-1',
        userId: 'u-1',
        logicalModelId: 'audio-separation-default',
        aliasId: 'audio-separation-default',
        routeIndex: 0,
        provider: 'internal',
        providerModelId: 'demucs-htdemucs',
        region: '',
        invocationType: 'audio_separation',
        requestPayload: {
            request: {
                mode: 'audio-separate',
                input: {
                    audioUri: 's3://b/executions/t-1/normalized.wav',
                    regions: [{ startMs: 0, endMs: 214000 }],
                },
            },
        },
        ...overrides,
    } as HydratedJobPayload;
}

const ROUTING = {
    deploymentId: DEMUCS_DEPLOYMENT,
    locationId: 'home',
    driverId: 'sagemaker-async',
    driverVersion: '1.0.0',
    routingDecisionId: 'rd_pinned',
};

const HANDLE = {
    itemIndex: 0,
    itemId: 'job-1',
    invocationArn: 'inf-1',
    outputS3Uri: `${ENTRY.outputPrefix}inf-1.out`,
    status: 'InProgress' as const,
    routing: ROUTING,
};

beforeEach(() => {
    submitAsyncInference.mockReset();
    pollAsyncInference.mockReset();
    views = {
        'demucs-htdemucs': modelViewFor('demucs-htdemucs', DEMUCS_DEPLOYMENT),
        'moss-transcribe-diarize-0-9b': singleTypeFixtureView(),
    };
    store = new FakeStore();
    lookups = [];
    install();
});

afterEach(() => {
    _resetAudioRoutingDeps();
});

describe('the first pickup', () => {
    beforeEach(() => {
        submitAsyncInference.mockResolvedValue({
            inferenceId: 'inf-1',
            outputLocation: `${ENTRY.outputPrefix}inf-1.out`,
            failureLocation: `${ENTRY.failurePrefix}inf-1-error.out`,
            resultPrefix: `${ENTRY.outputPrefix}results/job-1/`,
            endpointName: ENTRY.endpointName,
        });
    });

    it('submits and returns pending — never blocks on the model', async () => {
        const outcome = await processAudioAnalysis(payload(), [], 0, 'audio-separate');
        expect(outcome.outcome).toBe('pending');
        expect(submitAsyncInference).toHaveBeenCalledWith(
            expect.objectContaining({
                // The target descriptor of the routed Deployment, never a key or env map.
                target: views['demucs-htdemucs']!.deployments[0]!.targetDescriptor,
                tenantId: 't-1',
                jobId: 'job-1',
                input: expect.objectContaining({
                    audioUri: 's3://b/executions/t-1/normalized.wav',
                    regions: [{ startMs: 0, endMs: 214000 }],
                }),
            }),
        );
    });

    it('persists the inference id AND the location SageMaker assigned', async () => {
        // The assigned output location cannot be recomputed from the inference id, so
        // it has to be carried on the handle or every later pickup polls a key that
        // does not exist.
        const outcome = await processAudioAnalysis(payload(), [], 0, 'audio-separate');
        if (outcome.outcome !== 'pending') throw new Error('expected pending');
        expect(outcome.providerInvocations).toEqual([
            expect.objectContaining({
                invocationArn: 'inf-1',
                outputS3Uri: expect.stringContaining('async-output'),
                status: 'InProgress',
            }),
        ]);
        expect(outcome.requeueDelaySeconds).toBe(AUDIO_REQUEUE_DELAY_SECONDS);
    });

    it('pins the job to the Deployment BEFORE submitting, and the handle names it too', async () => {
        submitAsyncInference.mockImplementation(async () => {
            // The pin is already on the job item when SageMaker is called.
            expect(store.routing).toMatchObject({ deploymentId: DEMUCS_DEPLOYMENT, acceptance: 'pending' });
            return {
                inferenceId: 'inf-1',
                outputLocation: `${ENTRY.outputPrefix}inf-1.out`,
                failureLocation: `${ENTRY.failurePrefix}inf-1-error.out`,
                resultPrefix: `${ENTRY.outputPrefix}results/job-1/`,
                endpointName: ENTRY.endpointName,
            };
        });
        const outcome = await processAudioAnalysis(payload(), [], 0, 'audio-separate');
        if (outcome.outcome !== 'pending') throw new Error('expected pending');
        const routing = store.routing!;
        expect(routing).toMatchObject({
            deploymentId: DEMUCS_DEPLOYMENT,
            locationId: 'home',
            driverId: 'sagemaker-async',
            driverVersion: '1.0.0',
            routingDecisionId: expect.stringMatching(/^rd_[0-9a-f]{32}$/),
            attempt: 0,
            acceptance: 'accepted',
        });
        expect(outcome.providerInvocations[0]!.routing).toEqual({
            deploymentId: routing.deploymentId,
            locationId: routing.locationId,
            driverId: routing.driverId,
            driverVersion: routing.driverVersion,
            routingDecisionId: routing.routingDecisionId,
        });
        expect(lookups).toEqual(['demucs-htdemucs']);
    });

    it('forwards a stems manifest only for structure analysis', async () => {
        const withStems = payload({
            invocationType: 'audio_structure',
            requestPayload: {
                request: {
                    mode: 'audio-structure',
                    input: { audioUri: 's3://b/n.wav', stemsManifestUri: 's3://b/stems.json' },
                },
            },
        });
        await processAudioAnalysis(withStems, [], 0, 'audio-structure');
        expect(submitAsyncInference.mock.calls[0][0].input.stemsManifestUri).toBe(
            's3://b/stems.json',
        );

        // Separation has no stems to reuse — passing one would be meaningless.
        submitAsyncInference.mockClear();
        await processAudioAnalysis(withStems, [], 0, 'audio-separate');
        expect(submitAsyncInference.mock.calls[0][0].input.stemsManifestUri).toBeUndefined();
    });

    it('refuses a request with no audioUri as a caller error', async () => {
        const bad = payload({
            requestPayload: { request: { mode: 'audio-separate', input: {} } },
        });
        await expect(processAudioAnalysis(bad, [], 0, 'audio-separate')).rejects.toThrow(
            SageMakerRequestError,
        );
        expect(submitAsyncInference).not.toHaveBeenCalled();
        // Refused before routing: the request never occupies a Deployment decision.
        expect(store.pins).toEqual([]);
    });
});

describe('no eligible Deployment (MODEL_UNAVAILABLE)', () => {
    it('a model that is not installed is unavailable, and nothing is pinned or sent', async () => {
        const error = await processAudioAnalysis(payload({ providerModelId: 'nope' }), [], 0, 'audio-separate').catch(
            (e: unknown) => e,
        );
        expect(error).toBeInstanceOf(ModelUnavailableError);
        expect((error as InstanceType<typeof ModelUnavailableError>).details.blockingStatus).toBe('not_installed');
        expect(submitAsyncInference).not.toHaveBeenCalled();
        expect(store.pins).toEqual([]);
    });

    it('a Deployment that is not ready names its status', async () => {
        const d = views['demucs-htdemucs']!.deployments[0]!;
        d.status = 'waiting_for_capacity';
        d.statusReason = 'InsufficientCapacity for ml.g5.xlarge';
        const error = (await processAudioAnalysis(payload(), [], 0, 'audio-separate').catch(
            (e: unknown) => e,
        )) as InstanceType<typeof ModelUnavailableError>;
        expect(error).toBeInstanceOf(ModelUnavailableError);
        expect(error.details).toMatchObject({ deploymentId: DEMUCS_DEPLOYMENT, blockingStatus: 'waiting_for_capacity' });
        expect(error.message).toContain('InsufficientCapacity');
        expect(submitAsyncInference).not.toHaveBeenCalled();
    });

    it('an endpoint SageMaker reports missing surfaces as MODEL_UNAVAILABLE', async () => {
        submitAsyncInference.mockRejectedValue(
            new ModelUnavailableError('gone', { blockingStatus: 'endpoint_not_found' }),
        );
        await expect(processAudioAnalysis(payload(), [], 0, 'audio-separate')).rejects.toBeInstanceOf(
            ModelUnavailableError,
        );
        expect(store.routing!.acceptance).toBe('not_accepted');
    });

    it('a deployment with no runtime table wired is a wiring fault', async () => {
        _setAudioRoutingDeps({ descriptors: () => null, pinStore: () => store });
        await expect(processAudioAnalysis(payload(), [], 0, 'audio-separate')).rejects.toBeInstanceOf(
            SageMakerNotConfiguredError,
        );
    });
});

describe('later pickups', () => {
    it('polls the location SageMaker ASSIGNED, not one derived from the inference id', async () => {
        // The handle's output URI deliberately does NOT match what deriving from
        // `invocationArn` would produce, because in reality it does not: SageMaker
        // assigns the response object its own id. A request with
        // `InferenceId: dda89597-…` had its response written to
        // `async-output/93c9c009-….out`. Polling the derived key finds nothing, and
        // since "nothing" is the legitimate still-running answer the job never fails —
        // it polls to the deadline with the work already done.
        const assigned = `${ENTRY.outputPrefix}93c9c009-assigned-by-sagemaker.out`;
        pollAsyncInference.mockResolvedValue({ status: 'pending' });

        await processAudioAnalysis(
            payload(),
            [{ ...HANDLE, invocationArn: 'dda89597-supplied-by-us', outputS3Uri: assigned }],
            1,
            'audio-separate',
        );

        expect(pollAsyncInference).toHaveBeenCalledWith({
            outputLocation: assigned,
            // Shares SageMaker's assigned object name, under the failure prefix.
            failureLocation: `${ENTRY.failurePrefix}93c9c009-assigned-by-sagemaker-error.out`,
            resultPrefix: `${ENTRY.outputPrefix}results/job-1/`,
        });
        expect(submitAsyncInference).not.toHaveBeenCalled();
    });

    it('polls through the PINNED Deployment even when it is no longer the routable one', async () => {
        // The pinned Deployment is updating; a chooser would refuse it — but the request
        // was accepted there, so recovery reads it there and nowhere else.
        views['demucs-htdemucs']!.deployments[0]!.status = 'updating';
        pollAsyncInference.mockResolvedValue({ status: 'pending' });
        const outcome = await processAudioAnalysis(payload(), [HANDLE], 2, 'audio-separate');
        expect(outcome.outcome).toBe('pending');
        expect(pollAsyncInference).toHaveBeenCalledWith(
            expect.objectContaining({ failureLocation: `${ENTRY.failurePrefix}inf-1-error.out` }),
        );
        expect(store.pins).toEqual([]);
        expect(submitAsyncInference).not.toHaveBeenCalled();
    });

    it('fails, never reroutes, when the pinned Deployment is gone', async () => {
        views['demucs-htdemucs']!.deployments = [];
        await expect(processAudioAnalysis(payload(), [HANDLE], 2, 'audio-separate')).rejects.toThrow(
            AudioAnalysisFailedError,
        );
        expect(submitAsyncInference).not.toHaveBeenCalled();
    });

    it('refuses to resume a handle that names no pinned Deployment', async () => {
        const { routing: _r, ...unpinned } = HANDLE;
        void _r;
        await expect(processAudioAnalysis(payload(), [unpinned], 2, 'audio-separate')).rejects.toThrow(
            /no pinned Deployment/,
        );
    });

    it('falls back to the derived location for a handle with no output URI', async () => {
        // The submission always persists one, so this guards an empty handle field:
        // without the fallback the poll would read the key "".
        pollAsyncInference.mockResolvedValue({ status: 'pending' });
        await processAudioAnalysis(
            payload(),
            [{ ...HANDLE, invocationArn: 'inf-1', outputS3Uri: '' }],
            1,
            'audio-separate',
        );
        expect(pollAsyncInference).toHaveBeenCalledWith({
            outputLocation: `${ENTRY.outputPrefix}inf-1.out`,
            failureLocation: `${ENTRY.failurePrefix}inf-1-error.out`,
            resultPrefix: `${ENTRY.outputPrefix}results/job-1/`,
        });
    });

    it('stays pending while the endpoint is still working', async () => {
        pollAsyncInference.mockResolvedValue({ status: 'pending' });
        const outcome = await processAudioAnalysis(payload(), [HANDLE], 5, 'audio-separate');
        expect(outcome.outcome).toBe('pending');
    });

    it('returns the S3 result URI on success, never the result inline', async () => {
        pollAsyncInference.mockResolvedValue({
            status: 'succeeded',
            resultUri: 's3://b/x/result.json',
            summary: { regionsProcessed: 1 },
        });
        const outcome = await processAudioAnalysis(payload(), [HANDLE], 4, 'audio-separate');
        if (outcome.outcome !== 'done') throw new Error('expected done');
        expect(outcome.result.resultUri).toBe('s3://b/x/result.json');
        expect(outcome.result.summary).toEqual({ regionsProcessed: 1 });
        // The pinned Deployment and its billing facts, not a model-wide guess.
        expect(outcome.result.provider).toEqual({
            endpointName: ENTRY.endpointName,
            inferenceId: 'inf-1',
            deploymentId: DEMUCS_DEPLOYMENT,
            locationId: 'home',
            instanceType: 'ml.g5.xlarge',
            region: 'eu-west-1',
        });
        // No stems, no beats, no manifest body — a long asset would breach the item limit.
        expect(JSON.stringify(outcome.result).length).toBeLessThan(500);
        expect(outcome.providerInvocations[0]!.status).toBe('Completed');
    });

    it('reports and prices the pool that served a pooled Deployment', async () => {
        const target = views['demucs-htdemucs']!.deployments[0]!.targetDescriptor!;
        target.billing = {
            ...target.billing,
            instanceType: 'ml.p5.4xlarge',
            instanceTypes: 'ml.p5.4xlarge,ml.p4de.24xlarge',
        };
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
        pollAsyncInference.mockResolvedValue({
            status: 'succeeded',
            resultUri: 's3://b/x/result.json',
            summary: {},
        });
        const outcome = await processAudioAnalysis(payload(), [HANDLE], 4, 'audio-separate');
        if (outcome.outcome !== 'done') throw new Error('expected done');
        expect(outcome.result.provider).toMatchObject({ instanceType: 'ml.p4de.24xlarge' });
        expect(outcome.pricedInstance).toMatchObject({ instanceType: 'ml.p4de.24xlarge' });
        sagemakerMock.reset();
    });

    it('measures computeSeconds only — internal models carry no token counts', async () => {
        pollAsyncInference.mockResolvedValue({
            status: 'succeeded',
            resultUri: 's3://b/x/result.json',
        });
        const outcome = await processAudioAnalysis(payload(), [HANDLE], 7, 'audio-separate');
        if (outcome.outcome !== 'done') throw new Error('expected done');
        expect(outcome.usage).toEqual({ computeSeconds: 7 * AUDIO_REQUEUE_DELAY_SECONDS });
        expect(outcome.usage.inputTokens).toBeUndefined();
        // The poll estimate includes time queued behind other jobs: recorded, never priced.
        expect(outcome.incomplete).toEqual(['computeSeconds']);
    });

    it('fails the job when the endpoint recorded a failure', async () => {
        pollAsyncInference.mockResolvedValue({ status: 'failed', reason: 'CUDA OOM' });
        await expect(
            processAudioAnalysis(payload(), [HANDLE], 3, 'audio-separate'),
        ).rejects.toThrow(AudioAnalysisFailedError);
    });

    it('fails at the poll bound rather than re-driving forever', async () => {
        pollAsyncInference.mockResolvedValue({ status: 'pending' });
        await expect(
            processAudioAnalysis(payload(), [HANDLE], AUDIO_MAX_POLL_ATTEMPTS, 'audio-separate'),
        ).rejects.toThrow(AudioAnalysisFailedError);
    });
});

describe('backpressure', () => {
    it('a throttled submit parks instead of failing, with nothing to resume', async () => {
        // What submitAsyncInference raises for a SageMaker throttle: wrapped, still a
        // throttle, and refused before acceptance.
        submitAsyncInference.mockRejectedValue(
            new SageMakerInvocationError('Rate exceeded', { acceptance: 'not_accepted', throttled: true }),
        );
        const outcome = await processAudioAnalysis(payload(), [], 0, 'audio-separate');
        expect(outcome).toMatchObject({ outcome: 'pending', providerInvocations: [] });
        // Recorded as not_accepted, so the next pickup makes a NEW decision.
        expect(store.routing).toMatchObject({ attempt: 0, acceptance: 'not_accepted' });
        submitAsyncInference.mockResolvedValue({
            inferenceId: 'inf-2',
            outputLocation: `${ENTRY.outputPrefix}inf-2.out`,
            failureLocation: `${ENTRY.failurePrefix}inf-2-error.out`,
            resultPrefix: `${ENTRY.outputPrefix}results/job-1/`,
            endpointName: ENTRY.endpointName,
        });
        await processAudioAnalysis(payload(), [], 1, 'audio-separate');
        expect(store.routing).toMatchObject({ attempt: 1, acceptance: 'accepted' });
        expect(store.pins.map((p) => p.attempt)).toEqual([0, 1]);
    });

    it('an ambiguous submit fails the job and leaves it pinned (no reroute)', async () => {
        submitAsyncInference.mockRejectedValue(
            new SageMakerInvocationError('socket timed out', { acceptance: 'ambiguous' }),
        );
        await expect(processAudioAnalysis(payload(), [], 0, 'audio-separate')).rejects.toBeInstanceOf(
            SageMakerInvocationError,
        );
        expect(store.routing).toMatchObject({ deploymentId: DEMUCS_DEPLOYMENT, acceptance: 'ambiguous' });
    });

    it('a throttled read keeps the inference and parks', async () => {
        pollAsyncInference.mockRejectedValue(
            Object.assign(new Error('SlowDown'), { name: 'ThrottlingException' }),
        );
        const outcome = await processAudioAnalysis(payload(), [HANDLE], 2, 'audio-separate');
        expect(outcome).toMatchObject({ outcome: 'pending', providerInvocations: [HANDLE] });
    });
});

// ── audio-transcribe mode (self-hosted speech models) ─────────────────
//
// MOSS reuses the SageMaker provider task through the processor's `audio-transcribe`
// mode. The transport is identical to separation; what differs is the input field it
// reads (`audioS3Uri`), the additive options it builds, and the I2 envelope it
// returns (a transcript URI + summary, never inline segments).

function transcribePayload(input: Record<string, unknown>): HydratedJobPayload {
    return payload({
        providerModelId: 'moss-transcribe-diarize-0-9b',
        invocationType: 'audio_transcription',
        requestPayload: { request: { mode: 'audio-transcribe', input } },
    });
}

describe('audio-transcribe mode', () => {
    const MOSS = singleTypeFixtureView().deployments[0]!;
    const MOSS_HANDLE = { ...HANDLE, routing: { ...ROUTING, deploymentId: MOSS.deploymentId } };
    beforeEach(() => {
        // The done path reads the pinned MOSS Deployment for real (the fixture, exactly
        // as the Python driver stored it); submit/poll themselves are mocked.
        submitAsyncInference.mockResolvedValue({
            inferenceId: 'inf-1',
            outputLocation: `${ENTRY.outputPrefix}inf-1.out`,
            failureLocation: `${ENTRY.failurePrefix}inf-1-error.out`,
            resultPrefix: `${ENTRY.outputPrefix}results/job-1/`,
            endpointName: ENTRY.endpointName,
        });
    });

    it('reads audioS3Uri and builds additive options (language/profile/maxNewTokens)', async () => {
        await processAudioAnalysis(
            transcribePayload({
                audioS3Uri: 's3://b/executions/t-1/asr.wav',
                regions: [{ startMs: 0, endMs: 5400000 }],
                language: 'en',
                profile: 'reference',
                maxNewTokens: 5120,
            }),
            [],
            0,
            'audio-transcribe',
        );
        const call = submitAsyncInference.mock.calls[0][0];
        expect(call.input.audioUri).toBe('s3://b/executions/t-1/asr.wav');
        expect(call.input.regions).toEqual([{ startMs: 0, endMs: 5400000 }]);
        expect(call.options).toEqual({ language: 'en', profile: 'reference', maxNewTokens: 5120 });
    });

    it('sends no options object when none of the additive fields are present', async () => {
        await processAudioAnalysis(
            transcribePayload({ audioS3Uri: 's3://b/a.wav' }),
            [],
            0,
            'audio-transcribe',
        );
        expect(submitAsyncInference.mock.calls[0][0].options).toBeUndefined();
    });

    it('refuses a transcribe request with no audio URI, naming audioS3Uri', async () => {
        await expect(
            processAudioAnalysis(transcribePayload({}), [], 0, 'audio-transcribe'),
        ).rejects.toThrow(/audioS3Uri/);
        expect(submitAsyncInference).not.toHaveBeenCalled();
    });

    it('returns the I2 transcription envelope from the container ack summary', async () => {
        pollAsyncInference.mockResolvedValue({
            status: 'succeeded',
            resultUri: 's3://b/x/results/job-1/result.json',
            summary: {
                status: 'complete',
                segmentCount: 42,
                speakerCount: 3,
                audioSeconds: 5400,
                incompleteReason: null,
                language: 'en',
            },
        });
        const outcome = await processAudioAnalysis(
            transcribePayload({ audioS3Uri: 's3://b/a.wav' }),
            [MOSS_HANDLE],
            4,
            'audio-transcribe',
        );
        if (outcome.outcome !== 'done') throw new Error('expected done');
        const output = outcome.result.output as Record<string, unknown>;
        expect(output.transcriptUri).toBe('s3://b/x/results/job-1/result.json');
        expect(output.status).toBe('complete');
        expect(output.segmentCount).toBe(42);
        expect(output.speakerCount).toBe(3);
        expect(output.language).toBe('en');
        expect(output.incompleteReason).toBeNull();
        // MOSS diarizes natively.
        expect(output.diarized).toBe(true);
        expect(outcome.result.resultUri).toBe('s3://b/x/results/job-1/result.json');
        // No inline segments — the transcript lives at transcriptUri.
        expect(JSON.stringify(outcome.result)).not.toContain('"segments"');
    });

    it('records audioSeconds alongside computeSeconds when the container acks it', async () => {
        pollAsyncInference.mockResolvedValue({
            status: 'succeeded',
            resultUri: 's3://b/x/result.json',
            summary: { status: 'complete', audioSeconds: 3600 },
        });
        const outcome = await processAudioAnalysis(
            transcribePayload({ audioS3Uri: 's3://b/a.wav' }),
            [MOSS_HANDLE],
            7,
            'audio-transcribe',
        );
        if (outcome.outcome !== 'done') throw new Error('expected done');
        expect(outcome.usage).toEqual({
            computeSeconds: 7 * AUDIO_REQUEUE_DELAY_SECONDS,
            audioSeconds: 3600,
        });
    });

    it('uses the seconds the container reports holding the GPU, and prices them', async () => {
        // a test deployment: six queued MOSS jobs measured 7,440 polled seconds against ~1,220 s of
        // GPU work. The container's own figure is the job's compute; the queue is not.
        pollAsyncInference.mockResolvedValue({
            status: 'succeeded',
            resultUri: 's3://b/x/result.json',
            summary: { status: 'complete', audioSeconds: 943.8, computeSeconds: 183.4 },
        });
        const outcome = await processAudioAnalysis(
            transcribePayload({ audioS3Uri: 's3://b/a.wav' }),
            [MOSS_HANDLE],
            30,
            'audio-transcribe',
        );
        if (outcome.outcome !== 'done') throw new Error('expected done');
        expect(outcome.usage).toEqual({ computeSeconds: 183.4, audioSeconds: 943.8 });
        expect(outcome.incomplete).toEqual([]);
    });

    it('an incomplete run is still a done ack, carrying its reason', async () => {
        pollAsyncInference.mockResolvedValue({
            status: 'succeeded',
            resultUri: 's3://b/x/result.json',
            summary: { status: 'incomplete', incompleteReason: 'token_budget_exhausted' },
        });
        const outcome = await processAudioAnalysis(
            transcribePayload({ audioS3Uri: 's3://b/a.wav' }),
            [MOSS_HANDLE],
            2,
            'audio-transcribe',
        );
        if (outcome.outcome !== 'done') throw new Error('expected done');
        const output = outcome.result.output as Record<string, unknown>;
        expect(output.status).toBe('incomplete');
        expect(output.incompleteReason).toBe('token_budget_exhausted');
    });
});
