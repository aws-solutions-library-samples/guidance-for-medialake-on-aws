/**
 * The instance type that actually served a pooled Deployment.
 *
 * A Deployment installed on a list of instance types (`ProductionVariant.InstancePools`)
 * lets SageMaker pick the first pool with capacity, so the descriptor's
 * `billing.instanceType` (the first listed) can differ from the hardware that ran the
 * job. The descriptor then also carries `billing.instanceTypes`, the ordered
 * comma-separated list. At completion, a home Deployment with a list asks SageMaker which
 * pool holds the instances; every other Deployment keeps the descriptor's value and
 * makes no call (a single type has nothing to resolve; a remote location lives in another
 * account).
 *
 * A serving container that reports its hardware (`result.json` `hardware`) settles it
 * without a call: the pool type whose facts (`billing.instancePoolFacts`) match wins. Else
 * DescribeEndpoint names the pool holding instances, and failing that the first listed type
 * is used, with a warning. DescribeEndpoint alone is wrong while a pool scales (no pool holds
 * an instance yet, or the old one still does).
 *
 * Answers from DescribeEndpoint are cached per endpoint for 60 s in Lambda memory.
 */

import { DescribeEndpointCommand, SageMakerClient } from '@aws-sdk/client-sagemaker';
import { Logger } from '@aws-lambda-powertools/logger';
import type { ReportedHardware } from './reported-hardware.js';
import type { TargetBilling } from './runtime-descriptors.js';

const logger = new Logger({ serviceName: 'serving-instance' });

export const SERVING_INSTANCE_CACHE_TTL_MS = 60_000;

/** What a pooled job is priced at: the serving type, in the Deployment's region. */
export interface PricedInstance {
    instanceType: string;
    region?: string;
}

export interface ServingInstance {
    /** The type to report; undefined when the descriptor names none. */
    instanceType?: string;
    /** Set only when a list of types is in play: the price must follow it. */
    priced?: PricedInstance;
}

interface EndpointFacts {
    endpointName: string;
    billing: TargetBilling;
    gateway?: unknown;
}

const clients = new Map<string, SageMakerClient>();
const cache = new Map<string, { at: number; type: string }>();

/** Test hook: forget cached clients and answers. */
export function resetServingInstanceCache(): void {
    clients.clear();
    cache.clear();
}

/** The ordered types a descriptor lists; empty for a single-type Deployment. */
export function pooledTypes(billing: TargetBilling): string[] {
    const types = (billing.instanceTypes ?? '')
        .split(',')
        .map((t) => t.trim())
        .filter(Boolean);
    return types.length > 1 ? types : [];
}

/** What an instance type's hardware is, as the driver put it in `billing.instancePoolFacts`. */
interface PoolFacts {
    gpuCount: number;
    vramBytes: number;
    hostMemoryBytes: number;
}

/** The pool's hardware facts by type; empty when the descriptor carries none or they are malformed. */
function poolFacts(billing: TargetBilling): Record<string, PoolFacts> {
    try {
        const parsed: unknown = JSON.parse(billing.instancePoolFacts ?? '{}');
        if (typeof parsed !== 'object' || parsed === null) return {};
        const out: Record<string, PoolFacts> = {};
        for (const [type, f] of Object.entries(parsed as Record<string, Record<string, unknown>>)) {
            if (
                typeof f?.gpuCount === 'number' &&
                typeof f.vramBytes === 'number' &&
                typeof f.hostMemoryBytes === 'number'
            ) {
                out[type] = {
                    gpuCount: f.gpuCount,
                    vramBytes: f.vramBytes,
                    hostMemoryBytes: f.hostMemoryBytes,
                };
            }
        }
        return out;
    } catch {
        return {};
    }
}

/** Reported per-GPU memory is a little under the nominal size (about 5 to 10 %, driver and ECC). */
const GPU_MEMORY_TOLERANCE = 0.1;

/**
 * The pool type whose facts match the reported hardware, or undefined. Per-GPU memory must be
 * within 10 % of a type's; of those, an equal GPU count wins when any has it (a container sees
 * every GPU of the instance, not only the ones the image uses); the host memory nearest the
 * reported one decides among the rest, types with no known host memory ranking last in the
 * order listed.
 */
