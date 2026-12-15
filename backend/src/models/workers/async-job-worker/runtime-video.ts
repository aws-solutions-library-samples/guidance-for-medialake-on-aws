/**
 * Video generation on a self-hosted (`internal`) model served by the `diffusers-video-async`
 * profile (Wan 2.2, LTX-2).
 *
 * The lifecycle is `runtime-image.ts`'s and shares its helpers: route to one of the model's
 * Deployments, pin the job to it before submitting, submit, park, and poll the pinned
 * Deployment until the endpoint answers. Never another Deployment once one accepted.
 *
 * What is video-specific:
 * - the request is the profile adapter's `video.diffusers-request.v1`, validated before any
 *   Deployment is chosen;
 * - an optional first frame (`input.image` or an https `input.imageUrl`) is staged like an
 *   image-to-image source;
 * - on completion `result.json` is validated, the MP4 is read from the job's own result prefix,
 *   checked against the SHA-256 the container recorded, and stored as the job's media output
 *   (`video/mp4`);
 * - usage is `videoSeconds` and `outputs` plus the container's `computeSeconds`, which a
 *   self-hosted model is priced on at its instance's hourly rate (`perComputeSecond`).
 *
 * A clip is minutes of GPU time behind a scale-to-zero endpoint, so this never waits inline:
 * start and park.
 */

import { createHash } from 'node:crypto';

import { Logger } from '@aws-lambda-powertools/logger';

import { submitPinned } from '../../application/pinned-route.js';
import { GATEWAY_FETCH_MAX_BYTES } from '../../application/transfer-broker.js';
import {
    AUDIO_MAX_POLL_ATTEMPTS,
    AUDIO_REQUEUE_DELAY_SECONDS,
} from '../../domain/job-deadlines.js';
import type { HandleRouting } from '../../domain/job-routing.js';
import { isThrottlingError } from '../../infra/aws-errors.js';
import {
    SageMakerInvocationError,
    endpointFromTarget,
    parseS3Uri,
    pollAsyncInference,
    resultPrefixFor,
    sagemakerAcceptanceOf,
    submitAsyncRequest,
    type SageMakerEndpointEntry,
} from '../../infra/drivers/sagemaker-async.js';
import type { ProviderInvocationHandle } from '../../infra/invocation-repository.js';
import {
    DIFFUSERS_VIDEO_ASYNC_PROFILE,
    DiffusersVideoContractError,
    MAX_GENERATED_VIDEO_BYTES,
    buildDiffusersVideoRequest,
    parseDiffusersVideoResult,
    videoSourceImage,
    type DiffusersVideoResult,
    type StoredVideoRequest,
} from '../../infra/profiles/diffusers-video-async.js';
import type { HydratedJobPayload } from '../../infra/sqs-client.js';
import { resolveServingInstance, type PricedInstance } from '../../infra/serving-instance.js';
import type { RouteDecision } from '../../application/route-chooser.js';
import {
    RuntimeImageFailedError,
    RuntimeImageRequestError,
    locationsFor,
    modelView,
    pinnedTarget,
    readCopiedHome,
    readObject,
    runtimeImageDeps,
    stageSource,
    transferSource,
    type Pinned,
} from './runtime-image.js';
import {
    runProviderTask,
    type ProviderTaskAdapter,
    type TaskStepContext,
} from './provider-task.js';

const logger = new Logger({ serviceName: 'models-runtime-video' });

/** A self-hosted video generation the endpoint reported failed, or that broke its contract. */
export class RuntimeVideoFailedError extends RuntimeImageFailedError {
    constructor(message: string, statusCode = 502) {
        super(message, statusCode);
        this.name = 'RuntimeVideoFailedError';
    }
}

/** The request's own fault: answered 422 and never retried. */
export class RuntimeVideoRequestError extends RuntimeImageRequestError {
    constructor(message: string) {
        super(message);
        this.name = 'RuntimeVideoRequestError';
    }
}

type VideoRequestPayload = StoredVideoRequest;

/** Validate the request with stand-in locations: no Deployment is chosen for a bad one. */
function checkRequest(payload: HydratedJobPayload): {
    request: VideoRequestPayload;
    image: ReturnType<typeof videoSourceImage>;
} {
    const request = payload.requestPayload as unknown as VideoRequestPayload;
    try {
        const image = videoSourceImage(request);
        buildDiffusersVideoRequest({
            tenantId: payload.tenantId,
            jobId: payload.jobId,
            request,
            ...(image ? { imageUri: 's3://check/source' } : {}),
            resultPrefix: 's3://check/results/',
        });
        return { request, image };
    } catch (error) {
        if (error instanceof DiffusersVideoContractError) {
            throw new RuntimeVideoRequestError(error.message);
        }
        throw error;
    }
}

