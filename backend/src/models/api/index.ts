/**
 * Models service API handler.
 *
 * Entry point for the models-api Lambda function.
 * Uses middy middleware with Powertools TypeScript for observability
 * and @medialake/utilities for request context and response formatting.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { Tracer } from '@aws-lambda-powertools/tracer';
import { Metrics } from '@aws-lambda-powertools/metrics';
import middy from '@middy/core';
import type { APIGatewayProxyEvent, APIGatewayProxyResult, Context } from 'aws-lambda';
import { apiMiddleware, getCurrentContext } from '@medialake/utilities';
import { routeRequest } from './router.js';
import { loadEndUserSalt } from '../infra/end-user-salt.js';

const logger = new Logger();
const tracer = new Tracer();
const metrics = new Metrics();

const lambdaHandler = async (
    event: APIGatewayProxyEvent,
    _context: Context,
): Promise<APIGatewayProxyResult> => {
    const ctx = getCurrentContext();
    await loadEndUserSalt();

    logger.info('Processing models API request', {
        path: event.path,
        method: event.httpMethod,
        tenantId: ctx.tenantId,
    });

    return routeRequest(event, ctx);
};

export const handler = middy(lambdaHandler).use(
    apiMiddleware({ logger, tracer, metrics }),
);
