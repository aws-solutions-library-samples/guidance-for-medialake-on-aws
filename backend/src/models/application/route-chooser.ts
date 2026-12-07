/**
 * Deterministic routing of a runtime-model call to one Deployment.
 *
 * The placement strategies ({@link SingleHomeRouteChooser}): `single` (the one member),
 * `active-passive` (the active member; a passive one, by priority, only with
 * `failover: before-acceptance`) and `active-active` (weighted rendezvous hashing of the job's
 * idempotency key, so one job always prefers the same member and a `not_accepted` retry moves
 * to the next). With a {@link RoutePolicyContext}, step 1 drops Deployments in a
 * location that is not enabled, then those the tenant's `allowedLocations` /
 * `allowedJurisdictions` exclude, then those whose jurisdiction the input may not move to;
 * step 2 ranks candidates in the input's own location first. When candidates existed but
 * every one was excluded the call is refused (`MODEL_LOCATION_REFUSED` /
 * `DATA_RESIDENCY_REFUSED`, not retryable) and nothing is transferred.
 *
 * A decision is a pure function of its inputs, so a redelivered job recomputes the same
 * `routingDecisionId` for the same attempt. The caller writes that decision to the job
 * item BEFORE the call (`application/pinned-route.ts`), and only a `not_accepted` outcome
 * may lead to another decision.
 */

import { createHash } from 'node:crypto';
import { DataResidencyRefusedError, ModelLocationRefusedError } from '../domain/location-refused.js';
import type { ResidencyDecision } from '../domain/job-routing.js';
import { ModelUnavailableError } from '../domain/model-unavailable.js';
import {
    HOME_LOCATION_ID,
    type RouteLocation,
    type RuntimeDeployment,
    type RuntimeModelView,
    type TargetDescriptor,
} from '../infra/runtime-descriptors.js';

/** What a chooser is asked. */
export interface RouteRequest {
    view: RuntimeModelView;
    /** Stable across redeliveries of one job (the job id, or the caller's key). */
    idempotencyKey: string;
    /** 0 for the first decision of a job, +1 for each decision after a `not_accepted`. */
    attempt: number;
    /** Deployments already refused in THIS pickup (`not_accepted`), skipped. */
    excludeDeploymentIds?: readonly string[];
    /** The tenant's location policy and the input's location. */
    context?: RoutePolicyContext;
}

/** One routing decision, as written to the job item before the call. */
export interface RouteDecision {
    routingDecisionId: string;
    strategy: string;
    policyVersion: number;
    attempt: number;
    installationId: string;
    deployment: RuntimeDeployment;
    target: TargetDescriptor;
    /** Set when the choice passed the tenant-policy and residency filters. */
    residency?: ResidencyDecision;
}

export type { RouteLocation };

/** The tenant/input context: location policy and input location. */
export interface RoutePolicyContext {
    /** Absent or empty: every location. */
    allowedLocations?: readonly string[];
    /** Absent or empty: every jurisdiction. */
    allowedJurisdictions?: readonly string[];
    /** The location that holds the input (home for home buckets and unknown buckets). */
    inputLocationId?: string;
    /** Every known location; a Deployment whose location is absent is treated as enabled. */
    locations?: ReadonlyMap<string, RouteLocation>;
}

export interface RouteChooser {
    /** The eligible Deployments, in preference order. */
    candidates(request: RouteRequest): RuntimeDeployment[];
    /** The decision, or {@link ModelUnavailableError} naming the blocking status. */
    choose(request: RouteRequest): RouteDecision;
    /**
     * TODO: location health, `allowedLocations`/`allowedJurisdictions`
     * and the input's jurisdiction; refusals become `MODEL_LOCATION_REFUSED` /
     * `DATA_RESIDENCY_REFUSED`. Not implemented yet.
     */
    filterByPolicy?(candidates: RuntimeDeployment[], context: RoutePolicyContext): PolicyFilterResult;
    /** Candidates in the input's location first, otherwise in order. */
    rankByInputLocation?(candidates: RuntimeDeployment[], inputLocationId: string): RuntimeDeployment[];
}

/** What step 1 kept, and why each other candidate was dropped. */
export interface PolicyFilterResult {
    allowed: RuntimeDeployment[];
    unhealthy: { locationId: string; reason: string }[];
    tenant: { locationId: string; reason: string }[];
    residency: { locationId: string; reason: string }[];
}

/**
 * The location policy filter over a candidate list, keeping its order.
 *
 * Health first (a location that is not `enabled` cannot take the call: that is unavailable,
 * not refused), then the tenant's policy, then residency: a Deployment outside the input's
 * location must share one of the input location's jurisdictions. An input location with no
 * declared jurisdiction restricts nothing.
 */