async function submit(
    payload: HydratedJobPayload,
    decision: RouteDecision,
    request: VideoRequestPayload,
    image: ReturnType<typeof videoSourceImage>,
): Promise<ProviderInvocationHandle> {
    const target = decision.target;
    const entry = endpointFromTarget(target);
    const imageUri = !image
        ? undefined
        : entry.gateway
          ? await transferSource(payload, decision, image)
          : await stageSource(payload, entry, image);
    const submission = await submitAsyncRequest({
        target,
        jobId: payload.jobId,
        logFields: { profile: DIFFUSERS_VIDEO_ASYNC_PROFILE, imageToVideo: Boolean(imageUri) },
        body: (resultPrefix) =>
            buildDiffusersVideoRequest({
                tenantId: payload.tenantId,
                jobId: payload.jobId,
                request,
                ...(imageUri ? { imageUri } : {}),
                resultPrefix,
            }),
    });
    return {
        itemIndex: 0,
        itemId: payload.jobId,
        invocationArn: submission.inferenceId,
        outputS3Uri: submission.outputLocation,
        status: 'InProgress',
    };
}

type Done = { resultUri: string };

function task(
    payload: HydratedJobPayload,
    request: VideoRequestPayload,
    image: ReturnType<typeof videoSourceImage>,
    pinned: { current?: Pinned },
): ProviderTaskAdapter<Done, Done> {
    const deps = runtimeImageDeps();
    const label = () => pinned.current?.entry.endpointName ?? '(not routed)';
    return {
        name: 'sagemaker-async',
        units: 1,
        webhook: 'none',
        policy: {
            inlineWaitMs: 0,
            resumeWaitMs: 0,
            backoff: { startMs: 5_000, maxMs: 15_000, growth: 1.5 },
            pollDelaySeconds: AUDIO_REQUEUE_DELAY_SECONDS,
            throttleDelaySeconds: AUDIO_REQUEUE_DELAY_SECONDS,
            maxPickups: AUDIO_MAX_POLL_ATTEMPTS,
            tailReserveMs: 90_000,
        },
        async start() {
            const context = await deps.routeContext(payload);
            const result = await submitPinned({
                chooser: deps.chooser,
                view: await modelView(payload),
                idempotencyKey: payload.jobId,
                store: deps.pinStore(payload),
                submit: (decision) => submit(payload, decision, request, image),
                acceptanceOf: sagemakerAcceptanceOf,
                ...(context ? { context } : {}),
            });
            const routing: HandleRouting = {
                deploymentId: result.routing.deploymentId,
                locationId: result.routing.locationId,
                driverId: result.routing.driverId,
                driverVersion: result.routing.driverVersion,
                routingDecisionId: result.routing.routingDecisionId,
            };
            pinned.current = { entry: endpointFromTarget(result.decision.target), routing };
            return { state: 'started', handle: { ...result.handle, routing } };
        },
        async check(handle) {
            const entry = endpointFromTarget(await pinnedTarget(payload, handle));
            pinned.current = { entry, routing: handle.routing! };
            const poll = await pollAsyncInference(locationsFor(handle, entry, payload.jobId));
            if (poll.status === 'failed') return { state: 'failed', reason: poll.reason };
            if (poll.status === 'pending') return { state: 'pending', status: 'pending' };
            return { state: 'done', result: { resultUri: poll.resultUri } };
        },
        classify: (error) =>
            isThrottlingError(error) ||
            (error instanceof SageMakerInvocationError && error.throttled)
                ? { kind: 'throttled' }
                : { kind: 'fatal' },
        combine: ([result]) => result!,
        failure: ([first]) =>
            new RuntimeVideoFailedError(
                `Video generation failed on '${label()}': ${first!.reason}`,
            ),
        timeout: () =>
            new RuntimeVideoFailedError(
                `Video generation did not complete within ${AUDIO_MAX_POLL_ATTEMPTS} polls on '${label()}'.`,
            ),
    };
}

async function readResult(
    resultUri: string,
    entry: SageMakerEndpointEntry,
    jobId: string,
): Promise<DiffusersVideoResult> {
    const expected = `${resultPrefixFor(entry, jobId)}result.json`;
    if (resultUri !== expected) {
        // The acknowledgement is model output; only the job's own result is read.
        throw new RuntimeVideoFailedError(`the endpoint acknowledged ${resultUri}, not ${expected}`);
    }
    const loc = parseS3Uri(expected);
    const raw = await readObject(loc.bucket, loc.key, 1024 * 1024, entry);
    try {
        return parseDiffusersVideoResult(
            JSON.parse(raw.toString('utf-8')),
            resultPrefixFor(entry, jobId),
        );
    } catch (error) {
        throw new RuntimeVideoFailedError(
            `result.json broke the ${DIFFUSERS_VIDEO_ASYNC_PROFILE} contract: ${
                error instanceof Error ? error.message : String(error)
            }`,
        );
    }
}

