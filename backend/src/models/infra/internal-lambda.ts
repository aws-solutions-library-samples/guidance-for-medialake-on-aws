/**
 * `internal-lambda` transport — invoke an in-account inference Lambda directly.
 *
 * The ONNX inference function takes an S3 frame list
 * and returns image vectors over a typed JSON contract. There is no
 * chat-completions shape to wrap it in, which is why it is a transport rather than
 * a provider: `internal` already means "an OpenAI-compatible HTTP endpoint"
 * (`createOpenAI({baseURL})`), and registering an image model there would have
 * produced a catalog row with no execution path.
 *
 * Why direct invocation rather than a function URL or API Gateway in front:
 * both would add an HTTP hop, a second auth scheme and a second timeout to a call
 * that never leaves the account. `lambda:InvokeFunction` on one ARN is a narrower
 * grant than an endpoint reachable by anything holding a URL.
 *
 * The function is the `live` alias of the model's routed `lambda-container` Deployment,
 * read from the runtime table ({@link resolveFunctionArn}), never from the request. A
 * caller-supplied ARN would make this an arbitrary-Lambda-invocation primitive with the
 * Models Service's own role.
 */

import { LambdaClient, InvokeCommand } from '@aws-sdk/client-lambda';
import { SingleHomeRouteChooser } from '../application/route-chooser.js';
import {
    functionFromTarget,
    LambdaContainerNotConfiguredError,
} from './drivers/lambda-container.js';
import { runtimeDescriptors, type RuntimeDescriptorClient } from './runtime-descriptors.js';
import { ModelUnavailableError } from '../domain/model-unavailable.js';
import { Logger } from '@aws-lambda-powertools/logger';

const logger = new Logger({ serviceName: 'models-internal-lambda' });

/**
 * The Lambda client, built lazily and DISCARDABLE — see {@link discardClient}.
 *
 * It is not a module-scope constant any more, and that is a bug fix rather than a
 * refactor. AWS SDK v3 signs with `Date.now() + config.systemClockOffset` and, when a
 * response looks clock-skewed, writes a corrected offset back onto the client's own
 * config. A module-scope singleton therefore carries that correction for the whole
 * life of the warm container, so ONE bad correction poisons every later invocation.
 *
 * Measured on a deployment's `<prefix>-<env>-models-async-job-worker`: 99 failures across 11 days, 32
 * distinct containers, signatures 301-412 s (median 361 s) AHEAD of the service clock
 * against a 300 s tolerance — while the worker's own log line for the same request
 * carried the correct time, which is what proves the wall clock was never the problem.
 * Four different inference functions were hit, so it presented as an unrelated fault
 * at whichever pipeline stage happened to dispatch: 70 on whisper, 8 on the aligner,
 * 3 on segmentation, 2 on the embedder.
 *
 * `systemClockOffset: 0` is stated explicitly even though it is the default, because
 * the value is the thing that goes wrong and a reader needs to see it named.
 */
let lambda: LambdaClient | undefined;

function client(): LambdaClient {
    lambda ??= new LambdaClient({ systemClockOffset: 0 });
    return lambda;
}

/**
 * Throw the client away so the next call builds one with a clean clock offset.
 *
 * The offset cannot be reset in place — it is SDK-internal config the middleware
 * mutates — so replacing the client is the supported way to get rid of it. The cost is
 * one connection pool, rebuilt on the next invoke.
 */
function discardClient(): void {
    lambda = undefined;
}

/**
 * A signing-time rejection, i.e. the request never reached the function.
 *
 * All four spellings are here because they are the same fault from different services
 * and different SDK versions, and only the first has actually been observed in this
 * account.
 */
const CLOCK_SKEW_MESSAGE = /Signature not yet current|Signature expired|RequestTimeTooSkewed|ClockSkew/i;


