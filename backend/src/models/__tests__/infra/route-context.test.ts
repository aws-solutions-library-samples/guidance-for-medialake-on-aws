/**
 * The routing context: each location's status and jurisdictions from the
 * runtime table, and the tenant's location policy from its model policy.
 */

import { describe, expect, it } from 'vitest';
import type { ModelPolicy } from '../../domain/models.js';
import { routeContextFor } from '../../infra/route-context.js';
import { RuntimeDescriptorClient, type RuntimeTableReader } from '../../infra/runtime-descriptors.js';

type Item = Record<string, unknown>;

function reader(items: Item[]): RuntimeTableReader & { gets: number } {
    const r = {
        gets: 0,
        async getItem(pk: string, sk: string) {
            r.gets += 1;
            return items.find((i) => i.PK === pk && i.SK === sk);
        },
        async query({ values }: { values: Record<string, string> }) {
            return items.filter((i) => i.PK === values[':pk']);
        },
    };
    return r;
}

const ITEMS: Item[] = [
    { PK: 'LOCATION#home', SK: 'LOCATION', status: 'enabled', residency: { jurisdictions: ['EU'] } },
    { PK: 'LOCATIONS', SK: 'loc-a', location_id: 'loc-a' },
    { PK: 'LOCATIONS', SK: 'loc-gone', location_id: 'loc-gone' },
    { PK: 'LOCATION#loc-a', SK: 'LOCATION', status: 'degraded', residency: { jurisdictions: ['EU', 'DE'] } },
];

describe('RuntimeDescriptorClient.locations', () => {
    it('reads home and every listed location, skipping one with no record, and caches', async () => {
        const r = reader(ITEMS);
        const client = new RuntimeDescriptorClient(r, { now: () => 0 });
        const got = await client.locations();
        expect([...got.values()]).toEqual([
            { locationId: 'home', status: 'enabled', jurisdictions: ['EU'] },
            { locationId: 'loc-a', status: 'degraded', jurisdictions: ['EU', 'DE'] },
        ]);
        const gets = r.gets;
        await client.locations();
        expect(r.gets).toBe(gets); // cached
        client.invalidate();
        await client.locations();
        expect(r.gets).toBe(gets * 2);
    });
});

describe('routeContextFor', () => {
    const policy = (p: Partial<ModelPolicy>) => async () => ({ ...p }) as ModelPolicy;

    it('carries the tenant policy, home as the input location and the locations', async () => {
        const client = new RuntimeDescriptorClient(reader(ITEMS));
        const ctx = await routeContextFor('t-1', client, policy({ allowedJurisdictions: ['EU'] }));
        expect(ctx?.allowedJurisdictions).toEqual(['EU']);
        expect(ctx?.allowedLocations).toEqual([]);
        expect(ctx?.inputLocationId).toBe('home');
        expect(ctx?.locations?.get('loc-a')?.status).toBe('degraded');
    });

    it('a tenant with no policy is unrestricted; no runtime table means no context', async () => {
        const client = new RuntimeDescriptorClient(reader(ITEMS));
        const ctx = await routeContextFor('t-1', client, async () => null);
        expect([ctx?.allowedLocations, ctx?.allowedJurisdictions]).toEqual([[], []]);
        expect(await routeContextFor('t-1', null, async () => null)).toBeUndefined();
    });

    it('a policy that cannot be read fails the call rather than widening it', async () => {
        const client = new RuntimeDescriptorClient(reader(ITEMS));
        const failing = async () => {
            throw new Error('ProvisionedThroughputExceededException');
        };
        await expect(routeContextFor('t-1', client, failing)).rejects.toThrow('Provisioned');
    });
});
