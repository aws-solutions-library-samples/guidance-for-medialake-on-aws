/**
 * Pin a job to a Deployment before the call, and reroute only on `not_accepted`.
 *
 * The async-job worker writes the routing decision — `deploymentId`, `locationId`,
 * `driverId`, `driverVersion`, `routingDecisionId` — to the job item with a conditional
 * write BEFORE it submits. The submit's outcome then decides what may happen next:
 *
 * * `accepted` — the job is pinned; every later `check`/`fetch` uses that Deployment.
 * * `ambiguous` (e.g. a timeout after the request was sent) — pinned as well: the call
 *   may be running, so no other Deployment is ever called for this job.
 * * `not_accepted` (refused before acceptance: throttled, connection refused, not ready)
 *   — the next candidate may be tried, recorded as a NEW decision (attempt + 1).
 *
 * A pin restored in `pending` (a worker died between pinning and recording the outcome)
 * is treated like `ambiguous`: the same Deployment may be called again, never another.
 *
 * Pure orchestration over ports — no AWS here — so the reroute rule is unit-tested
 * through the chooser hook with fake candidates.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import type { Acceptance, JobRouting } from '../domain/job-routing.js';
import { ModelUnavailableError } from '../domain/model-unavailable.js';
import type { RuntimeModelView } from '../infra/runtime-descriptors.js';
import {
    decisionFor,
    type RouteChooser,
    type RouteDecision,
    type RoutePolicyContext,
} from './route-chooser.js';

const logger = new Logger({ serviceName: 'models-pinned-route' });

export type { Acceptance, JobRouting };

/** The job item's routing, behind conditional writes (`infra/invocation-repository.ts`). */
export interface RoutePinStore {
    read(): Promise<JobRouting | null>;
    /**
     * Write `routing` conditionally: with `expectedPrevious = null` only when the job has
     * no routing yet (or already holds this same decision, a redelivery); otherwise only
     * while the stored decision is `expectedPrevious` AND `not_accepted`. Returns the
     * routing the job holds after the write — which is another worker's when it won.
     */
    pin(routing: JobRouting, expectedPrevious: string | null): Promise<JobRouting>;
    /** Record the outcome of a `pending` decision; false when it was not pending. */
    recordAcceptance(routingDecisionId: string, acceptance: Acceptance): Promise<boolean>;
}

export function routingOf(decision: RouteDecision, decidedAt: string): JobRouting {
    return {
        deploymentId: decision.deployment.deploymentId,
        locationId: decision.deployment.locationId,
        driverId: decision.deployment.driverId,
        driverVersion: decision.deployment.driverVersion,
        routingDecisionId: decision.routingDecisionId,
        installationId: decision.installationId,
        attempt: decision.attempt,
        acceptance: 'pending',
        decidedAt,
        ...(decision.residency ? { residency: decision.residency } : {}),
    };
}

/** The decision a stored pin names, against the current view (no new choice is made). */
export function pinnedDecision(
    view: RuntimeModelView,
    routing: JobRouting,
    idempotencyKey: string,
): RouteDecision {
    const deployment = view.deployments.find((d) => d.deploymentId === routing.deploymentId);
    if (!deployment || deployment.status === 'removed') {
        throw new ModelUnavailableError(
            `The job is pinned to Deployment ${routing.deploymentId}, which no longer exists`,
            {
                providerModelId: view.model.providerModelId,
                installationId: view.model.installationId,
                deploymentId: routing.deploymentId,
                locationId: routing.locationId,
                blockingStatus: deployment ? 'removed' : 'deployment_not_found',
            },
            // Pinned after acceptance (or possibly so): another Deployment is never tried.
            { retryable: false },
        );
    }
    return {
        ...decisionFor({ view, idempotencyKey, attempt: routing.attempt }, deployment),
        // The id that was recorded, even if the policy version moved since.
        routingDecisionId: routing.routingDecisionId,
    };
}

export interface PinnedSubmit<H> {
    decision: RouteDecision;
    routing: JobRouting;
    handle: H;
}

/**
 * Choose (or restore) the job's Deployment, pin it, submit, and record the outcome.
 *
 * Throws the submit's own error when nothing accepted it (so a throttle still parks the
 * job), {@link ModelUnavailableError} when there was no candidate to begin with, and the
 * submit's error unchanged for `ambiguous`.
 */
