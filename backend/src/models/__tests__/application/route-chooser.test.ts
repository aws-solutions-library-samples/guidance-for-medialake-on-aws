/**
 * The route chooser: `single` at `home`.
 *
 * Candidates are the Model's Deployments `ready` at `home` for its serving version; the
 * `single` strategy returns that member with a deterministic `routingDecisionId`; no
 * candidate is `MODEL_UNAVAILABLE` naming the status that blocks it.
 */

import { describe, expect, it } from 'vitest';
import {
    SingleHomeRouteChooser,
    decisionFor,
    filterByPolicy,
    rankByInputLocation,
    routingDecisionId,
    type RouteChooser,
    type RoutePolicyContext,
} from '../../application/route-chooser.js';
import { DataResidencyRefusedError, ModelLocationRefusedError } from '../../domain/location-refused.js';
import { ModelUnavailableError } from '../../domain/model-unavailable.js';
import { toErrorOutcome } from '../../application/error-outcome.js';
import type { RuntimeModelView } from '../../infra/runtime-descriptors.js';
import { fixtureView } from '../infra/runtime-fixture.js';

const chooser = new SingleHomeRouteChooser();
const request = (view: RuntimeModelView, extra: Partial<{ attempt: number; exclude: string[] }> = {}) => ({
    view,
    idempotencyKey: 'job-1',
    attempt: extra.attempt ?? 0,
    excludeDeploymentIds: extra.exclude,
});

function withDeployment(patch: Partial<RuntimeModelView['deployments'][number]>): RuntimeModelView {
    const view = fixtureView();
    return { ...view, deployments: [{ ...view.deployments[0]!, ...patch }] };
}

function unavailable(view: RuntimeModelView, extra?: { exclude?: string[] }): ModelUnavailableError {
    try {
        chooser.choose(request(view, extra));
    } catch (error) {
        if (error instanceof ModelUnavailableError) return error;
        throw error;
    }
    throw new Error('expected MODEL_UNAVAILABLE');
}

describe('SingleHomeRouteChooser', () => {
    it('returns the single home member, ready on the serving version', () => {
        const view = fixtureView();
        const decision = chooser.choose(request(view));
        expect(decision.deployment.deploymentId).toBe(view.deployments[0]!.deploymentId);
        expect(decision.target).toBe(view.deployments[0]!.targetDescriptor);
        expect(decision).toMatchObject({ strategy: 'single', policyVersion: 1, attempt: 0 });
    });

    it('decides deterministically: same job, policy, Deployment and attempt → same id', () => {
        const view = fixtureView();
        const a = chooser.choose(request(view));
        const b = chooser.choose(request(fixtureView()));
        expect(a.routingDecisionId).toBe(b.routingDecisionId);
        expect(a.routingDecisionId).toMatch(/^rd_[0-9a-f]{32}$/);
        // A new decision (after not_accepted) is a new id; so is another job.
        expect(chooser.choose(request(view, { attempt: 1 })).routingDecisionId).not.toBe(a.routingDecisionId);
        expect(
            chooser.choose({ ...request(view), idempotencyKey: 'job-2' }).routingDecisionId,
        ).not.toBe(a.routingDecisionId);
        expect(a.routingDecisionId).toBe(
            routingDecisionId({
                idempotencyKey: 'job-1',
                installationId: view.model.installationId,
                policyVersion: 1,
                deploymentId: view.deployments[0]!.deploymentId,
                attempt: 0,
            }),
        );
    });

    it.each([
        ['waiting_for_capacity', 'waiting_for_capacity'],
        ['provisioning', 'provisioning'],
        ['updating', 'updating'],
        ['failed', 'failed'],
        ['draining', 'draining'],
    ] as const)('no ready Deployment (%s) is MODEL_UNAVAILABLE naming the status', (status, blocking) => {
        const error = unavailable(withDeployment({ status, statusReason: 'capacity wait' }));
        expect(error.details.blockingStatus).toBe(blocking);
        expect(error.message).toContain(`'${status}'`);
        expect(error.message).toContain('capacity wait');
        expect(error.retryable).toBe(true);
        expect(toErrorOutcome(error)).toMatchObject({
            code: 'MODEL_UNAVAILABLE',
            httpStatus: 503,
            retryable: true,
            details: expect.objectContaining({ blockingStatus: blocking }),
        });
    });

    it('a Deployment ready on another version is not a candidate', () => {
        const error = unavailable(withDeployment({ currentVersion: '0.9.0' }));
        expect(error.details.blockingStatus).toBe('version_mismatch');
    });

    it('a ready Deployment without a target descriptor is not a candidate', () => {
        expect(unavailable(withDeployment({ targetDescriptor: null })).details.blockingStatus).toBe(
            'no_target_descriptor',
        );
    });

    it('a removed tombstone is no Deployment at all', () => {
        expect(unavailable(withDeployment({ status: 'removed' })).details.blockingStatus).toBe('no_deployment');
    });

    it('a Deployment refused in this pickup is excluded, naming not_accepted', () => {
        const view = fixtureView();
        const error = unavailable(view, { exclude: [view.deployments[0]!.deploymentId] });
        expect(error.details.blockingStatus).toBe('not_accepted');
    });

    it('a removed Model is unavailable and not retryable', () => {
        const view = fixtureView();
        view.model.aggregateStatus = 'removed';
        const error = unavailable(view);
        expect(error.details.blockingStatus).toBe('removed');
        expect(toErrorOutcome(error).retryable).toBe(false);
    });

    it('routes outside home only through the gateway the descriptor names', () => {
        const error = unavailable(withDeployment({ locationId: 'loc-eu' }));
        // The member says home, so a Deployment elsewhere does not match it at all.
        expect(error.details.blockingStatus).toBe('no_deployment');
        const view = withDeployment({ locationId: 'loc-eu' });
        view.model.placement.members[0]!.locationId = 'loc-eu';
        expect(unavailable(view).details.blockingStatus).toBe('location:loc-eu');
        const target = view.deployments[0]!.targetDescriptor!;
        view.deployments[0] = {
            ...view.deployments[0]!,
            targetDescriptor: {
                ...target,
                locationId: 'loc-eu',
                gateway: {
                    functionArn: 'arn:aws:lambda:eu-central-1:111122223333:function:ml-dev-modelctl-gateway',
                    region: 'eu-central-1',
                },
            },
        };
        expect(chooser.choose(request(view)).deployment.locationId).toBe('loc-eu');
    });

    it('refuses a strategy it does not know without retry', () => {
        const view = fixtureView();
        view.model.placement.strategy = 'round-robin';
        const error = unavailable(view);
        expect(error.details.blockingStatus).toBe('strategy:round-robin');
        expect(error.retryable).toBe(false);
    });

    it('implements the policy hooks', () => {
        const asInterface: RouteChooser = chooser;
        expect(typeof asInterface.filterByPolicy).toBe('function');
        expect(typeof asInterface.rankByInputLocation).toBe('function');
    });

    it('decisionFor refuses a Deployment with no target descriptor', () => {
        const view = withDeployment({ targetDescriptor: null });
        expect(() => decisionFor(request(view), view.deployments[0]!)).toThrow(ModelUnavailableError);
    });
});


