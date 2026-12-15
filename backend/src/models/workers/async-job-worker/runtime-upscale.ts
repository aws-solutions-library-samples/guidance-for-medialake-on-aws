/**
 * Video and image upscaling on a self-hosted (`internal`) model served by the `seedvr-async`
 * profile (SeedVR2 3B and 7B).
 *
 * The lifecycle is `runtime-image.ts`'s and shares its helpers: route to one of the model's
 * Deployments, pin the job to it before submitting, submit, park, and poll the pinned
 * Deployment until the endpoint answers. Never another Deployment once one accepted.
 *
 * What is upscale-specific:
 * - the request is the profile adapter's `video.upscale-request.v1`, validated before any
 *   Deployment is chosen;
 * - the source video or image is read (asset or URL), staged under the Deployment's
 *   async-input prefix, and named by `s3://` URI in the request;
 * - on completion `result.json` is validated, the MP4 or PNG is read from the job's own result
 *   prefix, checked against the SHA-256 the container recorded, and stored as the job's media
 *   output;
 * - usage is `videoSeconds` (video) or `images` (image), `outputs`, and the container's
 *   `computeSeconds`, which a self-hosted model is priced on at its instance's hourly rate.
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
    MAX_UPSCALE_OUTPUT_BYTES,
    SEEDVR_ASYNC_PROFILE,
    SeedvrContractError,
    buildSeedvrRequest,
    parseSeedvrResult,
    upscaleSource,
    type SeedvrResult,
    type StoredUpscaleRequest,
    type UpscaleMediaRef,
} from '../../infra/profiles/seedvr-async.js';
import { readInputImage, readInputVideo } from '../../infra/asset-resolver.js';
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

const logger = new Logger({ serviceName: 'models-runtime-upscale' });

/** A self-hosted video generation the endpoint reported failed, or that broke its contract. */
export class RuntimeUpscaleFailedError extends RuntimeImageFailedError {
    constructor(message: string, statusCode = 502) {
        super(message, statusCode);
        this.name = 'RuntimeUpscaleFailedError';
    }
}

/** The request's own fault: answered 422 and never retried. */
export class RuntimeUpscaleRequestError extends RuntimeImageRequestError {
    constructor(message: string) {
        super(message);
        this.name = 'RuntimeUpscaleRequestError';
    }
}

type UpscaleRequestPayload = StoredUpscaleRequest;

/** Validate the request with stand-in locations: no Deployment is chosen for a bad one. */
function checkRequest(payload: HydratedJobPayload): {
    request: UpscaleRequestPayload;
    source: UpscaleMediaRef;
} {
    const request = payload.requestPayload as unknown as UpscaleRequestPayload;
    try {
        const source = upscaleSource(request);
        buildSeedvrRequest({
            tenantId: payload.tenantId,
            jobId: payload.jobId,
            request,
            sourceUri: 's3://check/source',
            resultPrefix: 's3://check/results/',
        });
        return { request, source };
    } catch (error) {
        if (error instanceof SeedvrContractError) {
            throw new RuntimeUpscaleRequestError(error.message);
        }
        throw error;
    }
}