/**
 * The transport key of a resolved model: `{providerId}/{providerModelId}`.
 *
 * Built from the resolved model's PROVIDER fields, never from
 * `resolvedModel.modelId` — `resolveModelReference` sets `modelId` to the
 * **alias id** for an alias reference and to `{providerId}/{providerModelId}`
 * for a direct one, so a lookup keyed by `modelId` works for direct references
 * and fails every alias-routed call with `INTERNAL_LAMBDA_NOT_CONFIGURED`
 * (audio-intelligence puts every internal model behind an
 * alias, which is what made the latent mismatch load-bearing). The provider
 * pair is identical for both reference forms because the alias route's target
 * IS a provider-model pointer.
 *
 * The provider model id after the `/` is what the runtime table is keyed by.
 */
export function transportKey(providerId: string, providerModelId: string): string {
    return `${providerId}/${providerModelId}`;
}

/** Raised when the transport is referenced but not wired. */
export class InternalLambdaNotConfiguredError extends Error {
    readonly code = 'INTERNAL_LAMBDA_NOT_CONFIGURED';
    constructor(message: string) {
        super(message);
        this.name = 'InternalLambdaNotConfiguredError';
    }
}

/** Raised when the inference function reports a caller-fixable problem. */
export class InternalLambdaRequestError extends Error {
    readonly code = 'INTERNAL_LAMBDA_REQUEST';
    constructor(message: string) {
        super(message);
        this.name = 'InternalLambdaRequestError';
    }
}

/** Raised when the inference function fails for a reason the caller cannot fix. */
export class InternalLambdaInvocationError extends Error {
    readonly code = 'INTERNAL_LAMBDA_FAILED';
    constructor(message: string) {
        super(message);
        this.name = 'InternalLambdaInvocationError';
    }
}

/** Raised when the function did not answer inside its timeout. */
export class InternalLambdaTimeoutError extends Error {
    readonly code = 'MODEL_TIMEOUT';
    constructor(modelId: string) {
        super(
            `Inference for '${modelId}' did not complete within the function timeout. ` +
                'Retry with fewer items per call.',
        );
        this.name = 'InternalLambdaTimeoutError';
    }
}

/** The typed request the ONNX inference function accepts. */
export interface InternalEmbedRequest {
    /** S3 references to the frames, in the caller's order. */
    references: string[];
    /** Preprocessing geometry. `letterbox` is the calibrated one. */
    geometry: string;
    /** The artifact version the caller expects, echoed back for verification. */
    modelVersion?: string;
}

/** The typed response it returns. */
/**
 * The `decide` function's event — see `extensions/images/decider-inference/1.0.0/src/handler.py`.
 * `allowedPrefixes` is the tenant boundary: the function refuses any image reference
 * outside them before touching S3, so the route's check and the function's agree.
 */
export interface InternalDecideRequest {
    state?: unknown;
    images?: string[];
    questions: Record<string, unknown>;
    tenantId: string;
    allowedPrefixes: string[];
    modelVersion?: string;
}

export interface InternalDecideAnswer {
    type: 'noul' | 'choice' | 'score';
    probabilities: Record<string, number>;
    confidence: number;
    choice?: string;
    score?: number;
    legend?: Record<string, string>;
    noul?: number;
}

export interface InternalDecideResponse {
    modelId: string;
    modelVersion: string;
    runtime: { decider: string; revision: string; onnxruntime: string };
    answers: Record<string, InternalDecideAnswer>;
    usage: { prefixTokens: number; questionTokens: number; images: number; imageTokens: number };
    latencyMs: number;
    stageMs: Record<string, number>;
}

export interface InternalEmbedResponse {
    modelId: string;
    dim: number;
    count: number;
    embeddings: number[][];
    /** Item ids whose frame decoded to a uniform black image. */
    blackFrames?: string[];
    modelVersion?: string;
}

const chooser = new SingleHomeRouteChooser();

/**
 * The `live` alias ARN of the Deployment a call for `key` routes to.
 *
 * The function comes from the runtime table, never from the request: the installation
 * behind the provider model id, the Deployment the route chooser picks, and that
 * Deployment's `lambda-container` target descriptor. A model that is not installed, or
 * has no ready Deployment, is {@link ModelUnavailableError} naming why; a descriptor this
 * transport cannot drive (another driver) is {@link InternalLambdaNotConfiguredError}.
 */