export function matchPoolType(
    billing: TargetBilling,
    hardware: ReportedHardware,
): string | undefined {
    const facts = poolFacts(billing);
    let candidates = pooledTypes(billing).filter((t) => {
        const f = facts[t];
        return (
            f !== undefined &&
            f.vramBytes > 0 &&
            Math.abs(f.vramBytes - hardware.gpuMemoryBytes) / f.vramBytes <= GPU_MEMORY_TOLERANCE
        );
    });
    const sameCount = candidates.filter((t) => facts[t].gpuCount === hardware.gpuCount);
    if (sameCount.length > 0) candidates = sameCount;
    if (candidates.length === 0) return undefined;
    const distance = (t: string): number =>
        facts[t].hostMemoryBytes > 0
            ? Math.abs(facts[t].hostMemoryBytes - hardware.hostMemoryBytes)
            : Number.POSITIVE_INFINITY;
    // Stable sort: equal distances keep the listed (priority) order.
    return [...candidates].sort((a, b) => distance(a) - distance(b))[0];
}

/** The pool type holding the most instances right now; undefined when none holds any. */
async function describeRunningType(
    endpointName: string,
    region: string | undefined,
): Promise<string | undefined> {
    let client = clients.get(region ?? '');
    if (!client) {
        client = new SageMakerClient(region ? { region } : {});
        clients.set(region ?? '', client);
    }
    const described = await client.send(new DescribeEndpointCommand({ EndpointName: endpointName }));
    const pools = described.ProductionVariants?.[0]?.InstancePools ?? [];
    let best = 0;
    let bestType: string | undefined;
    for (const pool of pools) {
        const count = pool.CurrentInstanceCount ?? 0;
        if (pool.InstanceType && count > best) {
            best = count;
            bestType = pool.InstanceType;
        }
    }
    return bestType;
}

/**
 * The type serving a pooled endpoint right now, for the catalog: undefined when the
 * endpoint is scaled to zero, cannot be described, or is not a plain pooled endpoint.
 * Unlike {@link resolveServingInstance} it never falls back to the first listed type,
 * because a catalog rate must not claim a machine that is not running.
 */
export async function runningServingType(
    endpointName: string,
    billing: TargetBilling,
): Promise<string | undefined> {
    if (pooledTypes(billing).length === 0) return undefined;
    try {
        return await describeRunningType(endpointName, billing.region);
    } catch (err) {
        logger.warn('DescribeEndpoint failed; the catalog shows the pool, not one type', {
            endpointName,
            error: String(err),
        });
        return undefined;
    }
}

function servingOf(instanceType: string, entry: EndpointFacts): ServingInstance {
    const region = entry.billing.region;
    return { instanceType, priced: { instanceType, ...(region ? { region } : {}) } };
}

export async function resolveServingInstance(
    entry: EndpointFacts,
    hardware?: ReportedHardware,
): Promise<ServingInstance> {
    const listed = entry.billing.instanceType;
    const types = pooledTypes(entry.billing);
    if (types.length === 0) return { ...(listed ? { instanceType: listed } : {}) };
    if (hardware && hardware.gpuCount > 0) {
        const matched = matchPoolType(entry.billing, hardware);
        if (matched) return servingOf(matched, entry);
        logger.warn('The reported hardware matches no pool type; asking SageMaker', {
            endpointName: entry.endpointName,
            gpuCount: hardware.gpuCount,
            gpuMemoryBytes: hardware.gpuMemoryBytes,
        });
    }
    if (entry.gateway) return { ...(listed ? { instanceType: listed } : {}) };

    const first = listed ?? types[0];
    const key = entry.endpointName;
    const hit = cache.get(key);
    if (hit && Date.now() - hit.at < SERVING_INSTANCE_CACHE_TTL_MS) {
        return servingOf(hit.type, entry);
    }
    let type = first;
    try {
        const running = await describeRunningType(key, entry.billing.region);
        if (running) {
            type = running;
        } else {
            logger.warn('No pool holds an instance; using the first listed type', {
                endpointName: key,
                instanceType: first,
            });
        }
    } catch (err) {
        logger.warn('DescribeEndpoint failed; using the first listed type', {
            endpointName: key,
            error: String(err),
        });
        return servingOf(first, entry);
    }
    cache.set(key, { at: Date.now(), type });
    return servingOf(type, entry);
}
