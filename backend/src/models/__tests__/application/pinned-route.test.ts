/**
 * Job pinning and the acceptance boundary.
 *
 * Exercised through the chooser hook with fake candidates (unit level): a
 * chooser that offers several Deployments shows the reroute rule the single/home chooser
 * cannot — only a `not_accepted` submit leads to the next candidate, recorded as a new
 * decision; after `accepted` or `ambiguous` the job never calls another Deployment.
 */

import { describe, expect, it } from 'vitest';
import {
    submitPinned,
    type JobRouting,
    type RoutePinStore,
} from '../../application/pinned-route.js';
import {
    decisionFor,
    type RouteChooser,
    type RouteRequest,
} from '../../application/route-chooser.js';
import { ModelUnavailableError } from '../../domain/model-unavailable.js';
import type { RuntimeDeployment, RuntimeModelView } from '../../infra/runtime-descriptors.js';
import { fixtureView } from '../infra/runtime-fixture.js';

/** The fixture Model with N fake ready Deployments..DN, all routable. */
function viewWith(count: number): RuntimeModelView {
    const view = fixtureView();
    const base = view.deployments[0]!;
    const deployments: RuntimeDeployment[] = Array.from({ length: count }, (_, i) => {
        const deploymentId = `01JC8ZK00000000000000000D${i + 1}`;
        return {
            ...base,
            deploymentId,
            locationId: i === 0 ? 'home' : `loc-${i}`,
            targetDescriptor: { ...base.targetDescriptor!, deploymentId, endpointName: `endpoint-${i + 1}` },
        };
    });
    return { ...view, deployments };
}

/** A fake multi-candidate chooser: every routable Deployment, in order. */
class FakeChooser implements RouteChooser {
    requests: RouteRequest[] = [];
    candidates(request: RouteRequest) {
        return request.view.deployments.filter(
            (d) => d.status === 'ready' && !request.excludeDeploymentIds?.includes(d.deploymentId),
        );
    }
    choose(request: RouteRequest) {
        this.requests.push({ ...request, excludeDeploymentIds: [...(request.excludeDeploymentIds ?? [])] });
        const [first] = this.candidates(request);
        if (!first) {
            throw new ModelUnavailableError('no candidate', { blockingStatus: 'not_accepted' });
        }
        return decisionFor(request, first);
    }
}

/** The job item's `routing`, with the conditional semantics of `pinJobRoute`. */
class FakeStore implements RoutePinStore {
    routing: JobRouting | null;
    pins: { routing: JobRouting; expectedPrevious: string | null }[] = [];
    outcomes: { routingDecisionId: string; acceptance: string }[] = [];
    failRecord = false;
    constructor(initial: JobRouting | null = null) {
        this.routing = initial;
    }
    async read() {
        return this.routing ? { ...this.routing } : null;
    }
    async pin(routing: JobRouting, expectedPrevious: string | null) {
        this.pins.push({ routing, expectedPrevious });
        const current = this.routing;
        const ok =
            expectedPrevious === null
                ? current === null || current.routingDecisionId === routing.routingDecisionId
                : current?.routingDecisionId === expectedPrevious && current.acceptance === 'not_accepted';
        if (ok) this.routing = { ...routing };
        return { ...this.routing! };
    }
    async recordAcceptance(routingDecisionId: string, acceptance: 'accepted' | 'ambiguous' | 'not_accepted') {
        if (this.failRecord) throw new Error('DynamoDB unavailable');
        if (this.routing?.routingDecisionId !== routingDecisionId || this.routing.acceptance !== 'pending') {
            return false;
        }
        this.routing = { ...this.routing, acceptance };
        this.outcomes.push({ routingDecisionId, acceptance });
        return true;
    }
}

class Refused extends Error {
    constructor(readonly acceptance: 'not_accepted' | 'ambiguous') {
        super(acceptance);
    }
}

const acceptanceOf = (error: unknown) => (error instanceof Refused ? error.acceptance : 'ambiguous');

/** A submit that answers per Deployment: 'ok' | 'not_accepted' | 'ambiguous'. */
function submitter(answers: Record<string, 'ok' | 'not_accepted' | 'ambiguous'>) {
    const calls: string[] = [];
    return {
        calls,
        submit: async (decision: { deployment: RuntimeDeployment }) => {
            const id = decision.deployment.deploymentId;
            calls.push(id);
            const answer = answers[id] ?? 'ok';
            if (answer !== 'ok') throw new Refused(answer);
            return { inferenceId: `inf-${id}` };
        },
    };
}

const NOW = () => new Date('2026-11-09T00:00:00.000Z');

