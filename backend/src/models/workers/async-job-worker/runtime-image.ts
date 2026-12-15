/**
 * Image generation on a self-hosted (`internal`) model served by the `diffusers-async`
 * profile.
 *
 * The lifecycle is the audio SageMaker path's: route to one of the model's Deployments, pin
 * the job to it before submitting, submit, park, and poll the pinned Deployment until the
 * endpoint answers. Never another Deployment once one accepted.
 *
 * What is image-specific:
 * - the request is the profile adapter's `image.diffusers-request.v1`, validated before any
 *   Deployment is chosen;
 * - a source image is read with the worker's own access (an asset or a safe URL) and staged
 *   under the Deployment's async-input prefix, because the endpoint role reads only its own
 *   prefixes;
 * - on completion `result.json` is validated, each PNG is read from the job's own result
 *   prefix, checked against the SHA-256 the container recorded, and stored as the job's media
 *   output like any provider's.
 *
 * Generation is minutes of GPU time behind a scale-to-zero endpoint, so this never waits
 * inline: start and park.
 */

import type { RoutePolicyContext } from '../../application/route-chooser.js';
import { routeContextFor } from '../../infra/route-context.js';
import { createHash } from 'node:crypto';

import { Logger } from '@aws-lambda-powertools/logger';
import { GetObjectCommand, PutObjectCommand, S3Client } from '@aws-sdk/client-s3';

import { SingleHomeRouteChooser, type RouteChooser, type RouteDecision } from '../../application/route-chooser.js';
import {
    GATEWAY_FETCH_MAX_BYTES,
    TRANSFER_STAGING_ROOT,
    TRANSFER_TTL_TAG,
    type TransferRecord,
    type TransferRequest,
} from '../../application/transfer-broker.js';
import { InvokeCommand, LambdaClient } from '@aws-sdk/client-lambda';
import { submitPinned, type RoutePinStore } from '../../application/pinned-route.js';
import {
    AUDIO_MAX_POLL_ATTEMPTS,
    AUDIO_REQUEUE_DELAY_SECONDS,
} from '../../domain/job-deadlines.js';
import type { HandleRouting } from '../../domain/job-routing.js';
import { ModelUnavailableError } from '../../domain/model-unavailable.js';
import { readInputImage, type InputImageRef } from '../../infra/asset-resolver.js';
import { isThrottlingError } from '../../infra/aws-errors.js';
import {
    SageMakerInvocationError,
    SageMakerNotConfiguredError,
    endpointFromTarget,
    parseS3Uri,
    pollAsyncInference,
    readTargetObject,
    resultPrefixFor,
    sagemakerAcceptanceOf,
    submitAsyncRequest,
    type SageMakerEndpointEntry,
    failureLocationFor,
} from '../../infra/drivers/sagemaker-async.js';
import {
    getJobRouting,
    pinJobRoute,
    recordJobTransfer,
    recordRouteAcceptance,
    type ProviderInvocationHandle,
} from '../../infra/invocation-repository.js';
import { storeMediaArtifact } from '../../infra/job-payload-store.js';
import {
    DIFFUSERS_ASYNC_PROFILE,
    DiffusersContractError,
    MAX_GENERATED_IMAGE_BYTES,
    buildDiffusersRequest,
    parseDiffusersResult,
    type DiffusersResult,
    type StoredImageRequest,
} from '../../infra/profiles/diffusers-async.js';
import {
    RUNTIME_TABLE_ENV,
    runtimeDescriptors,
    type RuntimeDescriptorClient,
    type RuntimeModelView,
    type TargetDescriptor,
} from '../../infra/runtime-descriptors.js';
import type { HydratedJobPayload } from '../../infra/sqs-client.js';
import { resolveServingInstance, type PricedInstance } from '../../infra/serving-instance.js';
import {
    runProviderTask,
    type ProviderTaskAdapter,
    type TaskStepContext,
} from './provider-task.js';

const logger = new Logger({ serviceName: 'models-runtime-image' });

