/**
 * GET /models/health — this domain's health, for the platform console.
 *
 * The models domain was absent from the platform health page entirely, and not by
 * choice: `OBSERVABILITY_DOMAINS` is derived from `LambdaLayers.DOMAIN_LAYER_NAMES`,
 * a list of PYTHON domain layers. This domain is Node.js and has no such layer, so
 * it was structurally invisible — and so were its queues, including the async-jobs
 * dead-letter queue. Adding it to that list requires this endpoint to exist first,
 * because the composer runs a SigV4 self-test against `GET /{domain}/health` and a
 * domain that cannot answer would score as failing forever.
 *
 * Bands and their meanings come from `contracts/health/health-bands.json`. The
 * rollup takes the WORST check: a single failing dependency means this domain
 * cannot serve, so averaging would hide it.
 *
 * Checks exercise the real read paths rather than describing infrastructure. A
 * `DescribeTable` proves a table exists; a read proves this function can actually
 * use it, which is the thing that breaks.
 *
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse } from '@medialake/utilities';
import { getModelPolicy } from '../../infra/catalog-repository.js';
import { getJob } from '../../infra/invocation-repository.js';

/** Bands this endpoint can report, worst last. Mirrors the shared contract. */
const BAND_RANK = { healthy: 0, unknown: 1, degraded: 2, error: 3 } as const;
type Band = keyof typeof BAND_RANK;

interface Check {
    id: string;
    band: Band;
    latencyMs: number;
    detail?: string;
}

/**
 * A key that is not expected to exist.
 *
 * The probe asserts reachability and permission, not content: a miss is a healthy
 * answer, because the read completed. Only a raised error is unhealthy.
 */
const PROBE_ID = '__health_probe__';

async function timed(id: string, probe: () => Promise<unknown>): Promise<Check> {
    const started = Date.now();
    try {
        await probe();
        return { id, band: 'healthy', latencyMs: Date.now() - started };
    } catch (error) {
        return {
            id,
            band: 'error',
            latencyMs: Date.now() - started,
            // The message, not the stack: this payload is rendered in an operator
            // console, and a stack there is noise rather than signal.
            detail: error instanceof Error ? error.message : String(error),
        };
    }
}

export const health: RouteHandler = async (_event, ctx, _params) => {
    const checks = await Promise.all([
        // The catalog: without it no model reference can be resolved, so nothing in
        // this domain can be invoked.
        timed('models-catalog-table', () => getModelPolicy(ctx.tenantId)),
        // The invocations table: holds both usage records and async job state, so a
        // failure here loses cost attribution AND strands every queued job.
        timed('models-invocations-table', () => getJob(ctx.tenantId, PROBE_ID)),
    ]);

    const band = checks.reduce<Band>(
        (worst, check) => (BAND_RANK[check.band] > BAND_RANK[worst] ? check.band : worst),
        'healthy',
    );

    return jsonResponse({ domain: 'models', band, checks });
};
