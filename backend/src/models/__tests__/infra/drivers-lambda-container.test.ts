/**
 * Tests for the `lambda-container` invocation adapter.
 *
 * The function is picked only by the Deployment's target descriptor, and only its `live`
 * alias: a descriptor of another driver, an unqualified ARN or another alias is a wiring
 * fault, never a call.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { mockClient } from 'aws-sdk-client-mock';
import { LambdaClient, InvokeCommand, type InvokeCommandOutput } from '@aws-sdk/client-lambda';
import {
    functionFromTarget,
    invokeLambdaContainer,
    LambdaContainerNotConfiguredError,
} from '../../infra/drivers/lambda-container.js';
import {
    InternalLambdaInvocationError,
    InternalLambdaRequestError,
    InternalLambdaTimeoutError,
} from '../../infra/internal-lambda.js';
import { ModelUnavailableError } from '../../domain/model-unavailable.js';
import type { TargetDescriptor } from '../../infra/runtime-descriptors.js';

const lambdaMock = mockClient(LambdaClient);
const ALIAS_ARN =
    'arn:aws:lambda:eu-west-1:123456789012:function:ml-dev-model-whisper-small-onnx-0123456789:live';

function target(overrides: Partial<TargetDescriptor> = {}): TargetDescriptor {
    return {
        deploymentId: '01JDEPLOYMENT',
        locationId: 'home',
        driverId: 'lambda-container',
        driverVersion: '1.0.0',
        profile: 'package',
        version: '1.0.0',
        mode: 'sync',
        imageKey: 'lambda-runtime-v1#arm64',
        endpointName: null,
        functionAliasArn: ALIAS_ARN,
        gateway: null,
        io: null,
        invocationTimeoutSeconds: 900,
        billing: { basis: 'invocation_duration', memoryMb: '4096', architecture: 'arm64' },
        ...overrides,
    };
}

// The SDK types `Payload` as a byte array with stream helpers; the code under test only
// reads the bytes, so a plain encoded array is enough.
type LambdaPayload = NonNullable<InvokeCommandOutput['Payload']>;

function encode(payload: unknown): LambdaPayload {
    return new TextEncoder().encode(JSON.stringify(payload)) as LambdaPayload;
}

beforeEach(() => lambdaMock.reset());

describe('functionFromTarget', () => {
    it('resolves the live alias, timeout and billing', () => {
        expect(functionFromTarget(target())).toEqual({
            deploymentId: '01JDEPLOYMENT',
            functionAliasArn: ALIAS_ARN,
            mode: 'sync',
            invocationTimeoutSeconds: 900,
            billing: { basis: 'invocation_duration', memoryMb: '4096', architecture: 'arm64' },
        });
    });

    it.each([
        ['another driver', { driverId: 'sagemaker-async' }],
        ['async mode', { mode: 'async' as const }],
        ['no alias ARN', { functionAliasArn: null }],
        ['an unqualified function ARN', { functionAliasArn: ALIAS_ARN.replace(/:live$/, '') }],
        ['another alias', { functionAliasArn: ALIAS_ARN.replace(/:live$/, ':canary') }],
        ['a timeout over 900 s', { invocationTimeoutSeconds: 901 }],
        ['a fractional timeout', { invocationTimeoutSeconds: 1.5 }],
    ])('refuses %s', (_label, overrides) => {
        expect(() => functionFromTarget(target(overrides))).toThrow(LambdaContainerNotConfiguredError);
    });
});

describe('invokeLambdaContainer', () => {
    it('invokes exactly the descriptor alias and returns the payload with billed seconds', async () => {
        const report = Buffer.from(
            'REPORT RequestId: x Duration: 1500.00 ms Billed Duration: 1600 ms Memory Size: 4096 MB\n',
        ).toString('base64');
        lambdaMock.on(InvokeCommand).resolves({ Payload: encode({ ok: true }), LogResult: report });

        const out = await invokeLambdaContainer(target(), 'whisper-small-onnx', { a: 1 });

        expect(out).toEqual({ payload: { ok: true }, billedSeconds: 1.6, memoryMb: 4096 });
        const call = lambdaMock.commandCalls(InvokeCommand)[0]!.args[0].input;
        expect(call.FunctionName).toBe(ALIAS_ARN);
        expect(call.InvocationType).toBe('RequestResponse');
    });

    it('never calls Lambda for a descriptor it cannot drive', async () => {
        await expect(
            invokeLambdaContainer(target({ driverId: 'sagemaker-async' }), 'm', {}),
        ).rejects.toThrow(LambdaContainerNotConfiguredError);
        expect(lambdaMock.commandCalls(InvokeCommand)).toHaveLength(0);
    });

    it('maps a caller-fixable function error to a request error', async () => {
        lambdaMock.on(InvokeCommand).resolves({
            FunctionError: 'Unhandled',
            Payload: encode({ errorType: 'InferenceRequestError', errorMessage: 'bad input' }),
        });
        await expect(invokeLambdaContainer(target(), 'm', {})).rejects.toThrow(
            InternalLambdaRequestError,
        );
    });

    it('maps a missing function or alias to MODEL_UNAVAILABLE', async () => {
        const missing = Object.assign(new Error('Function not found'), {
            name: 'ResourceNotFoundException',
        });
        lambdaMock.on(InvokeCommand).rejects(missing);
        await expect(invokeLambdaContainer(target(), 'm', {})).rejects.toThrow(ModelUnavailableError);
    });

    // Failure injection: what each way a Lambda runtime model fails reaches the
    // caller as.
    it('maps a concurrency throttle to a retryable MODEL_UNAVAILABLE that names it', async () => {
        const throttled = Object.assign(new Error('Rate Exceeded.'), {
            name: 'TooManyRequestsException',
        });
        lambdaMock.on(InvokeCommand).rejects(throttled);
        const error = await invokeLambdaContainer(target(), 'm', {}).catch((e: unknown) => e);
        expect(error).toBeInstanceOf(ModelUnavailableError);
        expect((error as ModelUnavailableError).retryable).toBe(true);
        expect((error as ModelUnavailableError).details.blockingStatus).toBe('concurrency_throttled');
    });

    it('maps a function that exceeds its timeout to MODEL_TIMEOUT', async () => {
        lambdaMock.on(InvokeCommand).resolves({
            FunctionError: 'Unhandled',
            Payload: encode({ errorType: 'Sandbox.Timedout', errorMessage: 'Task timed out after 900.00 seconds' }),
        });
        // Lambda reports its own timeout on a 200, as Sandbox.Timedout.
        await expect(invokeLambdaContainer(target(), 'm', {})).rejects.toThrow(
            InternalLambdaTimeoutError,
        );
        lambdaMock.reset();
        lambdaMock.on(InvokeCommand).rejects(new Error('Task timed out after 900.00 seconds'));
        await expect(invokeLambdaContainer(target(), 'm', {})).rejects.toThrow(
            InternalLambdaTimeoutError,
        );
    });

    it('maps a handler crash to an invocation failure, not a result', async () => {
        lambdaMock.on(InvokeCommand).resolves({
            FunctionError: 'Unhandled',
            Payload: encode({ errorType: 'Runtime.ExitError', errorMessage: 'signal: killed' }),
        });
        await expect(invokeLambdaContainer(target(), 'm', {})).rejects.toThrow(
            InternalLambdaInvocationError,
        );
    });
});