export async function resolveFunctionArn(
    key: string,
    client: RuntimeDescriptorClient | null = runtimeDescriptors(),
): Promise<string> {
    const providerModelId = key.includes('/') ? key.slice(key.indexOf('/') + 1) : key;
    if (!client) {
        throw new InternalLambdaNotConfiguredError(
            'The runtime table is not wired (MODELS_RUNTIME_TABLE_NAME is unset), so the ' +
                `internal-lambda transport cannot resolve a function for '${providerModelId}'.`,
        );
    }
    const view = await client.byProviderModelId(providerModelId);
    if (!view) {
        throw new ModelUnavailableError(`Model '${providerModelId}' is not installed`, {
            providerModelId,
            blockingStatus: 'not_installed',
        });
    }
    const decision = chooser.choose({ view, idempotencyKey: key, attempt: 0 });
    try {
        return functionFromTarget(decision.target).functionAliasArn;
    } catch (error) {
        if (error instanceof LambdaContainerNotConfiguredError) {
            throw new InternalLambdaNotConfiguredError(error.message);
        }
        throw error;
    }
}

/**
 * Invoke the inference function and return its typed response.
 *
 * `RequestResponse` (synchronous) invocation, because the caller is waiting on an
 * inline embed. An `Event` invocation would return immediately with nothing to
 * return to the caller.
 *
 * A function-level error arrives as a 200 with `FunctionError` set — the SDK does
 * not throw for it. Unhandled, that reads as a successful invocation with a
 * nonsense payload, so it is checked explicitly and split by the error type the
 * handler raised: `InferenceRequestError` is the caller's to fix and must not be
 * retried, everything else is not.
 */
export async function invokeInternalEmbed(
    modelId: string,
    request: InternalEmbedRequest,
): Promise<InternalEmbedResponse> {
    const parsed = await invokeInternalFunction(modelId, request);
    return assertEmbedResponse(modelId, parsed, request.references.length);
}

/**
 * Invoke an internal inference function and return its parsed JSON payload.
 *
 * The transport-level half of {@link invokeInternalEmbed}, extracted so a second
 * capability does not have to reimplement the four error paths that took a while to
 * get right: the timeout classification, the `FunctionError`-on-a-200 split, the
 * caller-fixable-versus-not distinction, and the non-JSON guard. A second copy of
 * those would drift, and the ways it would drift are all invisible — an unclassified
 * timeout reads as a 502, and an unchecked `FunctionError` reads as a successful
 * invocation returning nonsense.
 *
 * Returns `unknown` ON PURPOSE. Each capability's response contract is its own to
 * assert (see {@link assertEmbedResponse}), and a generic function that pretended to
 * know the shape would push that assertion somewhere it can be skipped.
 */
export async function invokeInternalFunction(modelId: string, request: unknown): Promise<unknown> {
    return (await invokeInternalFunctionMeasured(modelId, request)).payload;
}

/** An internal model's response plus what Lambda billed for producing it. */
export interface MeasuredInvocation {
    payload: unknown;
    /**
     * Billed duration in SECONDS, read from the invocation's own `REPORT` line, or
     * undefined when Lambda did not return one. Absent is not zero: the caller prices
     * an unmeasured invocation as unknown rather than free.
     */
    billedSeconds?: number;
    /** The function's configured memory, from the same `REPORT` line. */
    memoryMb?: number;
}

/**
 * `Billed Duration` and `Memory Size` from a Lambda `REPORT` log line.
 *
 * `LogType: 'Tail'` returns the last 4 KB of the invocation's log, base64-encoded, and
 * Lambda writes the `REPORT` line last, so it is always inside that window. This is
 * the billed quantity itself rather than a wall-clock estimate around the call, which
 * would add network and queueing time Lambda does not charge for.
 */
export function parseBilledReport(logResultBase64: string | undefined): {
    billedSeconds?: number;
    memoryMb?: number;
} {
    if (!logResultBase64) return {};
    const tail = Buffer.from(logResultBase64, 'base64').toString('utf8');
    const reports = tail.split('\n').filter((line) => line.startsWith('REPORT '));
    const report = reports[reports.length - 1];
    if (!report) return {};
    const billed = /Billed Duration:\s*(\d+(?:\.\d+)?)\s*ms/.exec(report);
    const memory = /Memory Size:\s*(\d+)\s*MB/.exec(report);
    return {
        ...(billed ? { billedSeconds: Number(billed[1]) / 1000 } : {}),
        ...(memory ? { memoryMb: Number(memory[1]) } : {}),
    };
}