/** A self-hosted image generation the endpoint reported failed, or that broke its contract. */
export class RuntimeImageFailedError extends Error {
    readonly statusCode: number;
    constructor(message: string, statusCode = 502) {
        super(message);
        this.name = 'RuntimeImageFailedError';
        this.statusCode = statusCode;
    }
}

/** The request's own fault: answered 422 and never retried. */
export class RuntimeImageRequestError extends Error {
    readonly statusCode = 422;
    constructor(message: string) {
        super(message);
        this.name = 'RuntimeImageRequestError';
    }
}

// ─── Dependencies (test seam) ────────────────────────────────────────────

export interface RuntimeImageDeps {
    descriptors: () => RuntimeDescriptorClient | null;
    chooser: RouteChooser;
    pinStore: (payload: Pick<HydratedJobPayload, 'tenantId' | 'jobId'>) => RoutePinStore;
    /** The tenant's location policy and the locations. */
    routeContext: (payload: Pick<HydratedJobPayload, 'tenantId'>) => Promise<RoutePolicyContext | undefined>;
    s3: Pick<S3Client, 'send'>;
    readImage: typeof readInputImage;
    store: typeof storeMediaArtifact;
    /** The transfer broker's copy into a location, and the job's record of it. */
    transfer: (request: TransferRequest) => Promise<TransferRecord>;
    recordTransfer: typeof recordJobTransfer;
    /** The home bucket the broker copies from (`modelctl-transfer/<tenant>/<job>/`). */
    stagingBucket: () => string;
}

/**
 * The tenant's routing context, or none where no model catalog is wired (unit tests): the
 * policy lives in that table.
 */
function defaultRouteContext(tenantId: string): Promise<RoutePolicyContext | undefined> {
    if (!process.env.MODELS_CATALOG_TABLE_NAME) return Promise.resolve(undefined);
    return routeContextFor(tenantId, runtimeDescriptors());
}

const DEFAULT_DEPS: RuntimeImageDeps = {
    descriptors: runtimeDescriptors,
    chooser: new SingleHomeRouteChooser(),
    pinStore: (payload) => ({
        read: () => getJobRouting(payload.tenantId, payload.jobId),
        pin: (routing, expectedPrevious) =>
            pinJobRoute(payload.tenantId, payload.jobId, routing, expectedPrevious),
        recordAcceptance: (routingDecisionId, acceptance) =>
            recordRouteAcceptance(payload.tenantId, payload.jobId, routingDecisionId, acceptance),
    }),
    s3: new S3Client({}),
    routeContext: (payload) => defaultRouteContext(payload.tenantId),
    // Called through, not captured: a module mocked in a test may not define them.
    readImage: (...args) => readInputImage(...args),
    store: (...args) => storeMediaArtifact(...args),
    transfer: (request) => invokeTransferBroker(request),
    recordTransfer: (...args) => recordJobTransfer(...args),
    stagingBucket: () => process.env.PIPELINE_BUCKET ?? '',
};

const lambda = new LambdaClient({});

/** The broker answers `{ok, transfer}` or `{ok: false, code}`; a refusal fails the job. */
async function invokeTransferBroker(request: TransferRequest): Promise<TransferRecord> {
    const out = await lambda.send(
        new InvokeCommand({
            FunctionName: process.env.MODELS_TRANSFER_BROKER_FUNCTION ?? '',
            InvocationType: 'RequestResponse',
            Payload: new TextEncoder().encode(JSON.stringify(request)),
        }),
    );
    const body = JSON.parse(new TextDecoder().decode(out.Payload ?? new Uint8Array())) as
        | { ok: true; transfer: TransferRecord }
        | { ok: false; code: string; message: string }
        | { errorMessage?: string };
    if (out.FunctionError || !('ok' in body)) {
        throw new Error(`transfer broker failed: ${JSON.stringify(body).slice(0, 300)}`);
    }
    if (!body.ok) throw new RuntimeImageRequestError(`${body.code}: ${body.message}`);
    return body.transfer;
}
let deps: RuntimeImageDeps = DEFAULT_DEPS;

