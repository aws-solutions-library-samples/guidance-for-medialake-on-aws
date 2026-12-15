/**
 * `internal-sagemaker` transport — invoke an in-account SageMaker endpoint.
 *
 * Audio-intelligence A5. Modeled
 * directly on `internal-lambda.ts`, for the same reason that one exists: the audio
 * models take an S3 URI plus region hints over a typed JSON contract and write
 * their results to S3. There is no chat-completions shape to wrap them in, so they
 * are a TRANSPORT rather than a provider — `internal` already means "in-account,
 * invoked with the service's own role, no credential".
 *
 * Why async invocation rather than a synchronous endpoint: source separation on a
 * full-length asset is minutes of GPU wall clock, which no synchronous entry point
 * survives (API Gateway terminates at 29 s and even the worker's 15-minute Lambda
 * ceiling is the wrong shape for it). `InvokeEndpointAsync` hands SageMaker an S3
 * input location and returns immediately with an output location; the job
 * processor polls that location through the established `outcome: 'pending'` +
 * `requeueJob` re-drive, so a long model run never occupies a Lambda.
 *
 * The endpoint name is resolved from the target descriptor of the Deployment the job
 * is pinned to (`infra/runtime-descriptors.ts`) — never from the
 * request. A caller-supplied endpoint would make this an arbitrary-endpoint
 * invocation primitive holding the Models Service's own role.
 */

import {
    SageMakerRuntimeClient,
    InvokeEndpointAsyncCommand,
    type InvokeEndpointAsyncCommandOutput,
} from '@aws-sdk/client-sagemaker-runtime';
import { S3Client, PutObjectCommand, GetObjectCommand } from '@aws-sdk/client-s3';
import { LambdaClient, InvokeCommand } from '@aws-sdk/client-lambda';
import { Logger } from '@aws-lambda-powertools/logger';
import { randomUUID } from 'node:crypto';
import { ModelUnavailableError, unavailableStatusOf } from '../../domain/model-unavailable.js';
import { isThrottlingError } from '../aws-errors.js';
import type { TargetBilling, TargetDescriptor } from '../runtime-descriptors.js';

const logger = new Logger({ serviceName: 'models-internal-sagemaker' });

const sagemaker = new SageMakerRuntimeClient({});
const s3 = new S3Client({});
const lambdas = new Map<string, LambdaClient>();

/** A location gateway: invoked directly with this service's role. */
export interface LocationGateway {
    functionArn: string;
    region: string;
}

/** Raised when a location gateway refuses or fails a call. */
export class LocationGatewayError extends Error {
    readonly code: string;
    readonly acceptance: 'not_accepted' | 'ambiguous';
    constructor(code: string, message: string, acceptance?: string) {
        super(message);
        this.name = 'LocationGatewayError';
        this.code = code;
        this.acceptance = acceptance === 'not_accepted' ? 'not_accepted' : 'ambiguous';
    }
}

/** One gateway operation; its `result`, or {@link LocationGatewayError}. */
export async function callGateway(
    gateway: LocationGateway,
    op: 'submit' | 'status' | 'fetch',
    body: Record<string, unknown>,
): Promise<Record<string, unknown>> {
    let client = lambdas.get(gateway.region);
    if (!client) {
        client = new LambdaClient({ region: gateway.region, maxAttempts: 1 });
        lambdas.set(gateway.region, client);
    }
    const out = await client.send(
        new InvokeCommand({
            FunctionName: gateway.functionArn,
            InvocationType: 'RequestResponse',
            Payload: new TextEncoder().encode(JSON.stringify({ ...body, op })),
        }),
    );
    const text = new TextDecoder().decode(out.Payload ?? new Uint8Array());
    if (out.FunctionError) {
        throw new LocationGatewayError('GATEWAY_FAILED', `gateway ${op} failed: ${text.slice(0, 500)}`);
    }
    const parsed = JSON.parse(text || '{}') as {
        ok?: boolean;
        result?: Record<string, unknown>;
        error?: { code?: string; message?: string; acceptance?: string };
    };
    if (!parsed.ok) {
        const e = parsed.error ?? {};
        throw new LocationGatewayError(
            e.code ?? 'GATEWAY_REFUSED',
            `gateway ${op}: ${e.message ?? 'refused'}`,
            e.acceptance,
        );
    }
    return parsed.result ?? {};
}