describe('submitPinned', () => {
    it('pins the job BEFORE submitting, then records accepted', async () => {
        const view = viewWith(1);
        const store = new FakeStore();
        const order: string[] = [];
        const result = await submitPinned({
            chooser: new FakeChooser(),
            view,
            idempotencyKey: 'job-1',
            store: {
                read: () => store.read(),
                pin: async (r, p) => {
                    order.push('pin');
                    return store.pin(r, p);
                },
                recordAcceptance: (id, a) => store.recordAcceptance(id, a),
            },
            submit: async () => {
                order.push('submit');
                return 'handle';
            },
            acceptanceOf,
            now: NOW,
        });
        expect(order).toEqual(['pin', 'submit']);
        expect(store.pins[0]).toEqual({
            expectedPrevious: null,
            routing: {
                deploymentId: view.deployments[0]!.deploymentId,
                locationId: 'home',
                driverId: 'sagemaker-async',
                driverVersion: '1.0.0',
                routingDecisionId: result.decision.routingDecisionId,
                installationId: view.model.installationId,
                attempt: 0,
                acceptance: 'pending',
                decidedAt: '2026-11-09T00:00:00.000Z',
            },
        });
        expect(store.routing!.acceptance).toBe('accepted');
        expect(result.handle).toBe('handle');
    });

    it('reroutes to the next candidate only on not_accepted, as a NEW decision', async () => {
        const view = viewWith(3);
        const [d1, d2] = view.deployments.map((d) => d.deploymentId);
        const store = new FakeStore();
        const chooser = new FakeChooser();
        const { calls, submit } = submitter({ [d1!]: 'not_accepted' });
        const result = await submitPinned({
            chooser, view, idempotencyKey: 'job-1', store, submit, acceptanceOf, now: NOW,
        });
        expect(calls).toEqual([d1, d2]);
        expect(result.decision.deployment.deploymentId).toBe(d2);
        // The second decision excludes the refused Deployment and is attempt 1.
        expect(chooser.requests.map((r) => [r.attempt, r.excludeDeploymentIds])).toEqual([
            [0, []],
            [1, [d1]],
        ]);
        expect(store.pins[1]!.expectedPrevious).toBe(store.pins[0]!.routing.routingDecisionId);
        expect(store.pins[1]!.routing.routingDecisionId).not.toBe(store.pins[0]!.routing.routingDecisionId);
        expect(store.outcomes.map((o) => o.acceptance)).toEqual(['not_accepted', 'accepted']);
        expect(store.routing).toMatchObject({ deploymentId: d2, attempt: 1, acceptance: 'accepted' });
    });

    it('never calls another Deployment after an ambiguous submit', async () => {
        const view = viewWith(3);
        const [d1] = view.deployments.map((d) => d.deploymentId);
        const store = new FakeStore();
        const { calls, submit } = submitter({ [d1!]: 'ambiguous' });
        await expect(
            submitPinned({ chooser: new FakeChooser(), view, idempotencyKey: 'job-1', store, submit, acceptanceOf }),
        ).rejects.toBeInstanceOf(Refused);
        expect(calls).toEqual([d1]);
        expect(store.routing).toMatchObject({ deploymentId: d1, acceptance: 'ambiguous' });

        // The next pickup stays pinned: same Deployment, no new decision.
        const chooser = new FakeChooser();
        const later = submitter({});
        await submitPinned({ chooser, view, idempotencyKey: 'job-1', store, submit: later.submit, acceptanceOf });
        expect(later.calls).toEqual([d1]);
        expect(chooser.requests).toEqual([]);
        expect(store.pins).toHaveLength(1);
    });

    it('a job pinned as accepted keeps its Deployment even when the chooser would now pick another', async () => {
        const view = viewWith(2);
        const [d1, d2] = view.deployments.map((d) => d.deploymentId);
        const first = new FakeStore();
        await submitPinned({
            chooser: new FakeChooser(), view, idempotencyKey: 'job-1', store: first,
            submit: submitter({}).submit, acceptanceOf,
        });
        // is no longer ready; the chooser would pick but the job is pinned.
        const later = { ...view, deployments: [{ ...view.deployments[0]!, status: 'updating' as const }, view.deployments[1]!] };
        const chooser = new FakeChooser();
        const { calls, submit } = submitter({ [d1!]: 'not_accepted' });
        await expect(
            submitPinned({ chooser, view: later, idempotencyKey: 'job-1', store: first, submit, acceptanceOf }),
        ).rejects.toBeInstanceOf(Refused);
        expect(calls).toEqual([d1]);
        expect(calls).not.toContain(d2);
        expect(chooser.requests).toEqual([]);
        expect(first.routing!.acceptance).toBe('accepted');
    });

    it('a pin restored in pending (worker died mid-submit) is retried on the same Deployment only', async () => {
        const view = viewWith(2);
        const [d1, d2] = view.deployments.map((d) => d.deploymentId);
        const pending: JobRouting = {
            deploymentId: d1!, locationId: 'home', driverId: 'sagemaker-async', driverVersion: '1.0.0',
            routingDecisionId: 'rd_earlier', installationId: view.model.installationId, attempt: 0,
            acceptance: 'pending', decidedAt: '2026-11-09T00:00:00.000Z',
        };
        const store = new FakeStore(pending);
        const { calls, submit } = submitter({ [d1!]: 'not_accepted' });
        await expect(
            submitPinned({ chooser: new FakeChooser(), view, idempotencyKey: 'job-1', store, submit, acceptanceOf }),
        ).rejects.toBeInstanceOf(Refused);
        expect(calls).toEqual([d1]);
        expect(calls).not.toContain(d2);
        // Left pending: its earlier outcome is unknown, so it is never rerouted.
        expect(store.routing).toEqual(pending);
    });

    it('a stored not_accepted decision is followed by a new decision on the next pickup', async () => {
        const view = viewWith(1);
        const refused: JobRouting = {
            deploymentId: view.deployments[0]!.deploymentId, locationId: 'home', driverId: 'sagemaker-async',
            driverVersion: '1.0.0', routingDecisionId: 'rd_first', installationId: view.model.installationId,
            attempt: 0, acceptance: 'not_accepted', decidedAt: '2026-11-09T00:00:00.000Z',
        };
        const store = new FakeStore(refused);
        const chooser = new FakeChooser();
        const result = await submitPinned({
            chooser, view, idempotencyKey: 'job-1', store, submit: submitter({}).submit, acceptanceOf,
        });
        expect(result.decision.attempt).toBe(1);
        expect(store.pins[0]!.expectedPrevious).toBe('rd_first');
        expect(store.routing).toMatchObject({ attempt: 1, acceptance: 'accepted' });
    });

    it('when every candidate refuses, the last refusal is thrown (so a throttle parks the job)', async () => {
        const view = viewWith(2);
        const [d1, d2] = view.deployments.map((d) => d.deploymentId);
        const store = new FakeStore();
        const { calls, submit } = submitter({ [d1!]: 'not_accepted', [d2!]: 'not_accepted' });
        await expect(
            submitPinned({ chooser: new FakeChooser(), view, idempotencyKey: 'job-1', store, submit, acceptanceOf }),
        ).rejects.toBeInstanceOf(Refused);
        expect(calls).toEqual([d1, d2]);
        expect(store.routing).toMatchObject({ deploymentId: d2, acceptance: 'not_accepted' });
    });

    it('no candidate at all is MODEL_UNAVAILABLE, and nothing is pinned', async () => {
        const view = viewWith(1);
        view.deployments[0]!.status = 'waiting_for_capacity';
        const store = new FakeStore();
        await expect(
            submitPinned({
                chooser: new FakeChooser(), view, idempotencyKey: 'job-1', store,
                submit: submitter({}).submit, acceptanceOf,
            }),
        ).rejects.toBeInstanceOf(ModelUnavailableError);
        expect(store.pins).toEqual([]);
    });

    it('follows a pin another worker won, instead of overwriting it', async () => {
        const view = viewWith(2);
        const [, d2] = view.deployments.map((d) => d.deploymentId);
        const theirs = decisionFor({ view, idempotencyKey: 'job-1', attempt: 0 }, view.deployments[1]!);
        const store = new FakeStore();
        // Their pin lands between our read and our write.
        const raced: RoutePinStore = {
            read: async () => null,
            pin: async (routing, previous) => {
                store.routing = {
                    deploymentId: d2!, locationId: 'loc-1', driverId: 'sagemaker-async', driverVersion: '1.0.0',
                    routingDecisionId: theirs.routingDecisionId, installationId: view.model.installationId,
                    attempt: 0, acceptance: 'pending', decidedAt: 'x',
                };
                return store.pin(routing, previous);
            },
            recordAcceptance: (id, a) => store.recordAcceptance(id, a),
        };
        const { calls, submit } = submitter({});
        await submitPinned({ chooser: new FakeChooser(), view, idempotencyKey: 'job-1', store: raced, submit, acceptanceOf });
        expect(calls).toEqual([d2]);
    });

    it('an accepted call never fails because recording its outcome did', async () => {
        const view = viewWith(1);
        const store = new FakeStore();
        store.failRecord = true;
        await expect(
            submitPinned({
                chooser: new FakeChooser(), view, idempotencyKey: 'job-1', store,
                submit: async () => 'handle', acceptanceOf,
            }),
        ).resolves.toMatchObject({ handle: 'handle' });
    });

    it('a not_accepted whose outcome cannot be recorded is not rerouted', async () => {
        const view = viewWith(2);
        const [d1] = view.deployments.map((d) => d.deploymentId);
        const store = new FakeStore();
        store.failRecord = true;
        const { calls, submit } = submitter({ [d1!]: 'not_accepted' });
        await expect(
            submitPinned({ chooser: new FakeChooser(), view, idempotencyKey: 'job-1', store, submit, acceptanceOf }),
        ).rejects.toBeInstanceOf(Refused);
        expect(calls).toEqual([d1]);
    });
});