export function _setRuntimeImageDeps(overrides: Partial<RuntimeImageDeps>): void {
    deps = { ...DEFAULT_DEPS, ...overrides };
}

export function _resetRuntimeImageDeps(): void {
    deps = DEFAULT_DEPS;
}

/** The dependencies in force, for the sibling video path that shares this lifecycle. */
export function runtimeImageDeps(): RuntimeImageDeps {
    return deps;
}

// ─── Request ─────────────────────────────────────────────────────────────

type ImageRequestPayload = StoredImageRequest & {
    image?: InputImageRef;
    controlImage?: InputImageRef;
};

/** Validate the request with stand-in locations: no Deployment is chosen for a bad one. */
function checkRequest(payload: HydratedJobPayload): ImageRequestPayload {
    const request = payload.requestPayload as unknown as ImageRequestPayload;
    try {
        buildDiffusersRequest({
            tenantId: payload.tenantId,
            jobId: payload.jobId,
            request,
            ...(request.image ? { imageUri: 's3://check/source' } : {}),
            ...(request.controlImage ? { controlImageUri: 's3://check/control' } : {}),
            resultPrefix: 's3://check/results/',
        });
    } catch (error) {
        if (error instanceof DiffusersContractError)
            throw new RuntimeImageRequestError(error.message);
        throw error;
    }
    return request;
}

export async function modelView(payload: HydratedJobPayload): Promise<RuntimeModelView> {
    const client = deps.descriptors();
    if (!client) {
        throw new SageMakerNotConfiguredError(
            `${RUNTIME_TABLE_ENV} is unset, so the runtime image path cannot read the model's ` +
                'runtime descriptor.',
        );
    }
    const view = await client.byProviderModelId(payload.providerModelId);
    if (!view) {
        throw new ModelUnavailableError(
            `Runtime model '${payload.providerModelId}' is not installed`,
            {
                providerModelId: payload.providerModelId,
                blockingStatus: 'not_installed',
            },
        );
    }
    return view;
}

export async function pinnedTarget(
    payload: HydratedJobPayload,
    handle: ProviderInvocationHandle,
): Promise<TargetDescriptor> {
    const routing = handle.routing;
    if (!routing) {
        throw new RuntimeImageFailedError(
            `Inference '${handle.invocationArn}' carries no pinned Deployment; it cannot be resumed.`,
        );
    }
    const view = await modelView(payload);
    const target = view.deployments.find(
        (d) => d.deploymentId === routing.deploymentId,
    )?.targetDescriptor;
    if (!target) {
        throw new RuntimeImageFailedError(
            `The job is pinned to Deployment ${routing.deploymentId}, which no longer has a target ` +
                'descriptor; the accepted inference cannot be read.',
        );
    }
    return target;
}

/** Stage the source image under the Deployment's async-input prefix (its role reads only that). */
export async function stageSource(
    payload: HydratedJobPayload,
    entry: SageMakerEndpointEntry,
    image: InputImageRef,
    kind: 'source' | 'control' = 'source',
    /** Reads the media; a video source passes `readInputVideo`. */
    read: typeof readInputImage = (...args) => deps.readImage(...args),
): Promise<string> {
    let source: { bytes: Uint8Array; contentType: string };
    try {
        source = await read(image, payload.tenantId);
    } catch (error) {
        throw new RuntimeImageRequestError(error instanceof Error ? error.message : String(error));
    }
    const target = parseS3Uri(`${entry.inputPrefix.replace(/\/$/, '')}/${kind === 'control' ? 'controls' : 'sources'}/${payload.jobId}`);
    await deps.s3.send(
        new PutObjectCommand({
            Bucket: target.bucket,
            Key: target.key,
            Body: source.bytes,
            ContentType: source.contentType,
        }),
    );
    return `s3://${target.bucket}/${target.key}`;
}