/**
 * Read one object of a Deployment's async I/O: from S3 at home, through the location's
 * gateway elsewhere (home cannot read a location's bucket).
 */
export async function readTargetObject(
    entry: SageMakerEndpointEntry,
    bucket: string,
    key: string,
    maxBytes: number,
): Promise<Uint8Array> {
    if (!entry.gateway) {
        const response = await s3.send(new GetObjectCommand({ Bucket: bucket, Key: key }));
        if (Number(response.ContentLength ?? 0) > maxBytes) {
            throw new SageMakerInvocationError(`s3://${bucket}/${key} is over ${maxBytes} bytes`);
        }
        return (await response.Body?.transformToByteArray()) ?? new Uint8Array();
    }
    const got = await callGateway(entry.gateway, 'fetch', {
        uri: `s3://${bucket}/${key}`,
        maxBytes,
    });
    return Buffer.from(String(got.base64 ?? ''), 'base64');
}

/**
 * One Deployment's SageMaker wiring, resolved from its target descriptor.
 *
 * Replaces the `SAGEMAKER_ENDPOINT_MAP` entry: the endpoint name, the three async I/O
 * locations, the processing timeout and the billing facts now come from the
 * `target_descriptor` the `sagemaker-async` driver built for the Deployment the job is
 * pinned to — never from the request, and never from the deployment's environment.
 */
export interface SageMakerEndpointEntry {
    deploymentId: string;
    endpointName: string;
    mode: 'async';
    /** `s3://bucket/prefix/` staged request payloads are written under. */
    inputPrefix: string;
    /** `s3://bucket/prefix/` SageMaker writes successful outputs under. */
    outputPrefix: string;
    /** `s3://bucket/prefix/` SageMaker writes failures under. */
    failurePrefix: string;
    /**
     * Per-invocation PROCESSING timeout for `InvokeEndpointAsync`
     * (`InvocationTimeoutSeconds`), 1..3600 s. Always present: the driver writes the
     * Deployment's validated `invocation_timeout_seconds` into every descriptor
     * (MOSS: 3600 s for a 90-minute window on an A10G).
     */
    invocationTimeoutSeconds: number;
    /** The facts that pick this Deployment's rate (`instanceType`, `region`). */
    billing: TargetBilling;
    /** Outside home: the location gateway that submits and reads. */
    gateway?: LocationGateway;
}

/** Raised when a Deployment's target descriptor cannot drive this transport. */
export class SageMakerNotConfiguredError extends Error {
    readonly code = 'SAGEMAKER_NOT_CONFIGURED';
    constructor(message: string) {
        super(message);
        this.name = 'SageMakerNotConfiguredError';
    }
}

/**
 * Raised when the endpoint fails for a reason the caller cannot fix.
 *
 * `acceptance` says whether SageMaker can have taken the request: staging the
 * input or a refusal before the call is `not_accepted`; anything after the request may
 * have been sent (a timeout, a 5xx) is `ambiguous`. `throttled` keeps a rate refusal
 * recognisable after wrapping, so the provider task parks instead of failing.
 */
export class SageMakerInvocationError extends Error {
    readonly code = 'SAGEMAKER_INVOCATION_FAILED';
    readonly acceptance: 'not_accepted' | 'ambiguous';
    readonly throttled: boolean;
    constructor(
        message: string,
        opts: { acceptance?: 'not_accepted' | 'ambiguous'; throttled?: boolean } = {},
    ) {
        super(message);
        this.name = 'SageMakerInvocationError';
        this.acceptance = opts.acceptance ?? 'ambiguous';
        this.throttled = opts.throttled ?? false;
    }
}