async function submit(
    payload: HydratedJobPayload,
    decision: RouteDecision,
    request: UpscaleRequestPayload,
    source: UpscaleMediaRef,
): Promise<ProviderInvocationHandle> {
    const target = decision.target;
    const entry = endpointFromTarget(target);
    const read =
        request.task === 'video-upscale'
            ? readInputVideo
            : (...args: Parameters<typeof readInputImage>) => runtimeImageDeps().readImage(...args);
    const sourceUri = entry.gateway
        ? await transferSource(payload, decision, source, 'source', read)
        : await stageSource(payload, entry, source, 'source', read);
    const submission = await submitAsyncRequest({
        target,
        jobId: payload.jobId,
        logFields: { profile: SEEDVR_ASYNC_PROFILE, task: request.task },
        body: (resultPrefix) =>
            buildSeedvrRequest({
                tenantId: payload.tenantId,
                jobId: payload.jobId,
                request,
                sourceUri,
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
    request: UpscaleRequestPayload,
    source: UpscaleMediaRef,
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
                submit: (decision) => submit(payload, decision, request, source),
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
            new RuntimeUpscaleFailedError(
                `Upscaling failed on '${label()}': ${first!.reason}`,
            ),
        timeout: () =>
            new RuntimeUpscaleFailedError(
                `Upscaling did not complete within ${AUDIO_MAX_POLL_ATTEMPTS} polls on '${label()}'.`,
            ),
    };
}

async function readResult(
    resultUri: string,
    entry: SageMakerEndpointEntry,
    jobId: string,
): Promise<SeedvrResult> {
    const expected = `${resultPrefixFor(entry, jobId)}result.json`;
    if (resultUri !== expected) {
        // The acknowledgement is model output; only the job's own result is read.
        throw new RuntimeUpscaleFailedError(`the endpoint acknowledged ${resultUri}, not ${expected}`);
    }
    const loc = parseS3Uri(expected);
    const raw = await readObject(loc.bucket, loc.key, 1024 * 1024, entry);
    try {
        return parseSeedvrResult(
            JSON.parse(raw.toString('utf-8')),
            resultPrefixFor(entry, jobId),
        );
    } catch (error) {
        throw new RuntimeUpscaleFailedError(
            `result.json broke the ${SEEDVR_ASYNC_PROFILE} contract: ${
                error instanceof Error ? error.message : String(error)
            }`,
        );
    }
}

export interface RuntimeUpscaleGenerated {
    /** Set when a pool of instance types served the job: the type to price at. */
    pricedInstance?: PricedInstance;
    result: Record<string, unknown>;
    mediaOutputs: Record<string, unknown>[];
    usage: { outputs: number; videoSeconds?: number; images?: number; computeSeconds?: number };
}

async function storeOutput(
    payload: HydratedJobPayload,
    request: UpscaleRequestPayload,
    result: SeedvrResult,
    pinned: Pinned,
    handle: ProviderInvocationHandle,
): Promise<RuntimeUpscaleGenerated> {
    const deps = runtimeImageDeps();
    const serving = await resolveServingInstance(pinned.entry, result.hardware);
    const { output } = result;
    if (result.task !== request.task) {
        throw new RuntimeUpscaleFailedError(
            `the endpoint answered a ${result.task} for a ${request.task} job`,
        );
    }
    const bytes =
        pinned.entry.gateway && output.sizeBytes > GATEWAY_FETCH_MAX_BYTES
            ? await readCopiedHome(payload, pinned, output.bucket, output.key, MAX_UPSCALE_OUTPUT_BYTES)
            : await readObject(output.bucket, output.key, MAX_UPSCALE_OUTPUT_BYTES, pinned.entry);
    const digest = createHash('sha256').update(bytes).digest('hex');
    if (digest !== output.sha256 || bytes.length !== output.sizeBytes) {
        throw new RuntimeUpscaleFailedError(`${output.uri} does not match its recorded SHA-256 and size`);
    }
    const video = result.task === 'video-upscale';
    const stored = await deps.store(
        payload.tenantId,
        payload.jobId,
        video ? 'upscaled-0.mp4' : 'upscaled-0.png',
        bytes,
        output.contentType,
        {
            ...(payload.callerContext?.sessionId
                ? { sessionId: payload.callerContext.sessionId }
                : {}),
            ...(payload.callerContext?.turnId ? { turnId: payload.callerContext.turnId } : {}),
        },
    );
    if (!stored) {
        throw new RuntimeUpscaleFailedError(
            `The upscaled ${video ? 'video' : 'image'} could not be stored for job ${payload.jobId}: no output bucket configured`,
        );
    }
    const mediaOutputs = [
        {
            index: 0,
            s3Bucket: stored.bucket,
            s3Key: stored.key,
            s3Uri: `s3://${stored.bucket}/${stored.key}`,
            contentType: output.contentType,
            width: output.width,
            height: output.height,
            ...(video
                ? {
                      frames: output.frames,
                      fps: output.fps,
                      durationSeconds: output.durationSeconds,
                      hasAudio: output.hasAudio,
                  }
                : {}),
            sizeBytes: bytes.length,
            sha256: output.sha256,
        },
    ];
    return {
        ...(serving.priced ? { pricedInstance: serving.priced } : {}),
        result: {
            task: result.task,
            model: result.model,
            family: result.family,
            input: result.input,
            output: { width: output.width, height: output.height, frames: output.frames },
            resolution: result.resolution,
            seed: result.seed,
            colorFix: result.colorFix,
            batches: result.batches,
            provenance: result.provenance,
            provider: {
                profile: SEEDVR_ASYNC_PROFILE,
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
            ...(video ? { videoSeconds: output.durationSeconds } : { images: 1 }),
            ...(result.computeSeconds !== undefined ? { computeSeconds: result.computeSeconds } : {}),
        },
    };
}

export type RuntimeUpscaleStep =
    | {
          outcome: 'pending';
          providerInvocations: ProviderInvocationHandle[];
          requeueDelaySeconds: number;
      }
    | {
          outcome: 'done';
          generated: RuntimeUpscaleGenerated;
          providerInvocations: ProviderInvocationHandle[];
      };

/** One pickup of an `internal` upscale job. */
export async function processRuntimeUpscaleStep(
    payload: HydratedJobPayload,
    step: TaskStepContext,
): Promise<RuntimeUpscaleStep> {
    const { request, source } = checkRequest(payload);
    const pinned: { current?: Pinned } = {};
    const outcome = await runProviderTask(task(payload, request, source, pinned), payload, step);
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
    const generated = await storeOutput(payload, request, result, current, handle);
    logger.info('Runtime upscale completed', {
        jobId: payload.jobId,
        endpointName: current.entry.endpointName,
        task: result.task,
        frames: result.output.frames,
    });
    return {
        outcome: 'done',
        generated,
        providerInvocations: [{ ...handle, status: 'Completed' }],
    };
}
