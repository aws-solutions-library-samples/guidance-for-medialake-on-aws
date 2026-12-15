/**
 * Tests for the `internal-sagemaker` transport (audio-intelligence).
 *
 * Four things here carry the design.
 *
 * **The endpoint never comes from the request — nor from the environment.** It is read
 * from the target descriptor of the Deployment the job is pinned to,
 * here the one the real `sagemaker-async` driver built in the Python-generated fixture.
 * Every way that descriptor can fail to drive this transport is a WIRING fault naming the
 * Deployment and the field. `SAGEMAKER_ENDPOINT_MAP` is not read at all.
 *
 * **Unavailable is classified at the call.** An endpoint SageMaker says does not exist or
 * is not InService is `MODEL_UNAVAILABLE`, refused before acceptance; a timeout after the
 * request was sent is `ambiguous` and is never rerouted.
 *
 * **Failure is checked before success.** Both S3 objects can exist, and reading the
 * output while a failure was recorded would report a broken run as a good one.
 *
 * **A missing output means "still running", not "broken".** A 404 on the poll is the
 * normal state of a job that has not finished; treating it as an error would fail
 * every long separation on its first poll.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { mockClient } from 'aws-sdk-client-mock';
import { S3Client, PutObjectCommand, GetObjectCommand } from '@aws-sdk/client-s3';
import {
    SageMakerRuntimeClient,
    InvokeEndpointAsyncCommand,
} from '@aws-sdk/client-sagemaker-runtime';
import {
    ASYNC_IO_SUFFIXES,
    SageMakerInvocationError,
    SageMakerNotConfiguredError,
    SageMakerRequestError,
    endpointFromTarget,
    invokeAcceptanceOf,
    parseS3Uri,
    pollAsyncInference,
    failureLocationFor,
    sagemakerAcceptanceOf,
    submitAsyncInference,
} from '../../infra/drivers/sagemaker-async.js';
import { ModelUnavailableError } from '../../domain/model-unavailable.js';
import { toErrorOutcome } from '../../application/error-outcome.js';
import type { TargetDescriptor } from '../../infra/runtime-descriptors.js';
import { fixtureView } from './runtime-fixture.js';

const s3Mock = mockClient(S3Client);
const sagemakerMock = mockClient(SageMakerRuntimeClient);

/** The MOSS home Deployment's target descriptor, as the Python driver stored it. */
function target(patch: Partial<TargetDescriptor> = {}): TargetDescriptor {
    return { ...fixtureView().deployments[0]!.targetDescriptor!, ...patch };
}

const TARGET = target();
const BUCKET = 'ml-dev-pipeline-data';
const ROOT = 'audio-models/moss-transcribe-diarize-0-9b';
const ENTRY = {
    endpointName: TARGET.endpointName!,
    inputPrefix: `s3://${BUCKET}/${ROOT}/async-input/`,
    outputPrefix: `s3://${BUCKET}/${ROOT}/async-output/`,
    failurePrefix: `s3://${BUCKET}/${ROOT}/async-failure/`,
};

function notFound(name = 'NoSuchKey'): Error {
    const error = new Error(name);
    error.name = name;
    return error;
}

function sdkError(name: string, message: string, status?: number): Error {
    return Object.assign(new Error(message), {
        name,
        ...(status ? { $metadata: { httpStatusCode: status } } : {}),
    });
}

function bodyOf(text: string) {
    return { transformToString: async () => text };
}

beforeEach(() => {
    s3Mock.reset();
    sagemakerMock.reset();
});

afterEach(() => {
    vi.restoreAllMocks();
});

