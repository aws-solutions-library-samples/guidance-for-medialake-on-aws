/**
 * Pricing a completed async job against the catalog's rate for its model.
 *
 * WHY PRICING HAPPENS HERE AND NOT IN THE PROCESSORS
 * -------------------------------------------------
 * Each processor built a synthetic `ResolvedModel` from the job payload to satisfy
 * the provider adapter, and that object carries `metadata: {}` — no pricing. Any
 * cost computed from it was therefore null by construction, which is exactly what
 * every async job recorded regardless of what the catalog knew. Reading the
 * provider model once, here, is what gives an async job a rate at all; the
 * processors report quantities, which is the part only they can know.
 *
 * A catalog read failure prices as unknown rather than failing the job: the work
 * is done and its result is durable, and refusing to record it would lose the
 * usage as well as the cost.
 *
 * Lives in its own module rather than in the worker entry point because the entry
 * point is now a thin SQS shell and pricing is called from the processor registry,
 * where each job type declares the units it can bill on.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { calculateCost } from '../../domain/cost-calculator.js';
import { pricedAmong } from '../../domain/cost-units.js';
import type {
    CostResult,
    ModelPricing,
    UsageQuantities,
    UsageUnit,
} from '../../domain/models.js';
import { getProviderModel } from '../../infra/catalog-repository.js';
import { fetchSageMakerHostingPrice } from '../../infra/compute-pricing.js';
import type { PricedInstance } from '../../infra/serving-instance.js';
import type { JobPayload } from '../../infra/sqs-client.js';

const logger = new Logger({ serviceName: 'async-job-pricing' });

export interface PriceJobOptions {
    expected?: UsageUnit[];
    incomplete?: UsageUnit[];
    variant?: string;
    /**
     * Set when a pool of instance types served the job: the compute-second rate is
     * the serving type's hourly price, not the catalog's (which follows the first
     * listed type). A failed lookup keeps the catalog rate.
     */
    instance?: PricedInstance;
}

const HOURLY_PRICE_TTL_MS = 60 * 60 * 1000;
const hourlyPrices = new Map<string, { at: number; usd: number }>();

async function hostingRatePerSecond(instance: PricedInstance): Promise<number | undefined> {
    const region = instance.region ?? process.env.AWS_REGION;
    if (!region) return undefined;
    const key = `${region}\u0000${instance.instanceType}`;
    const hit = hourlyPrices.get(key);
    if (hit && Date.now() - hit.at < HOURLY_PRICE_TTL_MS) return hit.usd / 3600;
    const price = await fetchSageMakerHostingPrice(region, instance.instanceType);
    if (!price) return undefined;
    hourlyPrices.set(key, { at: Date.now(), usd: price.usd });
    return price.usd / 3600;
}

/** Test hook. */
export function resetHostingPriceCache(): void {
    hourlyPrices.clear();
}

export async function priceJob(
    payload: JobPayload,
    usage: UsageQuantities,
    options: PriceJobOptions = {},
): Promise<CostResult> {
    let pricing: ModelPricing | undefined;
    try {
        const providerModel = await getProviderModel(
            payload.tenantId,
            payload.provider,
            payload.providerModelId,
        );
        pricing = providerModel?.pricing;
        if (pricing && options.instance) {
            const perComputeSecond = await hostingRatePerSecond(options.instance);
            if (perComputeSecond !== undefined) {
                pricing = { ...pricing, perComputeSecond };
            } else {
                logger.warn('No list price for the serving instance type; using the catalog rate', {
                    jobId: payload.jobId,
                    instanceType: options.instance.instanceType,
                });
            }
        }
    } catch (err) {
        logger.error('Failed to read the catalog rate; recording cost as unknown', {
            jobId: payload.jobId,
            error: String(err),
        });
    }
    // Narrow the declared units to what this model actually bills on. A job that
    // measures both images and megapixels must not report unknown just because the
    // card prices only one of them — but if it prices NEITHER, the declaration stays
    // so the cost reads unknown rather than silently free.
    const declared = options.expected ?? [];
    const priced = pricing ? pricedAmong(pricing, declared) : [];
    const { instance: _instance, ...costOptions } = options;
    const cost = calculateCost({ metadata: { pricing } }, usage, {
        ...costOptions,
        expected: priced.length > 0 ? priced : declared,
    });
    if (cost.totalCost === null) {
        // Logged because an unpriced job is a real accounting gap, and the reason
        // names which of the two fixes applies: add a rate, or find out why the
        // provider reported no quantity.
        logger.warn('Async job cost is unknown', {
            jobId: payload.jobId,
            providerModelId: payload.providerModelId,
            reason: cost.reason,
            unpricedUnits: cost.unpricedUnits,
        });
    }
    return cost;
}