/** Raised when the model reported a caller-fixable problem. */
export class SageMakerRequestError extends Error {
    readonly code = 'SAGEMAKER_REQUEST';
    constructor(message: string) {
        super(message);
        this.name = 'SageMakerRequestError';
    }
}

/**
 * The suffixes the `sagemaker-async` driver (`names.io_paths`) appends to a model's I/O
 * root: `audio-models/<id>/async-{input,output,failure}` for home audio Deployments, the
 * contract pipeline nodes build paths from. A contract test pins both sides.
 */
export const ASYNC_IO_SUFFIXES = {
    inputPrefix: 'async-input',
    outputPrefix: 'async-output',
    failurePrefix: 'async-failure',
} as const;

/** The driver whose descriptors this transport reads. */
export const SAGEMAKER_ASYNC_DRIVER = 'sagemaker-async';

/**
 * Resolve one Deployment's wiring from its target descriptor.
 *
 * @throws {SageMakerNotConfiguredError} when the descriptor is for another driver or
 *   mode, or lacks the endpoint, the I/O block or a valid timeout. A wiring fault between
 *   the driver and this transport, so the message names the Deployment and the field.
 */
export function endpointFromTarget(target: TargetDescriptor): SageMakerEndpointEntry {
    const at = `Deployment ${target.deploymentId}`;
    if (target.driverId !== SAGEMAKER_ASYNC_DRIVER) {
        throw new SageMakerNotConfiguredError(
            `${at} uses driver '${target.driverId}', not '${SAGEMAKER_ASYNC_DRIVER}'.`,
        );
    }
    if (target.mode !== 'async') {
        throw new SageMakerNotConfiguredError(
            `${at} is in '${target.mode}' mode, but this call path submits asynchronous inferences.`,
        );
    }
    if (!target.endpointName) {
        throw new SageMakerNotConfiguredError(`${at}'s target descriptor has no endpointName.`);
    }
    const io = target.io;
    if (!io || !io.bucket || !io.inputPrefix || !io.outputPrefix || !io.failurePrefix) {
        throw new SageMakerNotConfiguredError(
            `${at}'s target descriptor has no complete io block (bucket and three prefixes).`,
        );
    }
    const seconds = target.invocationTimeoutSeconds;
    if (!Number.isInteger(seconds) || seconds < 1 || seconds > 3600) {
        throw new SageMakerNotConfiguredError(
            `${at} has an invalid invocationTimeoutSeconds (${String(seconds)}); expected an ` +
                "integer within SageMaker's 1..3600s range.",
        );
    }
    const uri = (prefix: string) => `s3://${io.bucket}/${prefix.replace(/^\/+|\/+$/g, '')}/`;
    return {
        deploymentId: target.deploymentId,
        endpointName: target.endpointName,
        mode: 'async',
        inputPrefix: uri(io.inputPrefix),
        outputPrefix: uri(io.outputPrefix),
        failurePrefix: uri(io.failurePrefix),
        invocationTimeoutSeconds: seconds,
        billing: target.billing,
        ...(target.gateway?.functionArn && target.gateway.region
            ? {
                  gateway: {
                      functionArn: target.gateway.functionArn,
                      region: target.gateway.region,
                  },
              }
            : {}),
    };
}

/**
 * Whether SageMaker can have accepted a request whose call failed with `error`.
 *
 * `not_accepted` only when the failure provably came before acceptance: a throttle, a
 * refusal of the target (not found / not InService), a connection that never opened, or
 * any other 4xx answer. Everything else — a timeout, a reset, a 5xx — is `ambiguous`.
 */