/**
 * A source image for a Deployment outside home: staged under home's transfer prefix,
 * then copied into the location by the broker, which checks the job's recorded routing and
 * residency decision first. The transfer is recorded on the job.
 */
export async function transferSource(
    payload: HydratedJobPayload,
    decision: RouteDecision,
    image: InputImageRef,
    kind: 'source' | 'control' = 'source',
    /** Reads the media; a video source passes `readInputVideo`. */
    read: typeof readInputImage = (...args) => deps.readImage(...args),
): Promise<string> {
    let source: { bytes: Uint8Array; contentType: string };
    try {
        source = await read(image, payload.tenantId);
    } catch (error) {
        throw new RuntimeImageRequestError(error instanceof Error ? error.message : String(error));
    }
    const bucket = deps.stagingBucket();
    const key = `${TRANSFER_STAGING_ROOT}/${payload.tenantId}/${payload.jobId}/${kind}`;
    await deps.s3.send(
        new PutObjectCommand({
            Bucket: bucket,
            Key: key,
            Body: source.bytes,
            ContentType: source.contentType,
            ChecksumAlgorithm: 'SHA256',
            Tagging: TRANSFER_TTL_TAG,
        }),
    );
    const transfer = await deps.transfer({
        tenantId: payload.tenantId,
        jobId: payload.jobId,
        installationId: decision.installationId,
        deploymentId: decision.deployment.deploymentId,
        routingDecisionId: decision.routingDecisionId,
        sourceUri: `s3://${bucket}/${key}`,
    });
    await deps.recordTransfer(
        payload.tenantId,
        payload.jobId,
        decision.routingDecisionId,
        transfer as unknown as Record<string, unknown>,
    );
    return transfer.targetUri;
}

