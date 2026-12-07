/**
 * `lambda-container` invocation adapter — call a runtime model's `live` alias.
 *
 * The function alias ARN comes from the target descriptor the `lambda-container` driver
 * built for the Deployment (`function_alias_arn`), never from the request: a caller-supplied
 * ARN would make this an arbitrary-Lambda invocation primitive holding the Models Service's
 * own role. The call itself is the `internal-lambda` transport's (`invokeFunctionArnMeasured`):
 * synchronous `RequestResponse`, the `FunctionError`-on-a-200 split, the timeout and
 * not-found classifications, the clock-skew retry and the billed `REPORT` duration.
 *
 * This module adds the adapter; the Lambda model consumers move onto it.
 */

import {
    invokeFunctionArnMeasured,
    type MeasuredInvocation,
} from '../internal-lambda.js';
import type { TargetBilling, TargetDescriptor } from '../runtime-descriptors.js';

/** The driver whose descriptors this adapter reads. */
export const LAMBDA_CONTAINER_DRIVER = 'lambda-container';
/** The only alias a runtime model is invoked through. */
export const LIVE_ALIAS = 'live';
/** Lambda's own ceiling, which the driver registry declares as `maxRuntimeSeconds`. */
export const MAX_TIMEOUT_SECONDS = 900;

const ALIAS_ARN = /^arn:aws[a-z-]*:lambda:[a-z0-9-]+:\d{12}:function:[A-Za-z0-9-_]{1,64}:live$/;

/** One Deployment's Lambda wiring, resolved from its target descriptor. */
export interface LambdaContainerTarget {
    deploymentId: string;
    functionAliasArn: string;
    mode: 'sync';
    invocationTimeoutSeconds: number;
    billing: TargetBilling;
}

/** Raised when a Deployment's target descriptor cannot drive this adapter. */
export class LambdaContainerNotConfiguredError extends Error {
    readonly code = 'LAMBDA_CONTAINER_NOT_CONFIGURED';
    constructor(message: string) {
        super(message);
        this.name = 'LambdaContainerNotConfiguredError';
    }
}

/**
 * Resolve one Deployment's wiring from its target descriptor.
 *
 * @throws {LambdaContainerNotConfiguredError} when the descriptor is for another driver or
 *   mode, names no `:live` alias ARN, or has a timeout outside Lambda's 1..900 s.
 */
export function functionFromTarget(target: TargetDescriptor): LambdaContainerTarget {
    const at = `Deployment ${target.deploymentId}`;
    if (target.driverId !== LAMBDA_CONTAINER_DRIVER) {
        throw new LambdaContainerNotConfiguredError(
            `${at} uses driver '${target.driverId}', not '${LAMBDA_CONTAINER_DRIVER}'.`,
        );
    }
    if (target.mode !== 'sync') {
        throw new LambdaContainerNotConfiguredError(
            `${at} is in '${target.mode}' mode, but a Lambda runtime model is invoked synchronously.`,
        );
    }
    const arn = target.functionAliasArn;
    if (!arn || !ALIAS_ARN.test(arn)) {
        throw new LambdaContainerNotConfiguredError(
            `${at}'s target descriptor has no '${LIVE_ALIAS}' function alias ARN.`,
        );
    }
    const seconds = target.invocationTimeoutSeconds;
    if (!Number.isInteger(seconds) || seconds < 1 || seconds > MAX_TIMEOUT_SECONDS) {
        throw new LambdaContainerNotConfiguredError(
            `${at} has an invalid invocationTimeoutSeconds (${String(seconds)}); expected an ` +
                `integer within Lambda's 1..${MAX_TIMEOUT_SECONDS}s range.`,
        );
    }
    return {
        deploymentId: target.deploymentId,
        functionAliasArn: arn,
        mode: 'sync',
        invocationTimeoutSeconds: seconds,
        billing: target.billing,
    };
}

/**
 * Invoke the Deployment's `live` alias and return the payload and billed duration.
 *
 * `modelId` labels errors; the target is the only thing that picks the function.
 */
export async function invokeLambdaContainer(
    target: TargetDescriptor,
    modelId: string,
    request: unknown,
    options: { abortSignal?: AbortSignal } = {},
): Promise<MeasuredInvocation> {
    const fn = functionFromTarget(target);
    return invokeFunctionArnMeasured(fn.functionAliasArn, modelId, request, options);
}