describe('endpointFromTarget', () => {
    it('resolves the endpoint, the three I/O URIs, the timeout and billing from the descriptor', () => {
        expect(endpointFromTarget(TARGET)).toEqual({
            deploymentId: TARGET.deploymentId,
            endpointName: ENTRY.endpointName,
            mode: 'async',
            inputPrefix: ENTRY.inputPrefix,
            outputPrefix: ENTRY.outputPrefix,
            failurePrefix: ENTRY.failurePrefix,
            invocationTimeoutSeconds: 3600,
            billing: {
                basis: 'instance_hour',
                instanceType: 'ml.g5.xlarge',
                instanceTypes: 'ml.g5.xlarge,ml.g6.xlarge',
                instancePoolFacts:
                    '{"ml.g5.xlarge":{"gpuCount":1,"vramBytes":24000000000,"hostMemoryBytes":0},"ml.g6.xlarge":{"gpuCount":1,"vramBytes":24000000000,"hostMemoryBytes":0}}',
                region: 'eu-west-1',
                accountId: '123456789012',
            },
        });
    });

    it('does not read SAGEMAKER_ENDPOINT_MAP at all', () => {
        process.env.SAGEMAKER_ENDPOINT_MAP = JSON.stringify({ b: 'other', e: {} });
        try {
            expect(endpointFromTarget(TARGET).inputPrefix).toBe(ENTRY.inputPrefix);
        } finally {
            delete process.env.SAGEMAKER_ENDPOINT_MAP;
        }
    });

    it('refuses a descriptor from another driver as a wiring fault', () => {
        expect(() => endpointFromTarget(target({ driverId: 'lambda-container' }))).toThrow(
            SageMakerNotConfiguredError,
        );
    });

    it('refuses a sync-mode Deployment on the async path', () => {
        expect(() => endpointFromTarget(target({ mode: 'sync' }))).toThrow(/'sync' mode/);
    });

    it('refuses a descriptor with no endpoint name', () => {
        expect(() => endpointFromTarget(target({ endpointName: null }))).toThrow(/endpointName/);
    });

    it('refuses a descriptor with no I/O block rather than inventing one', () => {
        expect(() => endpointFromTarget(target({ io: null }))).toThrow(/io block/);
        expect(() =>
            endpointFromTarget(target({ io: { ...TARGET.io!, failurePrefix: '' } })),
        ).toThrow(/io block/);
    });

    it('refuses an out-of-range invocationTimeoutSeconds as a wiring fault', () => {
        expect(() => endpointFromTarget(target({ invocationTimeoutSeconds: 4000 }))).toThrow(
            /invocationTimeoutSeconds/,
        );
        expect(() => endpointFromTarget(target({ invocationTimeoutSeconds: 1.5 }))).toThrow(
            SageMakerNotConfiguredError,
        );
    });

    it('names the Deployment in every wiring fault', () => {
        expect(() => endpointFromTarget(target({ endpointName: null }))).toThrow(TARGET.deploymentId);
    });

    it('pins the suffixes the sagemaker-async driver writes', () => {
        expect(ASYNC_IO_SUFFIXES).toEqual({
            inputPrefix: 'async-input',
            outputPrefix: 'async-output',
            failurePrefix: 'async-failure',
        });
        expect(TARGET.io!.inputPrefix.endsWith(`/${ASYNC_IO_SUFFIXES.inputPrefix}`)).toBe(true);
        expect(TARGET.io!.outputPrefix.endsWith(`/${ASYNC_IO_SUFFIXES.outputPrefix}`)).toBe(true);
        expect(TARGET.io!.failurePrefix.endsWith(`/${ASYNC_IO_SUFFIXES.failurePrefix}`)).toBe(true);
    });
});

describe('parseS3Uri', () => {
    it('splits bucket and key', () => {
        expect(parseS3Uri('s3://b/some/key.json')).toEqual({ bucket: 'b', key: 'some/key.json' });
    });

    it('refuses a non-s3 URI', () => {
        expect(() => parseS3Uri('https://example.com/x')).toThrow(SageMakerRequestError);
    });
});