describe('multi-member strategies', () => {
    const gateway = {
        functionArn: 'arn:aws:lambda:eu-west-1:111122223333:function:ml-dev-modelctl-gateway',
        region: 'eu-west-1',
    };

    /** Home plus `loc-eu`, with the given strategy, roles and weights. */
    function twoMembers(
        strategy: 'active-active' | 'active-passive',
        opts: { failover?: string; homeWeight?: number; awayWeight?: number } = {},
    ): RuntimeModelView {
        const view = fixtureView();
        const home = view.deployments[0]!;
        const homeMember = view.model.placement.members[0]!;
        const passive = strategy === 'active-passive';
        const away = {
            ...home,
            deploymentId: '01JC8ZK00000000000000000AW',
            locationId: 'loc-eu',
            role: passive ? 'passive' : 'active',
            priority: 1,
            weight: opts.awayWeight ?? 1,
            targetDescriptor: { ...home.targetDescriptor!, locationId: 'loc-eu', gateway },
        };
        return {
            ...view,
            model: {
                ...view.model,
                placement: {
                    ...view.model.placement,
                    strategy,
                    failoverMode: opts.failover ?? 'none',
                    members: [
                        { ...homeMember, weight: opts.homeWeight ?? 1 },
                        { ...homeMember, locationId: 'loc-eu', role: away.role, priority: 1, weight: away.weight },
                    ],
                },
            },
            deployments: [{ ...home, weight: opts.homeWeight ?? 1 }, away],
        };
    }

    it('active-passive routes to the active member only, without failover', () => {
        const view = twoMembers('active-passive');
        expect(chooser.choose(request(view)).deployment.locationId).toBe('home');
        const homeDown = { ...view, deployments: [{ ...view.deployments[0]!, status: 'failed' as const }, view.deployments[1]!] };
        expect(() => chooser.choose(request(homeDown))).toThrow(ModelUnavailableError);
    });

    it('active-passive with before-acceptance failover moves to the passive member', () => {
        const view = twoMembers('active-passive', { failover: 'before-acceptance' });
        const homeId = view.deployments[0]!.deploymentId;
        expect(chooser.choose(request(view, { exclude: [homeId] })).deployment.locationId).toBe('loc-eu');
    });

    describe('tenant policy and residency', () => {
        const locations = (eu: string[] = ['EU'], away: { status?: string; j?: string[] } = {}) =>
            new Map([
                ['home', { locationId: 'home', status: 'enabled', jurisdictions: eu }],
                [
                    'loc-eu',
                    { locationId: 'loc-eu', status: away.status ?? 'enabled', jurisdictions: away.j ?? ['EU'] },
                ],
            ]);
        const withContext = (view: RuntimeModelView, context: RoutePolicyContext) => ({
            ...request(view),
            context,
        });
        const awayOnly = (view: RuntimeModelView) => ({
            ...view,
            deployments: [{ ...view.deployments[0]!, status: 'failed' as const }, view.deployments[1]!],
        });

        it('keeps the strategy order when the policy allows everything', () => {
            const view = twoMembers('active-passive', { failover: 'before-acceptance' });
            const d = chooser.choose(withContext(view, { locations: locations() }));
            expect(d.deployment.locationId).toBe('home');
        });

        it('allowedLocations excluding every candidate is MODEL_LOCATION_REFUSED', () => {
            const view = awayOnly(twoMembers('active-active'));
            const refused = () =>
                chooser.choose(withContext(view, { allowedLocations: ['home'], locations: locations() }));
            expect(refused).toThrow(ModelLocationRefusedError);
            try {
                refused();
            } catch (error) {
                const out = toErrorOutcome(error);
                expect([out.code, out.retryable]).toEqual(['MODEL_LOCATION_REFUSED', false]);
            }
        });

        it('allowedJurisdictions skips a member outside them and routes to the next', () => {
            const view = twoMembers('active-active', { homeWeight: 0 });
            // Weight 0 drops home; loc-eu is in US here, which the tenant does not allow.
            const ctx = { allowedJurisdictions: ['EU'], locations: locations(['EU'], { j: ['US'] }) };
            expect(() => chooser.choose(withContext(view, ctx))).toThrow(ModelLocationRefusedError);
            const both = twoMembers('active-active');
            const d = chooser.choose(withContext(both, ctx));
            expect(d.deployment.locationId).toBe('home');
        });

        it('input data never moves to another jurisdiction: DATA_RESIDENCY_REFUSED', () => {
            const view = awayOnly(twoMembers('active-active'));
            const ctx = { inputLocationId: 'home', locations: locations(['EU'], { j: ['US'] }) };
            expect(() => chooser.choose(withContext(view, ctx))).toThrow(DataResidencyRefusedError);
            // Same jurisdiction: allowed.
            const ok = chooser.choose(withContext(view, { inputLocationId: 'home', locations: locations() }));
            expect(ok.deployment.locationId).toBe('loc-eu');
        });

        it('a location that is not enabled is unavailable, not refused', () => {
            const view = awayOnly(twoMembers('active-active'));
            const ctx = { locations: locations(['EU'], { status: 'degraded' }) };
            expect(() => chooser.choose(withContext(view, ctx))).toThrow(ModelUnavailableError);
        });

        it('ranks the input location first without breaking the strategy order', () => {
            const view = twoMembers('active-active');
            const ranked = rankByInputLocation(view.deployments, 'loc-eu');
            expect(ranked.map((d) => d.locationId)).toEqual(['loc-eu', 'home']);
            const d = chooser.choose(withContext(view, { inputLocationId: 'loc-eu', locations: locations() }));
            expect(d.deployment.locationId).toBe('loc-eu');
        });

        it('filterByPolicy says why each candidate was dropped', () => {
            const view = twoMembers('active-active');
            const f = filterByPolicy(view.deployments, {
                allowedLocations: ['loc-eu'],
                locations: locations(),
            });
            expect(f.allowed.map((d) => d.locationId)).toEqual(['loc-eu']);
            expect(f.tenant).toEqual([{ locationId: 'home', reason: 'not in allowedLocations' }]);
        });
    });

    it('active-active is deterministic per job and spreads jobs by weight', () => {
        const view = twoMembers('active-active');
        const a = chooser.choose({ ...request(view), idempotencyKey: 'job-x' });
        const b = chooser.choose({ ...request(view), idempotencyKey: 'job-x' });
        expect(a.deployment.deploymentId).toBe(b.deployment.deploymentId);
        const seen = new Set<string>();
        for (let i = 0; i < 64; i += 1) {
            seen.add(chooser.choose({ ...request(view), idempotencyKey: `job-${i}` }).deployment.locationId);
        }
        expect(seen).toEqual(new Set(['home', 'loc-eu']));
        const weighted = twoMembers('active-active', { awayWeight: 0 });
        for (let i = 0; i < 16; i += 1) {
            expect(chooser.choose({ ...request(weighted), idempotencyKey: `job-${i}` }).deployment.locationId).toBe('home');
        }
    });

    it('active-active moves to the other member after not_accepted', () => {
        const view = twoMembers('active-active');
        const first = chooser.choose(request(view));
        const next = chooser.choose(request(view, { attempt: 1, exclude: [first.deployment.deploymentId] }));
        expect(next.deployment.deploymentId).not.toBe(first.deployment.deploymentId);
        const none = unavailable(view, {
            exclude: view.deployments.map((d) => d.deploymentId),
        });
        expect(none.details.blockingStatus).toBe('not_accepted');
    });
});