export function invokeAcceptanceOf(error: unknown): 'not_accepted' | 'ambiguous' {
    if (isThrottlingError(error) || unavailableStatusOf(error) !== null) return 'not_accepted';
    const fields = (error ?? {}) as { code?: unknown; name?: unknown; $metadata?: { httpStatusCode?: number } };
    const code = typeof fields.code === 'string' ? fields.code : '';
    if (['ECONNREFUSED', 'ENOTFOUND', 'EAI_AGAIN'].includes(code)) return 'not_accepted';
    if (fields.name === 'CredentialsProviderError') return 'not_accepted';
    const status = fields.$metadata?.httpStatusCode;
    if (typeof status === 'number' && status >= 400 && status < 500) return 'not_accepted';
    return 'ambiguous';
}

/** The acceptance a transport error carries (see {@link SageMakerInvocationError}). */
export function sagemakerAcceptanceOf(error: unknown): 'not_accepted' | 'ambiguous' {
    if (error instanceof ModelUnavailableError) return 'not_accepted';
    if (error instanceof SageMakerNotConfiguredError) return 'not_accepted';
    if (error instanceof SageMakerRequestError) return 'not_accepted';
    if (error instanceof SageMakerInvocationError) return error.acceptance;
    // An unwrapped SDK error: the same rules as at the call, ambiguous by default.
    return invokeAcceptanceOf(error);
}

/** Split `s3://bucket/key` into its parts. */
export function parseS3Uri(uri: string): { bucket: string; key: string } {
    const match = /^s3:\/\/([^/]+)\/(.+)$/.exec(uri);
    if (!match) {
        throw new SageMakerRequestError(`Not a usable s3:// URI: ${uri}`);
    }
    return { bucket: match[1]!, key: match[2]! };
}

/** The request body the audio serving containers accept (`audio.model-request.v1`). */
export interface AudioModelRequest {
    schema: 'audio.model-request.v1';
    tenantId: string;
    jobId: string;
    correlationId?: string;
    input: {
        audioUri: string;
        regions?: Array<{ startMs: number; endMs: number }>;
        stemsManifestUri?: string;
    };
    options?: Record<string, unknown>;
    output: { resultPrefix: string };
}

/** What a submission returns — everything the job record needs to resume later. */
export interface AsyncSubmission {
    /** SageMaker's own inference id, for correlating CloudWatch/SNS. */
    inferenceId: string;
    /** `s3://.../{inferenceId}.out` — where SageMaker writes the response. */
    outputLocation: string;
    /** `s3://.../{inferenceId}.out` under the failure prefix. */
    failureLocation: string;
    /** `s3://.../results/{jobId}/` — where the CONTAINER writes result.json. */
    resultPrefix: string;
    endpointName: string;
}

/**
 * Stage the request to S3 and start an asynchronous inference.
 *
 * Two S3 locations, deliberately distinct:
 *
 * - `OutputLocation` is SageMaker's, carrying whatever the container returned from
 *   `/invocations` (a small acknowledgement). Its APPEARANCE is the completion
 *   signal the processor polls for.
 * - `resultPrefix` is the contract's, where the container writes the real
 *   `result.json`. Keeping them apart means a large result never has to fit
 *   SageMaker's response path, and the completion signal stays a cheap HEAD.
 */
export async function submitAsyncInference(params: {
    target: TargetDescriptor;
    tenantId: string;
    jobId: string;
    correlationId?: string;
    input: AudioModelRequest['input'];
    options?: Record<string, unknown>;
}): Promise<AsyncSubmission> {
    return submitAsyncRequest({
        target: params.target,
        jobId: params.jobId,
        logFields: { regions: params.input.regions?.length ?? 0 },
        body: (resultPrefix): AudioModelRequest => ({
            schema: 'audio.model-request.v1',
            tenantId: params.tenantId,
            jobId: params.jobId,
            correlationId: params.correlationId,
            input: params.input,
            options: params.options,
            output: { resultPrefix },
        }),
    });
}

/** The job's result prefix on a Deployment: where its container writes `result.json`. */
export function resultPrefixFor(entry: SageMakerEndpointEntry, jobId: string): string {
    return `${entry.outputPrefix.replace(/\/$/, '')}/results/${jobId}/`;
}

