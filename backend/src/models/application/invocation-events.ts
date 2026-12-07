/**
 * Publishing the invocation failure fact.
 *
 * Deliberately NOT inside `executeInvocation`. The async job worker must pair
 * this with `ModelJobCompleted` — the control event that resumes a paused Step
 * Functions execution — and if the pipeline published `ModelInvocationFailed`
 * itself, the worker's own publish would be a duplicate. So the pipeline throws
 * and whichever transport caught it decides what to announce.
 *
 * Best-effort by design: a publish failure must never mask the original error.
 * The route still answers, and the worker has already written the job's terminal
 * state to DynamoDB, which is the durable record.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { EVENT_SOURCE, SCHEMA_VERSION } from '../domain/events.js';
import { publishEvent } from '../infra/event-publisher.js';
import type { ErrorOutcome } from './error-outcome.js';

const logger = new Logger({ serviceName: 'models-invocation-events' });

export interface PublishInvocationFailedArgs {
    tenantId: string;
    invocationId: string;
    /**
     * The model as the CALLER named it, not as resolved. A failure can happen
     * before resolution completes, at which point there is no resolved model and
     * the reference is the only identifier that exists.
     */
    logicalModelId: string;
    aliasId: string | null;
    outcome: ErrorOutcome;
}

/**
 * Publish `ModelInvocationFailed`.
 *
 * Returns a promise that never rejects, so a caller can `void` it without an
 * unhandled rejection or await it without a try/catch.
 */
export async function publishInvocationFailed(
    args: PublishInvocationFailedArgs,
): Promise<void> {
    const { outcome } = args;
    try {
        await publishEvent({
            source: EVENT_SOURCE,
            detailType: 'ModelInvocationFailed',
            schemaVersion: SCHEMA_VERSION,
            tenantId: args.tenantId,
            timestamp: new Date().toISOString(),
            invocationId: args.invocationId,
            logicalModelId: args.logicalModelId,
            error: { code: outcome.code, message: outcome.message },
            routesTried: outcome.routesTried ?? [],
            aliasId: args.aliasId,
        });
    } catch (err) {
        logger.error('Failed to publish ModelInvocationFailed event', {
            error: String(err),
        });
    }
}