describe('submitAsyncInference', () => {
    beforeEach(() => {
        s3Mock.on(PutObjectCommand).resolves({});
        sagemakerMock.on(InvokeEndpointAsyncCommand).resolves({});
    });

    async function submit(overrides: Record<string, unknown> = {}) {
        return submitAsyncInference({
            target: TARGET,
            tenantId: 't-1',
            jobId: 'job-1',
            input: { audioUri: `s3://${BUCKET}/executions/t-1/normalized.wav` },
            ...overrides,
        });
    }

    it('stages the contract request under the descriptor\'s input prefix', async () => {
        const submission = await submit();
        const put = s3Mock.commandCalls(PutObjectCommand)[0]!.args[0].input;
        expect(put.Bucket).toBe(BUCKET);
        expect(put.Key).toBe(`${ROOT}/async-input/${submission.inferenceId}.json`);
        const staged = JSON.parse(put.Body as string);
        expect(staged.schema).toBe('audio.model-request.v1');
        expect(staged.tenantId).toBe('t-1');
        expect(staged.jobId).toBe('job-1');
        expect(staged.output.resultPrefix).toContain('results/job-1/');
    });

    it('passes region hints through — the cost control for long-form content', async () => {
        await submit({
            input: {
                audioUri: 's3://b/k.wav',
                regions: [{ startMs: 331000, endMs: 545000 }],
            },
        });
        const staged = JSON.parse(
            s3Mock.commandCalls(PutObjectCommand)[0]!.args[0].input.Body as string,
        );
        expect(staged.input.regions).toEqual([{ startMs: 331000, endMs: 545000 }]);
    });

    it('starts the async inference against the descriptor\'s endpoint with the staged input', async () => {
        const submission = await submit();
        const call = sagemakerMock.commandCalls(InvokeEndpointAsyncCommand)[0]!.args[0].input;
        expect(call.EndpointName).toBe(ENTRY.endpointName);
        expect(call.InferenceId).toBe(submission.inferenceId);
        expect(call.InputLocation).toBe(
            `s3://${BUCKET}/${ROOT}/async-input/${submission.inferenceId}.json`,
        );
    });

    it('passes the Deployment\'s InvocationTimeoutSeconds (MOSS: 3600)', async () => {
        await submit();
        const call = sagemakerMock.commandCalls(InvokeEndpointAsyncCommand)[0]!.args[0].input;
        expect(call.InvocationTimeoutSeconds).toBe(3600);
    });

    it('passes a different Deployment timeout through unchanged', async () => {
        await submit({ target: target({ invocationTimeoutSeconds: 900 }) });
        const call = sagemakerMock.commandCalls(InvokeEndpointAsyncCommand)[0]!.args[0].input;
        expect(call.InvocationTimeoutSeconds).toBe(900);
    });

    it('uses the locations SageMaker ASSIGNED, not ones derived from the inference id', async () => {
        // SageMaker does not name the response object after the InferenceId the caller
        // supplies. A request staged as `async-input/dda89597-….json` with
        // `InferenceId: dda89597-…` had its response written to
        // `async-output/93c9c009-….out`. Deriving the path polls a key that never
        // appears — and because a missing key is the legitimate "still running"
        // answer, the job does not fail on it: it polls to the deadline while the
        // endpoint has already succeeded.
        sagemakerMock.on(InvokeEndpointAsyncCommand).resolves({
            OutputLocation: `${ENTRY.outputPrefix}93c9c009-assigned-by-sagemaker.out`,
            FailureLocation: `${ENTRY.failurePrefix}93c9c009-assigned-by-sagemaker.out`,
        });

        const submission = await submit();

        expect(submission.outputLocation).toBe(
            `${ENTRY.outputPrefix}93c9c009-assigned-by-sagemaker.out`,
        );
        expect(submission.failureLocation).toBe(
            `${ENTRY.failurePrefix}93c9c009-assigned-by-sagemaker.out`,
        );
        expect(submission.outputLocation).not.toContain(submission.inferenceId);
    });

    it('falls back to the derived location when the response omits one', async () => {
        // Defensive only: the API documents both fields. Keeping the fallback means a
        // missing field degrades to the old behaviour rather than to `undefined`,
        // which would poll the string "undefined" as a key.
        sagemakerMock.on(InvokeEndpointAsyncCommand).resolves({});
        const submission = await submit();
        expect(submission.outputLocation).toBe(
            `${ENTRY.outputPrefix}${submission.inferenceId}.out`,
        );
        expect(submission.failureLocation).toBe(
            `${ENTRY.failurePrefix}${submission.inferenceId}-error.out`,
        );
    });

    it('keeps the container result prefix distinct from the response object', async () => {
        const submission = await submit();
        // A stem manifest must not have to fit the endpoint's single response path.
        expect(submission.resultPrefix).toBe(`${ENTRY.outputPrefix}results/job-1/`);
    });

    it('refuses a sync-mode Deployment on the async path before staging anything', async () => {
        await expect(submit({ target: target({ mode: 'sync' }) })).rejects.toThrow(
            SageMakerNotConfiguredError,
        );
        expect(s3Mock.commandCalls(PutObjectCommand)).toHaveLength(0);
    });
});