/**
 * Stage a request body and start an asynchronous inference, whatever the body's contract.
 *
 * `body` receives the job's result prefix and returns the JSON the container reads; each
 * serving profile has its own (`audio.model-request.v1`, `image.diffusers-request.v1`).
 */
export async function submitAsyncRequest(params: {
    target: TargetDescriptor;
    jobId: string;
    body: (resultPrefix: string) => unknown;
    logFields?: Record<string, unknown>;
}): Promise<AsyncSubmission> {
    const entry = endpointFromTarget(params.target);

    const inferenceId = randomUUID();
    const resultPrefix = resultPrefixFor(entry, params.jobId).replace(/\/$/, '');
    const body = params.body(`${resultPrefix}/`);

    const staged = parseS3Uri(`${entry.inputPrefix.replace(/\/$/, '')}/${inferenceId}.json`);
    if (entry.gateway) {
        return submitThroughGateway(entry, params.target, staged.key, inferenceId, body, {
            resultPrefix: `${resultPrefix}/`,
            jobId: params.jobId,
            logFields: params.logFields,
        });
    }
    try {
        await s3.send(
            new PutObjectCommand({
                Bucket: staged.bucket,
                Key: staged.key,
                Body: JSON.stringify(body),
                ContentType: 'application/json',
            }),
        );
    } catch (error) {
        // Nothing reached the endpoint: refused before acceptance whatever the cause.
        throw new SageMakerInvocationError(
            `Staging the request for Deployment ${entry.deploymentId} failed: ${messageOf(error)}`,
            { acceptance: 'not_accepted', throttled: isThrottlingError(error) },
        );
    }

    let response: InvokeEndpointAsyncCommandOutput;
    try {
        response = await sagemaker.send(
            new InvokeEndpointAsyncCommand({
                EndpointName: entry.endpointName,
                ContentType: 'application/json',
                Accept: 'application/json',
                InputLocation: `s3://${staged.bucket}/${staged.key}`,
                InferenceId: inferenceId,
                InvocationTimeoutSeconds: entry.invocationTimeoutSeconds,
            }),
        );
    } catch (error) {
        // The endpoint is gone or not InService: unavailable, refused before acceptance.
        const blocking = unavailableStatusOf(error);
        if (blocking !== null) {
            throw new ModelUnavailableError(
                `Endpoint '${entry.endpointName}' of Deployment ${entry.deploymentId} cannot ` +
                    `take the call (${blocking}): ${messageOf(error)}`,
                {
                    deploymentId: entry.deploymentId,
                    locationId: params.target.locationId,
                    blockingStatus: blocking,
                },
            );
        }
        throw new SageMakerInvocationError(
            `Starting async inference on '${entry.endpointName}' failed: ${messageOf(error)}`,
            { acceptance: invokeAcceptanceOf(error), throttled: isThrottlingError(error) },
        );
    }

    // The response's locations, NOT locations derived from `inferenceId`.
    //
    // SageMaker does not name the output object after the InferenceId you pass. It
    // assigns its own id: a request staged as `.../async-input/dda89597-….json` with
    // `InferenceId: dda89597-…` had its response written to
    // `.../async-output/93c9c009-….out`. Deriving the path therefore polls a key that
    // will never exist, and because a missing key is the normal "still running"
    // answer, the job does not fail — it polls until the deadline while the endpoint
    // has already succeeded. That is exactly how this presented: the container logged
    // "Inference request succeeded" at 22:27:53 and the job was still `processing` at
    // 22:43.
    const outputLocation =
        response.OutputLocation ?? `${entry.outputPrefix.replace(/\/$/, '')}/${inferenceId}.out`;
    const failureLocation =
        response.FailureLocation ?? failureLocationFor(entry.failurePrefix, `${inferenceId}.out`);

    logger.info('Async inference submitted', {
        endpointName: entry.endpointName,
        inferenceId,
        outputLocation,
        failureLocation,
        jobId: params.jobId,
        ...params.logFields,
    });

    return {
        inferenceId,
        outputLocation,
        failureLocation,
        resultPrefix: `${resultPrefix}/`,
        endpointName: entry.endpointName,
    };
}