export interface RuntimeVideoGenerated {
    /** Set when a pool of instance types served the job: the type to price at. */
    pricedInstance?: PricedInstance;
    result: Record<string, unknown>;
    mediaOutputs: Record<string, unknown>[];
    usage: { outputs: number; videoSeconds: number; computeSeconds?: number };
}

async function storeVideo(
    payload: HydratedJobPayload,
    request: VideoRequestPayload,
    result: DiffusersVideoResult,
    pinned: Pinned,
    handle: ProviderInvocationHandle,
): Promise<RuntimeVideoGenerated> {
    const deps = runtimeImageDeps();
    const serving = await resolveServingInstance(pinned.entry, result.hardware);
    const { video } = result;
    const bytes =
        pinned.entry.gateway && video.sizeBytes > GATEWAY_FETCH_MAX_BYTES
            ? await readCopiedHome(payload, pinned, video.bucket, video.key, MAX_GENERATED_VIDEO_BYTES)
            : await readObject(video.bucket, video.key, MAX_GENERATED_VIDEO_BYTES, pinned.entry);
    const digest = createHash('sha256').update(bytes).digest('hex');
    if (digest !== video.sha256 || bytes.length !== video.sizeBytes) {
        throw new RuntimeVideoFailedError(`${video.uri} does not match its recorded SHA-256 and size`);
    }
    const stored = await deps.store(
        payload.tenantId,
        payload.jobId,
        'video-0.mp4',
        bytes,
        'video/mp4',
        {
            ...(payload.callerContext?.sessionId
                ? { sessionId: payload.callerContext.sessionId }
                : {}),
            ...(payload.callerContext?.turnId ? { turnId: payload.callerContext.turnId } : {}),
        },
    );
    if (!stored) {
        throw new RuntimeVideoFailedError(
            `The generated video could not be stored for job ${payload.jobId}: no output bucket configured`,
        );
    }
    const mediaOutputs = [
        {
            index: 0,
            s3Bucket: stored.bucket,
            s3Key: stored.key,
            s3Uri: `s3://${stored.bucket}/${stored.key}`,
            contentType: 'video/mp4',
            width: video.width,
            height: video.height,
            frames: video.frames,
            fps: video.fps,
            durationSeconds: video.durationSeconds,
            hasAudio: video.hasAudio,
            sizeBytes: bytes.length,
            sha256: video.sha256,
        },
    ];
    return {
        ...(serving.priced ? { pricedInstance: serving.priced } : {}),
        result: {
            videoCount: 1,
            ...(request.prompt ? { prompt: request.prompt } : {}),
            task: result.task,
            pipeline: result.pipeline,
            family: result.family,
            seed: result.seed,
            steps: result.steps,
            guidanceScale: result.guidanceScale,
            provenance: result.provenance,
            provider: {
                profile: DIFFUSERS_VIDEO_ASYNC_PROFILE,
                endpointName: pinned.entry.endpointName,
                inferenceId: handle.invocationArn,
                deploymentId: pinned.routing.deploymentId,
                locationId: pinned.routing.locationId,
                ...(serving.instanceType ? { instanceType: serving.instanceType } : {}),
                ...(pinned.entry.billing.region ? { region: pinned.entry.billing.region } : {}),
            },
        },
        mediaOutputs,
        usage: {
            outputs: 1,
            videoSeconds: video.durationSeconds,
            ...(result.computeSeconds !== undefined ? { computeSeconds: result.computeSeconds } : {}),
        },
    };
}

export type RuntimeVideoStep =
    | {
          outcome: 'pending';
          providerInvocations: ProviderInvocationHandle[];
          requeueDelaySeconds: number;
      }
    | {
          outcome: 'done';
          generated: RuntimeVideoGenerated;
          providerInvocations: ProviderInvocationHandle[];
      };

/** One pickup of an `internal` video job. */
export async function processRuntimeVideoStep(
    payload: HydratedJobPayload,
    step: TaskStepContext,
): Promise<RuntimeVideoStep> {
    const { request, image } = checkRequest(payload);
    const pinned: { current?: Pinned } = {};
    const outcome = await runProviderTask(task(payload, request, image, pinned), payload, step);
    if (outcome.state === 'pending') {
        return {
            outcome: 'pending',
            providerInvocations: outcome.providerInvocations,
            requeueDelaySeconds: outcome.requeueDelaySeconds,
        };
    }
    const handle = outcome.providerInvocations[0]!;
    const current = pinned.current ?? {
        entry: endpointFromTarget(await pinnedTarget(payload, handle)),
        routing: handle.routing!,
    };
    const result = await readResult(outcome.output.resultUri, current.entry, payload.jobId);
    const generated = await storeVideo(payload, request, result, current, handle);
    logger.info('Runtime video generation completed', {
        jobId: payload.jobId,
        endpointName: current.entry.endpointName,
        task: result.task,
        frames: result.video.frames,
    });
    return {
        outcome: 'done',
        generated,
        providerInvocations: [{ ...handle, status: 'Completed' }],
    };
}