export function filterByPolicy(
    candidates: readonly RuntimeDeployment[],
    context: RoutePolicyContext,
): PolicyFilterResult {
    const out: PolicyFilterResult = { allowed: [], unhealthy: [], tenant: [], residency: [] };
    const locations = context.locations ?? new Map<string, RouteLocation>();
    const inputLocation = context.inputLocationId ?? HOME_LOCATION_ID;
    const inputJurisdictions = locations.get(inputLocation)?.jurisdictions ?? [];
    const allowedLocations = context.allowedLocations?.length ? new Set(context.allowedLocations) : null;
    const allowedJurisdictions = context.allowedJurisdictions?.length
        ? new Set(context.allowedJurisdictions)
        : null;
    for (const d of candidates) {
        const loc = locations.get(d.locationId);
        const jurisdictions = loc?.jurisdictions ?? [];
        if (loc && d.locationId !== HOME_LOCATION_ID && loc.status !== 'enabled') {
            out.unhealthy.push({ locationId: d.locationId, reason: `location is ${loc.status}` });
        } else if (allowedLocations && !allowedLocations.has(d.locationId)) {
            out.tenant.push({ locationId: d.locationId, reason: 'not in allowedLocations' });
        } else if (allowedJurisdictions && !jurisdictions.some((j) => allowedJurisdictions.has(j))) {
            out.tenant.push({
                locationId: d.locationId,
                reason: `jurisdictions [${jurisdictions.join(', ')}] not in allowedJurisdictions`,
            });
        } else if (
            d.locationId !== inputLocation &&
            inputJurisdictions.length > 0 &&
            !jurisdictions.some((j) => inputJurisdictions.includes(j))
        ) {
            out.residency.push({
                locationId: d.locationId,
                reason: `input in [${inputJurisdictions.join(', ')}] may not move to [${jurisdictions.join(', ')}]`,
            });
        } else {
            out.allowed.push(d);
        }
    }
    return out;
}

/** The input's location first; a stable partition of the given order. */
export function rankByInputLocation(
    candidates: readonly RuntimeDeployment[],
    inputLocationId: string,
): RuntimeDeployment[] {
    return [
        ...candidates.filter((d) => d.locationId === inputLocationId),
        ...candidates.filter((d) => d.locationId !== inputLocationId),
    ];
}

/**
 * The deterministic id of one decision: same job, policy, Deployment and attempt → same id.
 * `rd_` + 32 hex characters of SHA-256 over an unambiguous JSON array.
 */
export function routingDecisionId(parts: {
    idempotencyKey: string;
    installationId: string;
    policyVersion: number;
    deploymentId: string;
    attempt: number;
}): string {
    const material = JSON.stringify([
        parts.idempotencyKey,
        parts.installationId,
        parts.policyVersion,
        parts.deploymentId,
        parts.attempt,
    ]);
    return `rd_${createHash('sha256').update(material, 'utf8').digest('hex').slice(0, 32)}`;
}

/** Build the decision for a chosen Deployment (also used to restore a pinned one). */
export function decisionFor(
    request: Pick<RouteRequest, 'view' | 'idempotencyKey' | 'attempt'>,
    deployment: RuntimeDeployment,
): RouteDecision {
    const target = deployment.targetDescriptor;
    if (!target) {
        throw new ModelUnavailableError(
            `Deployment ${deployment.deploymentId} has no target descriptor`,
            blocking(request.view, deployment, 'no_target_descriptor'),
        );
    }
    const { model } = request.view;
    return {
        routingDecisionId: routingDecisionId({
            idempotencyKey: request.idempotencyKey,
            installationId: model.installationId,
            policyVersion: model.placement.policyVersion,
            deploymentId: deployment.deploymentId,
            attempt: request.attempt,
        }),
        strategy: model.placement.strategy,
        policyVersion: model.placement.policyVersion,
        attempt: request.attempt,
        installationId: model.installationId,
        deployment,
        target,
    };
}

function blocking(
    view: RuntimeModelView,
    deployment: RuntimeDeployment | undefined,
    blockingStatus: string,
) {
    return {
        providerModelId: view.model.providerModelId,
        installationId: view.model.installationId,
        ...(deployment
            ? {
                  deploymentId: deployment.deploymentId,
                  locationId: deployment.locationId,
                  statusReason: deployment.statusReason,
              }
            : {}),
        blockingStatus,
    };
}

/**
 * Weighted rendezvous score (lower wins): `-ln(u) / weight`, `u` uniform in (0, 1) from
 * SHA-256 of the key and the Deployment. Deterministic, and each member's share of keys is
 * its weight over the total.
 */