describe('submitAsyncInference — unavailable and the acceptance boundary', () => {
    beforeEach(() => {
        s3Mock.on(PutObjectCommand).resolves({});
    });

    const submit = () =>
        submitAsyncInference({
            target: TARGET,
            tenantId: 't-1',
            jobId: 'job-1',
            input: { audioUri: 's3://b/a.wav' },
        });

    it.each([
        ['ValidationException', `Could not find endpoint "${'x'}".`, 'endpoint_not_found'],
        ['ValidationException', 'Endpoint ml-dev-model-x of account 123456789012 not found.', 'endpoint_not_found'],
        ['ResourceNotFound', 'Endpoint not found', 'endpoint_not_found'],
        ['ValidationException', 'Endpoint ml-dev-model-x is not in service.', 'is not in service'],
        ['ValidationException', 'The endpoint is in Updating status and cannot be invoked.', 'Updating'],
    ])('%s "%s" is MODEL_UNAVAILABLE (%s), refused before acceptance', async (name, message, blocking) => {
        sagemakerMock.on(InvokeEndpointAsyncCommand).rejects(sdkError(name, message, 400));
        const error = await submit().catch((e: unknown) => e);
        expect(error).toBeInstanceOf(ModelUnavailableError);
        const unavailable = error as ModelUnavailableError;
        expect(unavailable.details).toMatchObject({
            deploymentId: TARGET.deploymentId,
            locationId: 'home',
            blockingStatus: blocking,
        });
        expect(unavailable.message).toContain(ENTRY.endpointName);
        expect(sagemakerAcceptanceOf(error)).toBe('not_accepted');
        expect(toErrorOutcome(error)).toMatchObject({ code: 'MODEL_UNAVAILABLE', retryable: true });
    });

    it('any other ValidationException is not "unavailable" (the request was refused)', async () => {
        sagemakerMock
            .on(InvokeEndpointAsyncCommand)
            .rejects(sdkError('ValidationException', 'InvocationTimeoutSeconds must be <= 3600', 400));
        const error = await submit().catch((e: unknown) => e);
        expect(error).toBeInstanceOf(SageMakerInvocationError);
        expect(sagemakerAcceptanceOf(error)).toBe('not_accepted');
    });

    it('a throttle is not_accepted and stays recognisable as a throttle after wrapping', async () => {
        sagemakerMock
            .on(InvokeEndpointAsyncCommand)
            .rejects(sdkError('ThrottlingException', 'Rate exceeded', 400));
        const error = (await submit().catch((e: unknown) => e)) as SageMakerInvocationError;
        expect(error.throttled).toBe(true);
        expect(error.acceptance).toBe('not_accepted');
    });

    it('a timeout after the request was sent is ambiguous — never rerouted', async () => {
        sagemakerMock.on(InvokeEndpointAsyncCommand).rejects(sdkError('TimeoutError', 'socket timed out'));
        const error = await submit().catch((e: unknown) => e);
        expect(sagemakerAcceptanceOf(error)).toBe('ambiguous');
    });

    it('a 5xx is ambiguous (the endpoint may have taken it)', async () => {
        sagemakerMock
            .on(InvokeEndpointAsyncCommand)
            .rejects(sdkError('InternalFailure', 'internal', 500));
        expect(sagemakerAcceptanceOf(await submit().catch((e: unknown) => e))).toBe('ambiguous');
    });

    it('a failed staging write is not_accepted: nothing reached the endpoint', async () => {
        s3Mock.on(PutObjectCommand).rejects(sdkError('AccessDenied', 'denied', 403));
        const error = (await submit().catch((e: unknown) => e)) as SageMakerInvocationError;
        expect(error.acceptance).toBe('not_accepted');
        expect(sagemakerMock.commandCalls(InvokeEndpointAsyncCommand)).toHaveLength(0);
    });

    it('classifies raw SDK errors by name, not message text alone', () => {
        expect(invokeAcceptanceOf(Object.assign(new Error('x'), { code: 'ECONNREFUSED' }))).toBe('not_accepted');
        expect(invokeAcceptanceOf(Object.assign(new Error('x'), { code: 'ECONNRESET' }))).toBe('ambiguous');
        expect(invokeAcceptanceOf(new Error('unknown'))).toBe('ambiguous');
        expect(sagemakerAcceptanceOf(new SageMakerRequestError('bad'))).toBe('not_accepted');
        expect(sagemakerAcceptanceOf(new Error('anything else'))).toBe('ambiguous');
    });
});

