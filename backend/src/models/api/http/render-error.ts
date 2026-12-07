/**
 * Uniform error rendering for every route.
 *
 * Before this, each route repeated the same `if (error instanceof …)` chain, and
 * they had drifted: some classified an error one way, some another, and several
 * routes classified nothing at all so a domain error surfaced as an unhandled
 * rejection and API Gateway answered a bare 502 with no error code. Wrapping
 * dispatch means a route only has to THROW, and the answer is the same wherever
 * it was thrown from — including from the shared application layer, which is now
 * reached by both HTTP and SQS.
 *
 * Routes may still catch an error themselves when they have something extra to
 * do with it (mark a job failed, fall back to another data source). This is the
 * floor, not a ceiling.
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { errorResponse } from '@medialake/utilities';
import type { APIGatewayProxyResult } from 'aws-lambda';
import { toErrorOutcome } from '../../application/error-outcome.js';

const logger = new Logger({ serviceName: 'models-api' });

/**
 * Render a RECOGNISED error, or return null when the mapper does not know it.
 *
 * The null case exists so a route can re-throw what it does not understand. That
 * matters: flattening an unexpected failure into a tidy response is how a real
 * outage stops paging anyone. A route translates the failures it has an opinion
 * about and lets everything else travel up to the dispatch-level net, which logs
 * it as unhandled.
 */
export function renderKnownError(error: unknown): APIGatewayProxyResult | null {
    const outcome = toErrorOutcome(error);
    if (!outcome.recognised) return null;

    return errorResponse(
        outcome.httpStatus,
        outcome.code,
        outcome.message,
        undefined,
        outcome.details as never,
    );
}

/**
 * Render a thrown value as an API response.
 *
 * An unrecognised error answers a FIXED message: the underlying text may name
 * internal hosts, table names or provider payloads, and none of that belongs in
 * a client response. It is logged instead, where it is useful.
 */
export function renderError(
    error: unknown,
    context: { method: string; path: string },
): APIGatewayProxyResult {
    const known = renderKnownError(error);
    if (known) return known;

    logger.error('Unhandled route error', {
        ...context,
        error: error instanceof Error ? error.message : String(error),
        stack: error instanceof Error ? error.stack : undefined,
    });
    return errorResponse(500, 'INTERNAL_ERROR', 'Internal server error');
}