function rendezvousScore(key: string, deploymentId: string, weight: number): number {
    const h = createHash('sha256').update(`${key}|${deploymentId}`, 'utf8').digest();
    const u = (h.readUIntBE(0, 6) + 1) / (2 ** 48 + 1);
    return -Math.log(u) / weight;
}

/** Home is called directly; any other location only through the gateway its descriptor names. */
function reachable(d: RuntimeDeployment): boolean {
    return d.locationId === HOME_LOCATION_ID || Boolean(d.targetDescriptor?.gateway?.functionArn);
}

/**
 * The Model's one `single` member: at `home`, or in a satellite location reached
 * through its gateway.
 *
 * Candidate = the live Deployment matching the member's (location, profile, driver),
 * `ready`, at `home`, serving the Model's version (`currentVersion = desiredVersion`, the
 * Model's current serving set), with a target descriptor, not refused in this pickup.
 */
export class SingleHomeRouteChooser implements RouteChooser {
    private memberDeployment(view: RuntimeModelView): RuntimeDeployment | undefined {
        const member = view.model.placement.members[0];
        if (!member) return undefined;
        return view.deployments.find(
            (d) =>
                d.status !== 'removed' &&
                d.locationId === member.locationId &&
                d.profile === member.profile &&
                d.driverId === member.driver,
        );
    }

    /** Each member's live Deployment, in member order. */
    private memberDeployments(view: RuntimeModelView): RuntimeDeployment[] {
        const out: RuntimeDeployment[] = [];
        for (const m of view.model.placement.members) {
            const d = view.deployments.find(
                (x) =>
                    x.status !== 'removed' &&
                    x.locationId === m.locationId &&
                    x.profile === m.profile &&
                    x.driverId === m.driver,
            );
            if (d) out.push(d);
        }
        return out;
    }

    private eligible(request: RouteRequest, d: RuntimeDeployment): boolean {
        return (
            reachable(d) &&
            d.status === 'ready' &&
            d.currentVersion === request.view.model.desiredVersion &&
            Boolean(d.targetDescriptor) &&
            !request.excludeDeploymentIds?.includes(d.deploymentId)
        );
    }

    /** `active-passive` and `active-active`. */
    private multiCandidates(request: RouteRequest): RuntimeDeployment[] {
        const { placement } = request.view.model;
        const all = this.memberDeployments(request.view);
        if (placement.strategy === 'active-passive') {
            const active = all.filter((d) => d.role === 'active');
            const passive =
                placement.failoverMode === 'before-acceptance'
                    ? all.filter((d) => d.role === 'passive').sort((a, b) => a.priority - b.priority)
                    : [];
            return [...active, ...passive].filter((d) => this.eligible(request, d));
        }
        return all
            .filter((d) => d.weight > 0 && this.eligible(request, d))
            .map((d) => ({ d, s: rendezvousScore(request.idempotencyKey, d.deploymentId, d.weight) }))
            .sort((a, b) => a.s - b.s || a.d.deploymentId.localeCompare(b.d.deploymentId))
            .map((x) => x.d);
    }

    candidates(request: RouteRequest): RuntimeDeployment[] {
        const { model } = request.view;
        if (model.aggregateStatus === 'removing' || model.aggregateStatus === 'removed') return [];
        if (model.placement.strategy === 'active-passive' || model.placement.strategy === 'active-active') {
            return this.multiCandidates(request);
        }
        if (model.placement.strategy !== 'single') return [];
        const d = this.memberDeployment(request.view);
        if (
            !d ||
            !reachable(d) ||
            d.status !== 'ready' ||
            d.currentVersion !== model.desiredVersion ||
            !d.targetDescriptor ||
            request.excludeDeploymentIds?.includes(d.deploymentId)
        ) {
            return [];
        }
        return [d];
    }

    choose(request: RouteRequest): RouteDecision {
        const base = this.candidates(request);
        if (base.length === 0) throw this.unavailable(request);
        const { context } = request;
        if (!context) return decisionFor(request, base[0]!);
        const filtered = filterByPolicy(base, context);
        if (filtered.allowed.length > 0) {
            const input = context.inputLocationId ?? HOME_LOCATION_ID;
            const chosen = rankByInputLocation(filtered.allowed, input)[0]!;
            return {
                ...decisionFor(request, chosen),
                residency: { decision: 'allowed', inputLocationId: input, targetLocationId: chosen.locationId },
            };
        }
        throw this.refused(request, filtered);
    }

    filterByPolicy(candidates: RuntimeDeployment[], context: RoutePolicyContext): PolicyFilterResult {
        return filterByPolicy(candidates, context);
    }

    rankByInputLocation(candidates: RuntimeDeployment[], inputLocationId: string): RuntimeDeployment[] {
        return rankByInputLocation(candidates, inputLocationId);
    }

