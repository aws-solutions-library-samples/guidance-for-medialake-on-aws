/**
 * Cost Aggregator Worker — EventBridge `ModelInvoked` consumer.
 *
 * Rolls each successful invocation into durable monthly + daily cost
 * aggregates (one item per period/model, incremented in place — never a row
 * per invocation). Idempotent: redelivered events are no-ops.
 *
 * Triggered by an EventBridge rule matching
 *   { source: 'media-lake.models', detail-type: ['ModelInvoked'] }.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { Tracer } from '@aws-lambda-powertools/tracer';
import { Metrics } from '@aws-lambda-powertools/metrics';
import { MODELS_METRICS_NAMESPACE } from '../../infra/metrics.js';
import middy from '@middy/core';
import type { EventBridgeEvent, Context } from 'aws-lambda';
import { backgroundMiddleware } from '@medialake/utilities';
import { recordCostOnce } from '../../infra/cost-repository.js';
import type { UsageQuantities } from '../../domain/models.js';

const logger = new Logger({ serviceName: 'models-cost-aggregator' });
const tracer = new Tracer({ serviceName: 'models-cost-aggregator' });
const metrics = new Metrics({
    namespace: MODELS_METRICS_NAMESPACE,
    serviceName: 'models-cost-aggregator',
});

/** Subset of the ModelInvoked event detail this worker needs. */
interface ModelInvokedDetail {
    tenantId: string;
    timestamp: string;
    invocationId: string;
    provider: string;
    providerModelId: string;
    /**
     * Measured quantities, forwarded as-is. A unit the event does not carry is left
     * ABSENT rather than defaulted here, so the repository can tell "no images"
     * from "images not measured" — defaulting at this hop would erase the
     * distinction before it reaches the aggregate.
     */
    usage?: UsageQuantities;
    cost?: { totalCost?: number | null; currency?: string };
}

const lambdaHandler = async (
    event: EventBridgeEvent<'ModelInvoked', ModelInvokedDetail>,
    _context: Context,
): Promise<void> => {
    const detail = event.detail;

    if (!detail?.tenantId || !detail?.invocationId || !detail?.providerModelId) {
        logger.warn('Skipping ModelInvoked event missing required fields', {
            hasTenant: Boolean(detail?.tenantId),
            hasInvocationId: Boolean(detail?.invocationId),
            hasModel: Boolean(detail?.providerModelId),
        });
        return;
    }

    const recorded = await recordCostOnce({
        tenantId: detail.tenantId,
        invocationId: detail.invocationId,
        timestamp: detail.timestamp || new Date().toISOString(),
        provider: detail.provider,
        providerModelId: detail.providerModelId,
        usage: detail.usage ?? {},
        totalCost: detail.cost?.totalCost ?? null,
        currency: detail.cost?.currency ?? 'USD',
    });

    if (recorded) {
        logger.info('Aggregated invocation cost', {
            invocationId: detail.invocationId,
            providerModelId: detail.providerModelId,
        });
    } else {
        logger.info('Invocation already aggregated — skipping', {
            invocationId: detail.invocationId,
        });
    }
};

export const handler = middy(lambdaHandler).use(
    backgroundMiddleware({ logger, tracer, metrics }),
);