async function submitThroughGateway(
    entry: SageMakerEndpointEntry,
    target: TargetDescriptor,
    inputKey: string,
    inferenceId: string,
    body: unknown,
    extra: { resultPrefix: string; jobId: string; logFields?: Record<string, unknown> },
): Promise<AsyncSubmission> {
    let out: Record<string, unknown>;
    try {
        out = await callGateway(entry.gateway!, 'submit', {
            endpointName: entry.endpointName,
            inferenceId,
            inputKey,
            body,
            invocationTimeoutSeconds: entry.invocationTimeoutSeconds,
        });
    } catch (error) {
        const blocking = unavailableStatusOf(error);
        if (blocking !== null) {
            throw new ModelUnavailableError(
                `Endpoint '${entry.endpointName}' in ${target.locationId} cannot take the call ` +
                    `(${blocking}): ${messageOf(error)}`,
                {
                    deploymentId: entry.deploymentId,
                    locationId: target.locationId,
                    blockingStatus: blocking,
                },
            );
        }
        throw new SageMakerInvocationError(
            `Submitting through the ${target.locationId} gateway failed: ${messageOf(error)}`,
            {
                acceptance: error instanceof LocationGatewayError ? error.acceptance : 'ambiguous',
                throttled: isThrottlingError(error),
            },
        );
    }
    const outputLocation =
        typeof out.outputLocation === 'string'
            ? out.outputLocation
            : `${entry.outputPrefix.replace(/\/$/, '')}/${inferenceId}.out`;
    const failureLocation =
        typeof out.failureLocation === 'string'
            ? out.failureLocation
            : failureLocationFor(entry.failurePrefix, `${inferenceId}.out`);
    logger.info('Async inference submitted through a location gateway', {
        endpointName: entry.endpointName,
        locationId: target.locationId,
        inferenceId,
        outputLocation,
        jobId: extra.jobId,
        ...extra.logFields,
    });
    return {
        inferenceId,
        outputLocation,
        failureLocation,
        resultPrefix: extra.resultPrefix,
        endpointName: entry.endpointName,
    };
}

/** A poll's outcome: still running, done, or failed. */
export type AsyncPollResult =
    | { status: 'pending' }
    | { status: 'succeeded'; resultUri: string; summary?: Record<string, unknown> }
    | { status: 'failed'; reason: string };

/**
 * Poll one submission for completion.
 *
 * Checks the FAILURE location first. Both objects can exist in principle, and
 * treating a run with a recorded failure as a success because the output object
 * also landed would report a broken result as a good one.
 */