    /** Every candidate was dropped by step 1: unavailable, or refused by policy or residency. */
    private refused(request: RouteRequest, f: PolicyFilterResult): Error {
        const { model } = request.view;
        const label = `'${model.providerModelId}'`;
        const details = { providerModelId: model.providerModelId, installationId: model.installationId };
        const say = (rows: { locationId: string; reason: string }[]) =>
            rows.map((r) => `${r.locationId} (${r.reason})`).join(', ');
        if (f.tenant.length > 0) {
            return new ModelLocationRefusedError(
                `Model ${label}: the tenant's location policy excludes every Deployment: ${say(f.tenant)}`,
                { ...details, refused: [...f.tenant, ...f.residency, ...f.unhealthy] },
            );
        }
        if (f.residency.length > 0) {
            return new DataResidencyRefusedError(
                `Model ${label}: the input may not move to any Deployment's location: ${say(f.residency)}`,
                { ...details, refused: [...f.residency, ...f.unhealthy] },
            );
        }
        const first = f.unhealthy[0];
        return new ModelUnavailableError(`Model ${label} has no Deployment in an enabled location: ${say(f.unhealthy)}`, {
            ...details,
            locationId: first?.locationId,
            blockingStatus: first ? `location:${first.locationId}` : 'no_deployment',
        });
    }

    /** Why there is no candidate, naming the status that blocks it. */
    private unavailable(request: RouteRequest): ModelUnavailableError {
        const { view } = request;
        const { model } = view;
        const label = `'${model.providerModelId}'`;
        if (
            (model.placement.strategy === 'active-passive' ||
                model.placement.strategy === 'active-active') &&
            model.aggregateStatus !== 'removing' &&
            model.aggregateStatus !== 'removed'
        ) {
            const all = this.memberDeployments(view);
            const first = all.find((d) => d.role === 'active') ?? all[0];
            const excluded = all.length > 0 && all.every((d) => request.excludeDeploymentIds?.includes(d.deploymentId));
            return new ModelUnavailableError(
                `Model ${label} (${model.placement.strategy}) has no eligible Deployment: ` +
                    all.map((d) => `${d.locationId} is ${d.status}`).join(', '),
                blocking(view, first, excluded ? 'not_accepted' : first ? first.status : 'no_deployment'),
            );
        }
        if (model.placement.strategy !== 'single') {
            // Reached only for a stored strategy other than `single`, `active-passive` or
            // `active-active`; a policy this chooser cannot route is a deployment fault, not a wait.
            return new ModelUnavailableError(
                `Model ${label} uses placement strategy '${model.placement.strategy}', which ` +
                    'this chooser cannot route',
                blocking(view, undefined, `strategy:${model.placement.strategy}`),
                { retryable: false },
            );
        }
        if (model.aggregateStatus === 'removing' || model.aggregateStatus === 'removed') {
            return new ModelUnavailableError(
                `Model ${label} is ${model.aggregateStatus}`,
                blocking(view, undefined, model.aggregateStatus),
                { retryable: false },
            );
        }
        const d = this.memberDeployment(view);
        if (!d) {
            return new ModelUnavailableError(
                `Model ${label} has no Deployment for its placement member`,
                blocking(view, undefined, 'no_deployment'),
            );
        }
        if (!reachable(d)) {
            return new ModelUnavailableError(
                `Model ${label} is placed at '${d.locationId}', whose Deployment has no gateway`,
                blocking(view, d, `location:${d.locationId}`),
                { retryable: false },
            );
        }
        if (request.excludeDeploymentIds?.includes(d.deploymentId)) {
            return new ModelUnavailableError(
                `Deployment ${d.deploymentId} of ${label} did not accept the call and no other ` +
                    'Deployment is eligible',
                blocking(view, d, 'not_accepted'),
            );
        }
        if (d.status !== 'ready') {
            return new ModelUnavailableError(
                `Model ${label} has no eligible Deployment: ${d.deploymentId} at ${d.locationId} ` +
                    `is '${d.status}'${d.statusReason ? ` (${d.statusReason})` : ''}`,
                blocking(view, d, d.status),
            );
        }
        if (d.currentVersion !== model.desiredVersion) {
            return new ModelUnavailableError(
                `Model ${label} has no eligible Deployment: ${d.deploymentId} serves ` +
                    `'${d.currentVersion ?? 'nothing'}', the Model serves '${model.desiredVersion}'`,
                blocking(view, d, 'version_mismatch'),
            );
        }
        return new ModelUnavailableError(
            `Deployment ${d.deploymentId} of ${label} is ready but has no target descriptor`,
            blocking(view, d, 'no_target_descriptor'),
        );
    }
}