export async function submitPinned<H>(params: {
    chooser: RouteChooser;
    view: RuntimeModelView;
    idempotencyKey: string;
    store: RoutePinStore;
    submit: (decision: RouteDecision) => Promise<H>;
    /** Classify a submit failure. Anything not provably refused must be `ambiguous`. */
    acceptanceOf: (error: unknown) => 'not_accepted' | 'ambiguous';
    now?: () => Date;
    /** Decisions per pickup (fake multi-candidate choosers); default 5. */
    maxDecisions?: number;
    /** The tenant's location policy and the input's location. */
    context?: RoutePolicyContext;
}): Promise<PinnedSubmit<H>> {
    const now = params.now ?? (() => new Date());
    const max = params.maxDecisions ?? 5;
    const excluded: string[] = [];
    let stored = await params.store.read();
    let lastRefusal: unknown;

    for (let round = 0; round < max; round += 1) {
        let decision: RouteDecision;
        let routing: JobRouting;
        const stayPinned = stored !== null && stored.acceptance !== 'not_accepted';
        if (stayPinned) {
            // accepted / ambiguous / pending: the same Deployment, never another.
            routing = stored!;
            decision = pinnedDecision(params.view, routing, params.idempotencyKey);
        } else {
            const attempt = stored ? stored.attempt + 1 : 0;
            try {
                decision = params.chooser.choose({
                    view: params.view,
                    idempotencyKey: params.idempotencyKey,
                    attempt,
                    excludeDeploymentIds: excluded,
                    ...(params.context ? { context: params.context } : {}),
                });
            } catch (error) {
                // Every candidate refused in this pickup: surface the refusal itself so a
                // throttle parks the job and the next pickup decides again.
                if (lastRefusal !== undefined && error instanceof ModelUnavailableError) throw lastRefusal;
                throw error;
            }
            const wanted = routingOf(decision, now().toISOString());
            routing = await params.store.pin(wanted, stored?.routingDecisionId ?? null);
            if (routing.routingDecisionId !== wanted.routingDecisionId) {
                // Another worker pinned first; follow what the job item says.
                logger.warn('Job routing was pinned by another worker; following it', {
                    wanted: wanted.routingDecisionId,
                    stored: routing.routingDecisionId,
                });
                stored = routing;
                continue;
            }
        }

        let handle: H;
        try {
            handle = await params.submit(decision);
        } catch (error) {
            const acceptance = params.acceptanceOf(error);
            if (acceptance === 'ambiguous' || stayPinned) {
                // Ambiguous: pinned for good. A restored pin: its earlier outcome is
                // unknown, so it is never rerouted either — leave it pending.
                if (acceptance === 'ambiguous') {
                    await record(params.store, routing.routingDecisionId, 'ambiguous');
                }
                throw error;
            }
            const recorded = await record(params.store, routing.routingDecisionId, 'not_accepted');
            if (!recorded) throw error;
            logger.info('Deployment did not accept the call; trying the next candidate', {
                deploymentId: decision.deployment.deploymentId,
                routingDecisionId: decision.routingDecisionId,
                error: error instanceof Error ? error.message : String(error),
            });
            excluded.push(decision.deployment.deploymentId);
            stored = { ...routing, acceptance: 'not_accepted' };
            lastRefusal = error;
            continue;
        }
        if (routing.acceptance === 'pending') {
            await record(params.store, routing.routingDecisionId, 'accepted');
        }
        return { decision, routing: { ...routing, acceptance: 'accepted' }, handle };
    }
    throw lastRefusal ?? new Error('routing did not converge on a Deployment');
}

/**
 * Best-effort outcome write. An `accepted` call must never fail the job because the
 * bookkeeping write did; a refused `not_accepted` write stops a reroute (returns false).
 */
async function record(store: RoutePinStore, routingDecisionId: string, acceptance: Acceptance): Promise<boolean> {
    try {
        return await store.recordAcceptance(routingDecisionId, acceptance);
    } catch (error) {
        logger.error('Recording the routing outcome failed', {
            routingDecisionId,
            acceptance,
            error: error instanceof Error ? error.message : String(error),
        });
        return false;
    }
}