/** {@link invokeInternalFunction}, also returning the billed duration for pricing. */
export async function invokeInternalFunctionMeasured(
    modelId: string,
    request: unknown,
    options: { abortSignal?: AbortSignal } = {},
): Promise<MeasuredInvocation> {
    return invokeFunctionArnMeasured(await resolveFunctionArn(modelId), modelId, request, options);
}

/**
 * Invoke one function ARN (or alias ARN) synchronously, with every error path above.
 *
 * `modelId` only labels messages and errors. The ARN must come from trusted wiring: the
 * SSM/env map above, or a runtime target descriptor (`drivers/lambda-container.ts`).
 */
export async function invokeFunctionArnMeasured(
    functionArn: string,
    modelId: string,
    request: unknown,
    options: { abortSignal?: AbortSignal } = {},
): Promise<MeasuredInvocation> {
    const payload = Buffer.from(JSON.stringify(request));

    let response;
    // One retry, and ONLY for a signing-time rejection. Safe to repeat because such a
    // request is refused at the auth layer before the function runs, so there is no
    // partial work to duplicate — which is not true of a timeout, and is why this does
    // not retry those. The fresh client is the actual remedy: the first attempt failed
    // because the previous one taught this client a wrong clock offset.
    for (let attempt = 0; ; attempt += 1) {
        try {
            response = await client().send(
                new InvokeCommand({
                    FunctionName: functionArn,
                    InvocationType: 'RequestResponse',
                    // The REPORT line carries the billed duration this call is priced on.
                    LogType: 'Tail',
                    Payload: payload,
                }),
                options.abortSignal ? { abortSignal: options.abortSignal } : undefined,
            );
            break;
        } catch (error) {
            const message = error instanceof Error ? error.message : String(error);

            // The caller's budget ran out while the function was still working. A
            // timeout like any other: retrying the same request cannot be faster.
            if (options.abortSignal?.aborted) {
                throw new InternalLambdaTimeoutError(modelId);
            }

            if (CLOCK_SKEW_MESSAGE.test(message) && attempt === 0) {
                logger.warn('Invocation refused on a skewed signature; retrying on a fresh client', {
                    modelId,
                    detail: message,
                });
                discardClient();
                continue;
            }

            // A Lambda that exceeds its own timeout surfaces here as a task-timed-out
            // style error. Reported as MODEL_TIMEOUT so the route can answer with
            // something actionable instead of an opaque 502.
            if (/timed?\s*out/i.test(message)) {
                throw new InternalLambdaTimeoutError(modelId);
            }
            // The function (or its `live` alias) does not exist: the model has no
            // deployed target, which is MODEL_UNAVAILABLE, not a provider fault.
            if ((error as { name?: string }).name === 'ResourceNotFoundException') {
                throw new ModelUnavailableError(
                    `The inference function for '${modelId}' does not exist: ${message}`,
                    { providerModelId: modelId, blockingStatus: 'function_not_found' },
                );
            }
            // The function is at its reserved concurrency (or the account's): Lambda
            // refused the call before running it, so nothing was done and a later
            // submission can succeed. A retryable 503 that names the cause, not an
            // opaque invocation failure. The SDK already retried it a few times.
            if (
                (error as { name?: string }).name === 'TooManyRequestsException' ||
                (error as { name?: string }).name === 'EC2ThrottledException'
            ) {
                throw new ModelUnavailableError(
                    `The inference function for '${modelId}' is at its concurrency limit: ${message}`,
                    { providerModelId: modelId, blockingStatus: 'concurrency_throttled' },
                );
            }
            throw new InternalLambdaInvocationError(
                `Invoking the inference function for '${modelId}' failed: ${message}`,
            );
        }
    }

    const rawPayload = response.Payload ? Buffer.from(response.Payload).toString('utf8') : '';

    if (response.FunctionError) {
        const detail = parseFunctionError(rawPayload);
        logger.error('Inference function returned an error', {
            modelId,
            functionError: response.FunctionError,
            errorType: detail.errorType,
        });
        // A synchronous call that outlives the function's timeout comes back as a 200 with
        // `Sandbox.Timedout` ("Task timed out after N seconds"), not as a thrown error.
        if (detail.errorType === 'Sandbox.Timedout' || /^Task timed out\b/.test(detail.errorMessage)) {
            throw new InternalLambdaTimeoutError(modelId);
        }
        if (
            detail.errorType === 'InferenceRequestError' ||
            detail.errorType === 'TranscriptionRequestError'
        ) {
            throw new InternalLambdaRequestError(detail.errorMessage);
        }
        throw new InternalLambdaInvocationError(
            `Inference failed for '${modelId}': ${detail.errorType}: ${detail.errorMessage}`,
        );
    }

    let parsed: unknown;
    try {
        parsed = JSON.parse(rawPayload);
    } catch {
        throw new InternalLambdaInvocationError(
            `Inference function for '${modelId}' returned a non-JSON payload.`,
        );
    }
    return { payload: parsed, ...parseBilledReport(response.LogResult) };
}

