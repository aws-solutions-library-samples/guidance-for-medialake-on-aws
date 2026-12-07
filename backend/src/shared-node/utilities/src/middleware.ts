/**
 * Middy-compatible middleware for Media Lake Node.js Lambda API handlers.
 *
 * Mirrors the Python shared_utilities.middleware module — same cross-cutting
 * concerns: request context population, correlation IDs, logger enrichment.
 *
 * Usage:
 *   import middy from '@middy/core';
 *   import { apiMiddleware } from '@medialake/utilities';
 *
 *   export const handler = middy(lambdaHandler)
 *     .use(apiMiddleware({ logger, tracer, metrics }));
 */

import type { MiddlewareObj } from '@middy/core';
import type { APIGatewayProxyEvent, APIGatewayProxyResult } from 'aws-lambda';
import {
    getCurrentContext,
    setRequestContext,
    clearRequestContext,
} from './request-context.js';

/**
 * Powertools-compatible logger/tracer/metrics interfaces.
 * These match @aws-lambda-powertools/logger, tracer, metrics shapes.
 */
export interface PowertoolsLogger {
    appendKeys(keys: Record<string, unknown>): void;
    warn?(message: string, ...extra: unknown[]): void;
}

export interface PowertoolsTracer {
    putAnnotation(key: string, value: string): void;
}

export interface PowertoolsMetrics {
    addMetric(name: string, unit: string, value: number): void;
    /** Present on Powertools `Metrics`; flushes the buffer as one EMF log line. */
    publishStoredMetrics?(): void;
    /** Present on Powertools `Metrics`; lets the flush skip an empty buffer. */
    hasStoredMetrics?(): boolean;
}

/**
 * Flush buffered Powertools metrics.
 *
 * `Metrics.addMetric` only buffers; nothing reaches CloudWatch until
 * `publishStoredMetrics()` writes the EMF line. Neither middleware called it, so
 * every `addMetric` in a handler using them was silently dropped. Flushed on both
 * success and error: the error path is where the failure counters are recorded.
 *
 * Never throws. A flush fault (e.g. a dimension collision) must not replace the
 * handler's own error or turn a successful invocation into a retry.
 */
export function flushMetrics(metrics?: PowertoolsMetrics, logger?: PowertoolsLogger): void {
    if (!metrics?.publishStoredMetrics) return;
    try {
        // Skipping an empty buffer avoids Powertools' per-invocation
        // "No application metrics to publish" warning.
        if (metrics.hasStoredMetrics && !metrics.hasStoredMetrics()) return;
        metrics.publishStoredMetrics();
    } catch (error) {
        try {
            logger?.warn?.('Failed to publish stored metrics', {
                error: error instanceof Error ? error.message : String(error),
            });
        } catch {
            // Logging is best-effort here for the same reason the flush is.
        }
    }
}

export interface ApiMiddlewareOptions {
    logger?: PowertoolsLogger;
    tracer?: PowertoolsTracer;
    metrics?: PowertoolsMetrics;
}

/**
 * Middy middleware that populates RequestContext, enriches logger,
 * adds X-Ray annotations, and injects correlation headers into responses.
 *
 * Equivalent to Python's @api_middleware(logger, tracer, metrics).
 */
export function apiMiddleware(
    options?: ApiMiddlewareOptions,
): MiddlewareObj<APIGatewayProxyEvent, APIGatewayProxyResult> {
    const { logger, tracer, metrics } = options ?? {};

    return {
        before: async (request) => {
            const event = request.event as unknown as Record<string, unknown>;
            const ctx = getCurrentContext(event);
            setRequestContext(ctx);

            // Enrich logger with request context
            if (logger) {
                logger.appendKeys({
                    tenantId: ctx.tenantId,
                    userId: ctx.userId,
                    correlationId: ctx.correlationId,
                    requestId: ctx.requestId,
                });
            }

            // Add X-Ray annotations for trace filtering
            if (tracer) {
                try {
                    if (ctx.tenantId) tracer.putAnnotation('tenant_id', ctx.tenantId);
                    if (ctx.userId) tracer.putAnnotation('user_id', ctx.userId);
                } catch {
                    // X-Ray not available
                }
            }
        },

        after: async (request) => {
            const ctx = getCurrentContext();
            const response = request.response as APIGatewayProxyResult | undefined;

            // Inject correlation headers into response
            if (response?.headers) {
                response.headers['X-Correlation-Id'] = ctx.correlationId;
                response.headers['X-Request-Id'] = ctx.requestId;
            }

            flushMetrics(metrics, logger);
            clearRequestContext();
        },

        onError: async () => {
            flushMetrics(metrics, logger);
            clearRequestContext();
        },
    };
}

/**
 * Middy middleware for background Lambda handlers (SQS, S3, EventBridge).
 *
 * Equivalent to Python's @background_middleware(logger, tracer, metrics).
 */
export function backgroundMiddleware(
    options?: ApiMiddlewareOptions,
): MiddlewareObj {
    const { logger, metrics } = options ?? {};

    return {
        before: async (request) => {
            const event = request.event as Record<string, unknown>;
            const detail = (event.detail ?? {}) as Record<string, unknown>;
            const correlationId =
                (detail.correlationId as string) ?? crypto.randomUUID();

            setRequestContext({
                tenantId: '',
                userId: '',
                email: '',
                correlationId,
                requestId: crypto.randomUUID(),
                teams: [],
                permissions: [],
                isAdmin: false,
                sourceIp: '',
                userAgent: '',
                environment: process.env.ENVIRONMENT ?? 'dev',
                rawClaims: {},
            });

            if (logger) {
                const ctx = getCurrentContext();
                logger.appendKeys({
                    correlationId: ctx.correlationId,
                    requestId: ctx.requestId,
                });
            }
        },

        after: async () => {
            flushMetrics(metrics, logger);
            clearRequestContext();
        },

        onError: async () => {
            flushMetrics(metrics, logger);
            clearRequestContext();
        },
    };
}
