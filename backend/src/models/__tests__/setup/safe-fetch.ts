/**
 * Test-wide hooks for `infra/safe-fetch.ts`.
 *
 * Production pins every untrusted fetch to a DNS-validated address over
 * `node:https`. Unit tests must not resolve DNS or open sockets, and many of them
 * stub `globalThis.fetch` or inject a fetch double into an adapter. So, for tests:
 *
 *   - the transport is the CURRENT `globalThis.fetch` (stubs keep working);
 *   - the resolver answers every hostname with a public address (`93.184.216.34`),
 *     and any name listed in `TEST_DNS` with its listed answers,
 *     so a test can make a public-looking name resolve to a private address.
 *
 * Tests that exercise the real transport or resolver reset these themselves.
 */
import { _setSafeFetchTestHooks } from '../../infra/safe-fetch.js';

export const TEST_PUBLIC_ADDRESS = '93.184.216.34';

/** Hostname → answers, for tests that need a specific DNS result. */
export const TEST_DNS = new Map<string, { address: string; family: number }[]>();

/** Hostnames whose lookup never answers, for deadline tests. */
export const TEST_DNS_STALL = new Set<string>();

_setSafeFetchTestHooks({
    transport: 'global',
    resolve: (hostname) =>
        TEST_DNS_STALL.has(hostname.toLowerCase())
            ? new Promise(() => undefined)
            : Promise.resolve(
                  TEST_DNS.get(hostname.toLowerCase()) ?? [{ address: TEST_PUBLIC_ADDRESS, family: 4 }],
              ),
});