/** Pull the error type and message out of Lambda's error payload. */
function parseFunctionError(rawPayload: string): { errorType: string; errorMessage: string } {
    try {
        const parsed = JSON.parse(rawPayload) as Record<string, unknown>;
        return {
            errorType: typeof parsed.errorType === 'string' ? parsed.errorType : 'UnknownError',
            errorMessage:
                typeof parsed.errorMessage === 'string' ? parsed.errorMessage : rawPayload,
        };
    } catch {
        return { errorType: 'UnknownError', errorMessage: rawPayload };
    }
}

/**
 * Validate the response shape before any of it is trusted.
 *
 * Deliberately strict about the COUNT. A short embedding list would otherwise be
 * zipped against the request's items positionally, silently attaching every
 * embedding to the wrong frame from the gap onwards — a corruption that produces
 * a valid-looking index and is undetectable by any later read.
 */
export function assertEmbedResponse(
    modelId: string,
    payload: unknown,
    expectedCount: number,
): InternalEmbedResponse {
    if (typeof payload !== 'object' || payload === null) {
        throw new InternalLambdaInvocationError(
            `Inference function for '${modelId}' returned ${typeof payload}, expected an object.`,
        );
    }
    const record = payload as Record<string, unknown>;
    const embeddings = record.embeddings;
    if (!Array.isArray(embeddings)) {
        throw new InternalLambdaInvocationError(
            `Inference response for '${modelId}' has no 'embeddings' array.`,
        );
    }
    if (embeddings.length !== expectedCount) {
        throw new InternalLambdaInvocationError(
            `Inference response for '${modelId}' returned ${embeddings.length} embeddings for ` +
                `${expectedCount} items. Refusing to align them positionally — a short list ` +
                'would attach every later embedding to the wrong frame.',
        );
    }
    for (const [index, vector] of embeddings.entries()) {
        if (!Array.isArray(vector) || vector.some((v) => typeof v !== 'number')) {
            throw new InternalLambdaInvocationError(
                `Inference response for '${modelId}' has a non-numeric embedding at index ${index}.`,
            );
        }
    }
    const dim = typeof record.dim === 'number' ? record.dim : (embeddings[0] as number[])?.length;
    if (!dim || dim <= 0) {
        throw new InternalLambdaInvocationError(
            `Inference response for '${modelId}' declares no usable dimension.`,
        );
    }
    return {
        modelId: typeof record.modelId === 'string' ? record.modelId : modelId,
        dim,
        count: typeof record.count === 'number' ? record.count : embeddings.length,
        embeddings: embeddings as number[][],
        blackFrames: Array.isArray(record.blackFrames)
            ? record.blackFrames.filter((id): id is string => typeof id === 'string')
            : undefined,
        modelVersion: typeof record.modelVersion === 'string' ? record.modelVersion : undefined,
    };
}

