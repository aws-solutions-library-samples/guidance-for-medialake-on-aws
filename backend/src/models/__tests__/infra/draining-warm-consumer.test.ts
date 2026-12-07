/**
 * Draining with a warm cached consumer.
 *
 * The worker sets a Deployment `draining` before anything else, and only deletes it
 * after the routing TTL (60 s) plus the in-flight bound
 * (`backend/tests/models/runtime/workers/test_deploy_model_sagemaker.py::
 * test_uninstall_waits_the_routing_ttl_and_the_in_flight_bound_before_any_delete`).
 * This test is the consumer half of that contract: a Models Service instance that read
 * the `ready` descriptor just before the flip keeps routing to it for less than 60 s —
 * while the endpoint still exists — and stops as soon as its cache expires.
 */
import { describe, expect, it } from 'vitest';
import { SingleHomeRouteChooser } from '../../application/route-chooser.js';
import { ModelUnavailableError } from '../../domain/model-unavailable.js';
import {
    MAX_DESCRIPTOR_CACHE_TTL_MS,
    RuntimeDescriptorClient,
} from '../../infra/runtime-descriptors.js';
import { deploymentItem, fixtureReader, loadFixture } from './runtime-fixture.js';

describe('a warm cached consumer during draining', () => {
    it('routes from its cached ready descriptor for under 60 s, then refuses', async () => {
        const fx = loadFixture();
        const reader = fixtureReader(fx);
        let now = 5_000_000;
        const client = new RuntimeDescriptorClient(reader, { now: () => now });
        const chooser = new SingleHomeRouteChooser();

        // Warm: the consumer reads the ready Deployment.
        const warm = await client.byProviderModelId(fx.providerModelId);
        expect(chooser.choose({ view: warm!, idempotencyKey: 'job-1', attempt: 0 }).deployment.status).toBe(
            'ready',
        );

        // The worker flips the Deployment to draining (it has not deleted anything yet).
        deploymentItem(fx).status = 'draining';

        // Inside the cache window the consumer still sees `ready` and routes; the
        // endpoint is still there, because deletion waits at least this long.
        now += MAX_DESCRIPTOR_CACHE_TTL_MS - 1;
        const cached = await client.byProviderModelId(fx.providerModelId);
        expect(chooser.choose({ view: cached!, idempotencyKey: 'job-2', attempt: 0 }).deployment.status).toBe(
            'ready',
        );

        // At the TTL the cache refreshes and the draining Deployment is no candidate.
        now += 1;
        const fresh = await client.byProviderModelId(fx.providerModelId);
        expect(fresh!.deployments[0]!.status).toBe('draining');
        let refused: unknown;
        try {
            chooser.choose({ view: fresh!, idempotencyKey: 'job-3', attempt: 0 });
        } catch (err) {
            refused = err;
        }
        expect(refused).toBeInstanceOf(ModelUnavailableError);
        expect(String((refused as Error).message)).toContain('draining');
    });

    it('never caches longer than the 60 s window the drain relies on', () => {
        const fx = loadFixture();
        const client = new RuntimeDescriptorClient(fixtureReader(fx), { ttlMs: 10 * 60_000 });
        // The clamp is what lets the worker's fixed 60 s wait be enough.
        expect((client as unknown as { ttlMs: number }).ttlMs).toBe(MAX_DESCRIPTOR_CACHE_TTL_MS);
    });
});