export async function pollAsyncInference(
    submission: Pick<AsyncSubmission, 'outputLocation' | 'failureLocation' | 'resultPrefix'> & {
        gateway?: LocationGateway;
    },
): Promise<AsyncPollResult> {
    let failure: string | null;
    let output: string | null;
    if (submission.gateway) {
        const st = await callGateway(submission.gateway, 'status', {
            outputLocation: submission.outputLocation,
            failureLocation: submission.failureLocation,
        });
        failure = typeof st.failure === 'string' ? st.failure : null;
        output = typeof st.output === 'string' ? st.output : null;
    } else {
        failure = await readIfPresent(submission.failureLocation);
        output = failure === null ? await readIfPresent(submission.outputLocation) : null;
    }
    if (failure !== null) {
        return { status: 'failed', reason: truncate(failureReason(failure), 2000) };
    }
    if (output === null) {
        return { status: 'pending' };
    }

    // The container's acknowledgement. It is small and typed, but it is model
    // output, so nothing beyond `status` is trusted structurally.
    let ack: Record<string, unknown> = {};
    try {
        const parsed: unknown = JSON.parse(output);
        if (typeof parsed === 'object' && parsed !== null) {
            ack = parsed as Record<string, unknown>;
        }
    } catch {
        // A non-JSON acknowledgement is not fatal: the contract's real result is
        // the S3 object, and the ack is a convenience.
        logger.warn('Async output was not JSON; falling back to the result prefix', {
            outputLocation: submission.outputLocation,
        });
    }

    if (typeof ack.status === 'string' && ack.status.toUpperCase() === 'FAILED') {
        return {
            status: 'failed',
            reason: typeof ack.error === 'string' ? ack.error : 'model reported FAILED',
        };
    }

    const resultUri =
        typeof ack.resultUri === 'string' && ack.resultUri
            ? ack.resultUri
            : `${submission.resultPrefix}result.json`;
    return {
        status: 'succeeded',
        resultUri,
        summary:
            typeof ack.summary === 'object' && ack.summary !== null
                ? (ack.summary as Record<string, unknown>)
                : undefined,
    };
}

/**
 * GET an S3 object's text, or null when it does not exist yet.
 *
 * The null case is the polling loop's "still running" answer, and it depends on a
 * permission as much as on the object: S3 answers a GET for a missing key with 403
 * AccessDenied rather than 404 NoSuchKey when the caller cannot list the bucket,
 * because confirming a key's absence is itself information it will not give away.
 * So a role with `s3:GetObject` but no `s3:ListBucket` makes this function throw on
 * every poll of a job that has simply not finished — the endpoint is healthy, the
 * wait is normal, and the job fails anyway. The grant is in
 * `ModelsService._grant_sagemaker_access`; if this starts throwing AccessDenied for
 * an object that legitimately does not exist yet, that is the thing to check.
 */
async function readIfPresent(uri: string): Promise<string | null> {
    const { bucket, key } = parseS3Uri(uri);
    try {
        const response = await s3.send(new GetObjectCommand({ Bucket: bucket, Key: key }));
        return (await response.Body?.transformToString()) ?? '';
    } catch (error) {
        const name = (error as { name?: string }).name ?? '';
        // NoSuchKey / NotFound is the normal "still running" answer, not an error.
        if (name === 'NoSuchKey' || name === 'NotFound') return null;
        const status = (error as { $metadata?: { httpStatusCode?: number } }).$metadata
            ?.httpStatusCode;
        if (status === 404) return null;
        throw new SageMakerInvocationError(`Reading ${uri} failed: ${messageOf(error)}`);
    }
}

/**
 * Where SageMaker writes a failed request's error, given the name of its output object.
 *
 * The failure object is `<id>-error.out` under the failure path, sharing SageMaker's assigned
 * id with the output object (`<id>.out`). Looking for `<id>.out` there finds nothing, which a
 * poll reads as "still running": the job stayed `processing` after the container returned 500.
 */
export function failureLocationFor(failurePrefix: string, outputName: string): string {
    const name = outputName.split('/').pop() ?? outputName;
    return `${failurePrefix.replace(/\/$/, '')}/${name.replace(/\.out$/, '')}-error.out`;
}

/** The container's own message from a failure object (`{"error": ..., "code": ...}`), else the text. */
function failureReason(text: string): string {
    try {
        const parsed: unknown = JSON.parse(text);
        if (typeof parsed === 'object' && parsed !== null) {
            const { error, code } = parsed as { error?: unknown; code?: unknown };
            if (typeof error === 'string' && error) {
                return typeof code === 'string' && code ? `${code}: ${error}` : error;
            }
        }
    } catch {
        // Not JSON (SageMaker's own failure text): the text is the reason.
    }
    return text;
}

function messageOf(error: unknown): string {
    return error instanceof Error ? error.message : String(error);
}

function truncate(text: string, max: number): string {
    return text.length > max ? `${text.slice(0, max)}…` : text;
}