describe('pollAsyncInference', () => {
    const submission = {
        outputLocation: `${ENTRY.outputPrefix}inf-1.out`,
        failureLocation: `${ENTRY.failurePrefix}inf-1.out`,
        resultPrefix: `${ENTRY.outputPrefix}results/job-1/`,
    };

    it('reports pending while neither object exists', async () => {
        s3Mock.on(GetObjectCommand).rejects(notFound());
        await expect(pollAsyncInference(submission)).resolves.toEqual({ status: 'pending' });
    });

    it('treats a 404 status the same as NoSuchKey', async () => {
        const error = new Error('nope') as Error & {
            $metadata?: { httpStatusCode?: number };
        };
        error.$metadata = { httpStatusCode: 404 };
        s3Mock.on(GetObjectCommand).rejects(error);
        await expect(pollAsyncInference(submission)).resolves.toEqual({ status: 'pending' });
    });

    it('checks the failure location FIRST', async () => {
        // Both objects present: a recorded failure must win, or a broken run is
        // reported as a good one.
        s3Mock
            .on(GetObjectCommand, { Key: `${ROOT}/async-failure/inf-1.out` })
            .resolves({ Body: bodyOf('CUDA out of memory') as never })
            .on(GetObjectCommand, { Key: `${ROOT}/async-output/inf-1.out` })
            .resolves({ Body: bodyOf('{"status":"SUCCEEDED"}') as never });
        const result = await pollAsyncInference(submission);
        expect(result).toEqual({ status: 'failed', reason: 'CUDA out of memory' });
    });

    it('returns the acknowledged result URI on success', async () => {
        s3Mock
            .on(GetObjectCommand, { Key: `${ROOT}/async-failure/inf-1.out` })
            .rejects(notFound())
            .on(GetObjectCommand, { Key: `${ROOT}/async-output/inf-1.out` })
            .resolves({
                Body: bodyOf(
                    JSON.stringify({
                        status: 'SUCCEEDED',
                        resultUri: `s3://${BUCKET}/x/result.json`,
                        summary: { regionsProcessed: 3 },
                    }),
                ) as never,
            });
        await expect(pollAsyncInference(submission)).resolves.toEqual({
            status: 'succeeded',
            resultUri: `s3://${BUCKET}/x/result.json`,
            summary: { regionsProcessed: 3 },
        });
    });

    it('falls back to the contract result path when the ack omits it', async () => {
        s3Mock
            .on(GetObjectCommand, { Key: `${ROOT}/async-failure/inf-1.out` })
            .rejects(notFound())
            .on(GetObjectCommand, { Key: `${ROOT}/async-output/inf-1.out` })
            .resolves({ Body: bodyOf('not json at all') as never });
        const result = await pollAsyncInference(submission);
        expect(result).toEqual({
            status: 'succeeded',
            resultUri: `${submission.resultPrefix}result.json`,
            summary: undefined,
        });
    });

    it('reports a model-declared FAILED acknowledgement as a failure', async () => {
        s3Mock
            .on(GetObjectCommand, { Key: `${ROOT}/async-failure/inf-1.out` })
            .rejects(notFound())
            .on(GetObjectCommand, { Key: `${ROOT}/async-output/inf-1.out` })
            .resolves({
                Body: bodyOf(
                    JSON.stringify({ status: 'FAILED', error: 'unsupported sample rate' }),
                ) as never,
            });
        await expect(pollAsyncInference(submission)).resolves.toEqual({
            status: 'failed',
            reason: 'unsupported sample rate',
        });
    });

    it('fails a job with the container message from the <id>-error.out object SageMaker writes', async () => {
        const failure = failureLocationFor(ENTRY.failurePrefix, `${ENTRY.outputPrefix}inf-1.out`);
        expect(failure).toBe(`${ENTRY.failurePrefix}inf-1-error.out`);
        s3Mock
            .on(GetObjectCommand)
            .rejects(notFound())
            .on(GetObjectCommand, { Key: `${ROOT}/async-failure/inf-1-error.out` })
            .resolves({
                Body: bodyOf(
                    JSON.stringify({ error: "name 'ftfy' is not defined", code: 'GENERATION_FAILED' }),
                ) as never,
            });
        await expect(
            pollAsyncInference({ ...submission, failureLocation: failure }),
        ).resolves.toEqual({
            status: 'failed',
            reason: "GENERATION_FAILED: name 'ftfy' is not defined",
        });
    });
});
