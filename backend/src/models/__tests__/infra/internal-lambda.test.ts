/**
 * Tests for the `internal-lambda` transport.
 *
 * Two things here are worth more than the rest.
 *
 * **The ARN never comes from the request.** If it could, this module would be an
 * arbitrary-Lambda-invocation primitive holding the Models Service's own role. The
 * tests pin that it is read from the deployment's environment and that every way of
 * failing to find one is reported as a WIRING fault, with the missing model named —
 * because the alternative is a `ResourceNotFound` that names an ARN nobody
 * configured.
 *
 * **A short embedding list is refused, not aligned.** Zipping N embeddings against
 * M > N items positionally attaches every embedding after the gap to the wrong frame.
 * That produces a valid-looking index and is undetectable by any later read, which
 * makes it strictly worse than an error.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { mockClient } from 'aws-sdk-client-mock';
import { LambdaClient, InvokeCommand, type InvokeCommandOutput } from '@aws-sdk/client-lambda';
import {
    assertEmbedResponse,
    invokeInternalEmbed,
    invokeInternalFunctionMeasured,
    resolveFunctionArn,
    transportKey,
    InternalLambdaInvocationError,
    InternalLambdaNotConfiguredError,
    InternalLambdaRequestError,
    InternalLambdaTimeoutError,
} from '../../infra/internal-lambda.js';
import { ModelUnavailableError } from '../../domain/model-unavailable.js';
import { aliasArnFor, installRuntimeModels, lambdaView } from './runtime-lambda-fixture.js';
import { fixtureView } from './runtime-fixture.js';

const lambdaMock = mockClient(LambdaClient);
const MODEL = 'dinov2-vits14-reg-cls';
const ARN = aliasArnFor(MODEL);

// The SDK types `Payload` as a byte array with stream helpers; the code under test only
// reads the bytes, so a plain encoded array is enough.
type LambdaPayload = NonNullable<InvokeCommandOutput['Payload']>;

function encodeRaw(text: string): LambdaPayload {
    return new TextEncoder().encode(text) as LambdaPayload;
}

function encode(payload: unknown): LambdaPayload {
    return encodeRaw(JSON.stringify(payload));
}

let restore: () => void = () => {};

beforeEach(() => {
    lambdaMock.reset();
    restore = installRuntimeModels([lambdaView(MODEL, { capability: 'embed' })]);
});

afterEach(() => {
    restore();
    vi.restoreAllMocks();
});

describe('transportKey', () => {
    it('is the provider pair', () => {
        expect(transportKey('internal', 'dinov2-vits14-reg-cls')).toBe(
            'internal/dinov2-vits14-reg-cls',
        );
    });

    it('resolves the provider model id after the provider', async () => {
        expect(await resolveFunctionArn(transportKey('internal', MODEL))).toBe(ARN);
    });
});

describe('resolveFunctionArn (the runtime table, never the request)', () => {
    it("resolves the routed Deployment's live alias", async () => {
        expect(await resolveFunctionArn(MODEL)).toBe(ARN);
    });

    it('reports a model that is not installed as MODEL_UNAVAILABLE', async () => {
        await expect(resolveFunctionArn('internal/not-installed')).rejects.toThrow(ModelUnavailableError);
    });

    it('reports a Deployment that is not ready as MODEL_UNAVAILABLE naming its status', async () => {
        restore();
        restore = installRuntimeModels([lambdaView(MODEL, { status: 'provisioning' })]);
        await expect(resolveFunctionArn(MODEL)).rejects.toThrow(ModelUnavailableError);
    });

    it('reports an unwired runtime table as a wiring fault', async () => {
        await expect(resolveFunctionArn(MODEL, null)).rejects.toThrow(InternalLambdaNotConfiguredError);
    });

    it('refuses a Deployment on another driver rather than invoking it', async () => {
        restore();
        restore = installRuntimeModels([fixtureView()]);
        const sagemaker = fixtureView().model.providerModelId;
        await expect(resolveFunctionArn(sagemaker)).rejects.toThrow(InternalLambdaNotConfiguredError);
    });
});

describe('invokeInternalEmbed', () => {
    const request = { references: ['s3://b/f1.jpg', 's3://b/f2.jpg'], geometry: 'letterbox' };

    it('returns the parsed response on success', async () => {
        lambdaMock.on(InvokeCommand).resolves({
            Payload: encode({ modelId: MODEL, dim: 2, count: 2, embeddings: [[1, 2], [3, 4]] }),
        });
        const result = await invokeInternalEmbed(MODEL, request);
        expect(result.embeddings).toEqual([[1, 2], [3, 4]]);
        expect(result.dim).toBe(2);
    });

    it('invokes synchronously, because the caller is waiting inline', async () => {
        lambdaMock.on(InvokeCommand).resolves({
            Payload: encode({ dim: 2, embeddings: [[1, 2], [3, 4]] }),
        });
        await invokeInternalEmbed(MODEL, request);
        const call = lambdaMock.commandCalls(InvokeCommand)[0]!;
        expect(call.args[0].input.InvocationType).toBe('RequestResponse');
        expect(call.args[0].input.FunctionName).toBe(ARN);
    });

    it('forwards the geometry to the function', async () => {
        lambdaMock.on(InvokeCommand).resolves({
            Payload: encode({ dim: 2, embeddings: [[1, 2], [3, 4]] }),
        });
        await invokeInternalEmbed(MODEL, { ...request, geometry: 'crop' });
        const sent = JSON.parse(
            Buffer.from(lambdaMock.commandCalls(InvokeCommand)[0]!.args[0].input.Payload as Uint8Array).toString(),
        );
        expect(sent.geometry).toBe('crop');
    });

    it('splits a caller-fixable function error from an infrastructure one', async () => {
        // They need opposite retry behaviour, and a transport that flattened both
        // into one error would make the difference unrecoverable.
        lambdaMock.on(InvokeCommand).resolves({
            FunctionError: 'Unhandled',
            Payload: encode({ errorType: 'InferenceRequestError', errorMessage: 'batch is empty' }),
        });
        await expect(invokeInternalEmbed(MODEL, request)).rejects.toThrow(InternalLambdaRequestError);
    });

    it('treats any other function error as an invocation failure', async () => {
        lambdaMock.on(InvokeCommand).resolves({
            FunctionError: 'Unhandled',
            Payload: encode({ errorType: 'ModelIntegrityError', errorMessage: 'digest mismatch' }),
        });
        await expect(invokeInternalEmbed(MODEL, request)).rejects.toThrow(
            InternalLambdaInvocationError,
        );
    });

    it('does not read a FunctionError payload as a success', async () => {
        // The SDK does not throw for a function-level error — it returns 200 with
        // FunctionError set. Unhandled, that reads as a successful invocation with a
        // nonsense payload.
        lambdaMock.on(InvokeCommand).resolves({
            FunctionError: 'Unhandled',
            Payload: encode({ errorType: 'RuntimeError', errorMessage: 'boom' }),
        });
        await expect(invokeInternalEmbed(MODEL, request)).rejects.toThrow(/boom/);
    });

    it('reports a missing function (ResourceNotFoundException) as MODEL_UNAVAILABLE', async () => {
        // The model has no deployed function (or `live` alias): unavailable, retryable,
        // naming the blocking status — not an opaque invocation failure.
        lambdaMock
            .on(InvokeCommand)
            .rejects(
                Object.assign(new Error(`Function not found: ${ARN}`), { name: 'ResourceNotFoundException' }),
            );
        const error = await invokeInternalEmbed(MODEL, request).catch((e: unknown) => e);
        const { ModelUnavailableError } = await import('../../domain/model-unavailable.js');
        const { toErrorOutcome } = await import('../../application/error-outcome.js');
        expect(error).toBeInstanceOf(ModelUnavailableError);
        expect(toErrorOutcome(error)).toMatchObject({
            code: 'MODEL_UNAVAILABLE',
            httpStatus: 503,
            retryable: true,
            details: { blockingStatus: 'function_not_found', providerModelId: MODEL },
        });
    });

    it('reports a timeout as MODEL_TIMEOUT with advice that works', async () => {
        lambdaMock.on(InvokeCommand).rejects(new Error('Task timed out after 900.00 seconds'));
        await expect(invokeInternalEmbed(MODEL, request)).rejects.toThrow(
            InternalLambdaTimeoutError,
        );
        await expect(invokeInternalEmbed(MODEL, request)).rejects.toThrow(/fewer items/);
    });

    it("reports the caller's aborted budget as MODEL_TIMEOUT, not an invocation failure", async () => {
        // The SDK rejects an aborted send with an AbortError whose text names nothing; the
        // async worker aborts when its own Lambda budget is nearly gone.
        lambdaMock
            .on(InvokeCommand)
            .rejects(Object.assign(new Error('Request aborted'), { name: 'AbortError' }));
        const budget = new AbortController();
        budget.abort();
        await expect(
            invokeInternalFunctionMeasured(MODEL, request, { abortSignal: budget.signal }),
        ).rejects.toThrow(InternalLambdaTimeoutError);
    });

    it('reports a non-JSON payload rather than crashing on the parse', async () => {
        lambdaMock.on(InvokeCommand).resolves({ Payload: encodeRaw('<html>502') });
        await expect(invokeInternalEmbed(MODEL, request)).rejects.toThrow(/non-JSON/);
    });

    it('refuses to invoke at all when the model is not installed', async () => {
        restore();
        restore = installRuntimeModels([]);
        await expect(invokeInternalEmbed(MODEL, request)).rejects.toThrow(ModelUnavailableError);
        expect(lambdaMock.commandCalls(InvokeCommand)).toHaveLength(0);
    });
});

describe('assertEmbedResponse', () => {
    it('accepts a well-formed response', () => {
        const result = assertEmbedResponse(MODEL, { dim: 2, embeddings: [[1, 2], [3, 4]] }, 2);
        expect(result.count).toBe(2);
    });

    it('refuses a short embedding list rather than aligning it positionally', () => {
        // The corruption this prevents produces a valid-looking index and is
        // undetectable by any later read.
        expect(() => assertEmbedResponse(MODEL, { dim: 2, embeddings: [[1, 2]] }, 2)).toThrow(
            /wrong frame/,
        );
    });

    it('refuses a longer list too', () => {
        expect(() =>
            assertEmbedResponse(MODEL, { dim: 2, embeddings: [[1, 2], [3, 4], [5, 6]] }, 2),
        ).toThrow(/returned 3 embeddings for 2 items/);
    });

    it('refuses a missing embeddings array', () => {
        expect(() => assertEmbedResponse(MODEL, { dim: 2 }, 1)).toThrow(/no 'embeddings' array/);
    });

    it('refuses a non-object payload', () => {
        expect(() => assertEmbedResponse(MODEL, 'ok', 1)).toThrow(/expected an object/);
        expect(() => assertEmbedResponse(MODEL, null, 1)).toThrow(/expected an object/);
    });

    it('refuses a non-numeric embedding, naming the index', () => {
        expect(() =>
            assertEmbedResponse(MODEL, { dim: 2, embeddings: [[1, 2], ['a', 'b']] }, 2),
        ).toThrow(/index 1/);
    });

    it('falls back to the vector length when dim is absent', () => {
        const result = assertEmbedResponse(MODEL, { embeddings: [[1, 2, 3]] }, 1);
        expect(result.dim).toBe(3);
    });

    it('refuses a response with no usable dimension', () => {
        expect(() => assertEmbedResponse(MODEL, { dim: 0, embeddings: [[]] }, 1)).toThrow(
            /no usable dimension/,
        );
    });

    it('carries blackFrames through as item ids', () => {
        // Ids, not indices — they have to survive the artifact spill, where a
        // positional index is meaningless.
        const result = assertEmbedResponse(
            MODEL,
            { dim: 2, embeddings: [[1, 2]], blackFrames: ['frame_12'] },
            1,
        );
        expect(result.blackFrames).toEqual(['frame_12']);
    });

    it('drops non-string entries from blackFrames rather than passing them on', () => {
        const result = assertEmbedResponse(
            MODEL,
            { dim: 2, embeddings: [[1, 2]], blackFrames: ['frame_1', 7] },
            1,
        );
        expect(result.blackFrames).toEqual(['frame_1']);
    });

    it('carries the model version the function reports', () => {
        const result = assertEmbedResponse(
            MODEL,
            { dim: 2, embeddings: [[1, 2]], modelVersion: '1.0.0' },
            1,
        );
        expect(result.modelVersion).toBe('1.0.0');
    });
});



describe('a signing-time rejection is retried on a fresh client', () => {
    /**
     * The fault this exists for cost six consecutive pipeline runs.
     *
     * AWS SDK v3 signs with `Date.now() + config.systemClockOffset` and writes a corrected
     * offset back onto the client when a response looks clock-skewed. The client used to be a
     * module-scope singleton, so one bad correction poisoned every later invocation for the life
     * of the warm container. Measured on a deployment's `<prefix>-<env>-models-async-job-worker`: 99 failures over
     * 11 days across 32 containers, signatures 301-412 s ahead of the service clock against its
     * 300 s tolerance — while the worker's own log line for the same request carried the correct
     * time, which is what ruled out the wall clock.
     *
     * It presented as four unrelated faults because it hits whatever is being dispatched: 70 on
     * whisper, 8 on the aligner, 3 on segmentation, 2 on the embedder. The align ones surfaced
     * only as "External job ... failed with status: failed", which is why they were mis-attributed
     * for several runs.
     */
    const request = { references: ['s3://b/k'], geometry: 'letterbox' };
    const SKEW =
        'Signature not yet current: 20260913T165933Z is still later than ' +
        '20260913T165830Z (20260913T165330Z + 5 min.)';

    beforeEach(() => {
        lambdaMock.reset();
    });

    it('succeeds when the second attempt does', async () => {
        lambdaMock
            .on(InvokeCommand)
            .rejectsOnce(new Error(SKEW))
            .resolves({ Payload: encode({ dim: 2, embeddings: [[1, 2]] }) });

        const result = await invokeInternalEmbed(MODEL, request);

        expect(result.embeddings).toEqual([[1, 2]]);
        expect(lambdaMock.commandCalls(InvokeCommand)).toHaveLength(2);
    });

    it('retries ONCE and then reports the reason', async () => {
        // Not retried forever: if the clock really is wrong, a loop would turn one bad job
        // into an unbounded one, and the reason has to reach the caller either way.
        lambdaMock.on(InvokeCommand).rejects(new Error(SKEW));

        await expect(invokeInternalEmbed(MODEL, request)).rejects.toThrow(/Signature not yet current/);
        expect(lambdaMock.commandCalls(InvokeCommand)).toHaveLength(2);
    });

    it('does NOT retry a timeout', async () => {
        // A timeout means the function may already be running, so a repeat would duplicate
        // real work. A refused signature never reached it, which is what makes only that safe.
        lambdaMock.on(InvokeCommand).rejects(new Error('Task timed out after 900.00 seconds'));

        await expect(invokeInternalEmbed(MODEL, request)).rejects.toThrow(InternalLambdaTimeoutError);
        expect(lambdaMock.commandCalls(InvokeCommand)).toHaveLength(1);
    });

    it('does NOT retry an ordinary invocation failure', async () => {
        lambdaMock.on(InvokeCommand).rejects(new Error('AccessDeniedException'));

        await expect(invokeInternalEmbed(MODEL, request)).rejects.toThrow(
            InternalLambdaInvocationError,
        );
        expect(lambdaMock.commandCalls(InvokeCommand)).toHaveLength(1);
    });
});