async function submit(
    payload: HydratedJobPayload,
    decision: RouteDecision,
    request: ImageRequestPayload,
): Promise<ProviderInvocationHandle> {
    const target = decision.target;
    const entry = endpointFromTarget(target);
    const imageUri = !request.image
        ? undefined
        : entry.gateway
          ? await transferSource(payload, decision, request.image)
          : await stageSource(payload, entry, request.image);
    const controlImageUri = !request.controlImage
        ? undefined
        : entry.gateway
          ? await transferSource(payload, decision, request.controlImage, 'control')
          : await stageSource(payload, entry, request.controlImage, 'control');
    const submission = await submitAsyncRequest({
        target,
        jobId: payload.jobId,
        logFields: {
            profile: DIFFUSERS_ASYNC_PROFILE,
            imageToImage: Boolean(imageUri),
            controlNet: Boolean(controlImageUri),
        },
        body: (resultPrefix) =>
            buildDiffusersRequest({
                tenantId: payload.tenantId,
                jobId: payload.jobId,
                request,
                ...(imageUri ? { imageUri } : {}),
                ...(controlImageUri ? { controlImageUri } : {}),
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

export function locationsFor(
    handle: ProviderInvocationHandle,
    entry: SageMakerEndpointEntry,
    jobId: string,
) {
    // SageMaker's ASSIGNED output name, carried on the handle (see audio-processor.ts).
    const assigned = handle.outputS3Uri ? handle.outputS3Uri.split('/').pop() : '';
    return {
        outputLocation:
            handle.outputS3Uri ||
            `${entry.outputPrefix.replace(/\/$/, '')}/${handle.invocationArn}.out`,
        failureLocation: failureLocationFor(entry.failurePrefix, assigned || `${handle.invocationArn}.out`),
        resultPrefix: resultPrefixFor(entry, jobId),
        ...(entry.gateway ? { gateway: entry.gateway } : {}),
    };
}

type Done = { resultUri: string };
export interface Pinned {
    entry: SageMakerEndpointEntry;
    routing: HandleRouting;
}

function task(
    payload: HydratedJobPayload,
    request: ImageRequestPayload,
    pinned: { current?: Pinned },
): ProviderTaskAdapter<Done, Done> {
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
                submit: (decision) => submit(payload, decision, request),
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
            pinned.current = {
                entry: endpointFromTarget(result.decision.target),
                routing,
            };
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
            new RuntimeImageFailedError(
                `Image generation failed on '${label()}': ${first!.reason}`,
            ),
        timeout: () =>
            new RuntimeImageFailedError(
                `Image generation did not complete within ${AUDIO_MAX_POLL_ATTEMPTS} polls on '${label()}'.`,
            ),
    };
}

// ─── Result ──────────────────────────────────────────────────────────────

export async function readObject(
    bucket: string,
    key: string,
    maxBytes: number,
    entry?: SageMakerEndpointEntry,
): Promise<Buffer> {
    if (entry?.gateway) {
        // Outside home the location's gateway reads its own bucket.
        const fetched = Buffer.from(await readTargetObject(entry, bucket, key, maxBytes));
        if (fetched.length > maxBytes) {
            throw new RuntimeImageFailedError(`s3://${bucket}/${key} exceeds ${maxBytes} bytes`);
        }
        return fetched;
    }
    const response = await deps.s3.send(new GetObjectCommand({ Bucket: bucket, Key: key }));
    const length = Number(response.ContentLength ?? 0);
    if (length > maxBytes) {
        throw new RuntimeImageFailedError(
            `s3://${bucket}/${key} is ${length} bytes (limit ${maxBytes})`,
        );
    }
    const bytes = Buffer.from((await response.Body?.transformToByteArray()) ?? new Uint8Array());
    if (bytes.length > maxBytes) {
        throw new RuntimeImageFailedError(`s3://${bucket}/${key} exceeds ${maxBytes} bytes`);
    }
    return bytes;
}

/**
 * An output too large for the location gateway's `fetch`: the transfer broker
 * copies it into home's transfer prefix, the job records the transfer, and it is read from
 * home. The caller still checks it against the recorded SHA-256 and size.
 */
export async function readCopiedHome(
    payload: HydratedJobPayload,
    pinned: Pinned,
    bucket: string,
    key: string,
    maxBytes: number = MAX_GENERATED_IMAGE_BYTES,
): Promise<Buffer> {
    const routing = await deps.pinStore(payload).read();
    if (!routing || routing.routingDecisionId !== pinned.routing.routingDecisionId) {
        throw new RuntimeImageFailedError(`job ${payload.jobId} lost its routing before its output`);
    }
    const transfer = await deps.transfer({
        tenantId: payload.tenantId,
        jobId: payload.jobId,
        installationId: routing.installationId,
        deploymentId: routing.deploymentId,
        routingDecisionId: routing.routingDecisionId,
        sourceUri: `s3://${bucket}/${key}`,
        direction: 'output',
    });
    await deps.recordTransfer(
        payload.tenantId,
        payload.jobId,
        routing.routingDecisionId,
        transfer as unknown as Record<string, unknown>,
    );
    const home = parseS3Uri(transfer.targetUri);
    return readObject(home.bucket, home.key, maxBytes);
}

async function readResult(resultUri: string, entry: SageMakerEndpointEntry, jobId: string) {
    const expected = `${resultPrefixFor(entry, jobId)}result.json`;
    if (resultUri !== expected) {
        // The acknowledgement is model output; only the job's own result is read.
        throw new RuntimeImageFailedError(
            `the endpoint acknowledged ${resultUri}, not ${expected}`,
        );
    }
    const loc = parseS3Uri(expected);
    const raw = await readObject(loc.bucket, loc.key, 1024 * 1024, entry);
    try {
        return parseDiffusersResult(
            JSON.parse(raw.toString('utf-8')),
            resultPrefixFor(entry, jobId),
        );
    } catch (error) {
        throw new RuntimeImageFailedError(
            `result.json broke the ${DIFFUSERS_ASYNC_PROFILE} contract: ${
                error instanceof Error ? error.message : String(error)
            }`,
        );
    }
}

export interface RuntimeImageGenerated {
    /** Set when a pool of instance types served the job: the type to price at. */
    pricedInstance?: PricedInstance;
    result: Record<string, unknown>;
    mediaOutputs: Record<string, unknown>[];
    usage: {
        images: number;
        megapixels: number;
        inferenceSteps: number;
        computeSeconds?: number;
    };
}

async function storeImages(
    payload: HydratedJobPayload,
    request: ImageRequestPayload,
    result: DiffusersResult,
    pinned: Pinned,
    handle: ProviderInvocationHandle,
): Promise<RuntimeImageGenerated> {
    const serving = await resolveServingInstance(pinned.entry, result.hardware);
    const mediaOutputs: Record<string, unknown>[] = [];
    let megapixels = 0;
    for (const [index, image] of result.images.entries()) {
        const bytes =
            pinned.entry.gateway && image.sizeBytes > GATEWAY_FETCH_MAX_BYTES
                ? await readCopiedHome(payload, pinned, image.bucket, image.key)
                : await readObject(image.bucket, image.key, MAX_GENERATED_IMAGE_BYTES, pinned.entry);
        const digest = createHash('sha256').update(bytes).digest('hex');
        if (digest !== image.sha256 || bytes.length !== image.sizeBytes) {
            throw new RuntimeImageFailedError(
                `${image.uri} does not match its recorded SHA-256 and size`,
            );
        }
        const stored = await deps.store(
            payload.tenantId,
            payload.jobId,
            `image-${index}.png`,
            bytes,
            'image/png',
            {
                ...(payload.callerContext?.sessionId
                    ? { sessionId: payload.callerContext.sessionId }
                    : {}),
                ...(payload.callerContext?.turnId ? { turnId: payload.callerContext.turnId } : {}),
            },
        );
        mediaOutputs.push({
            index,
            ...(stored
                ? {
                      s3Bucket: stored.bucket,
                      s3Key: stored.key,
                      s3Uri: `s3://${stored.bucket}/${stored.key}`,
                  }
                : {}),
            contentType: 'image/png',
            width: image.width,
            height: image.height,
            sizeBytes: bytes.length,
            sha256: image.sha256,
        });
        megapixels += (image.width * image.height) / 1_000_000;
    }
    return {
        ...(serving.priced ? { pricedInstance: serving.priced } : {}),
        result: {
            imageCount: mediaOutputs.length,
            prompt: request.prompt,
            task: result.task,
            pipeline: result.pipeline,
            seed: result.seed,
            steps: result.steps,
            guidanceScale: result.guidanceScale,
            ...(result.strength !== undefined ? { strength: result.strength } : {}),
            provenance: result.provenance,
            provider: {
                profile: DIFFUSERS_ASYNC_PROFILE,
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
            images: mediaOutputs.length,
            megapixels,
            inferenceSteps: result.steps * mediaOutputs.length,
            ...(result.computeSeconds !== undefined
                ? { computeSeconds: result.computeSeconds }
                : {}),
        },
    };
}

export type RuntimeImageStep =
    | {
          outcome: 'pending';
          providerInvocations: ProviderInvocationHandle[];
          requeueDelaySeconds: number;
      }
    | {
          outcome: 'done';
          generated: RuntimeImageGenerated;
          providerInvocations: ProviderInvocationHandle[];
      };

/** One pickup of an `internal` image job. */
export async function processRuntimeImageStep(
    payload: HydratedJobPayload,
    step: TaskStepContext,
): Promise<RuntimeImageStep> {
    const request = checkRequest(payload);
    const pinned: { current?: Pinned } = {};
    const outcome = await runProviderTask(task(payload, request, pinned), payload, step);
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
    const generated = await storeImages(payload, request, result, current, handle);
    logger.info('Runtime image generation completed', {
        jobId: payload.jobId,
        endpointName: current.entry.endpointName,
        images: generated.mediaOutputs.length,
        task: result.task,
    });
    return {
        outcome: 'done',
        generated,
        providerInvocations: [{ ...handle, status: 'Completed' }],
    };
}
