/**
 * Unit tests for workers/catalog-sync/sync-twelvelabs.ts.
 *
 * TwelveLabs is the one provider with a static catalog, so the properties worth
 * pinning are the ones a static list can get wrong: that the key is still
 * verified live, that a verification failure does NOT reconcile the catalog to
 * empty, and that embedding models never appear where a `video-analyze`
 * invocation could pick one.
 *
 */

import { describe, it, expect, afterEach, vi } from 'vitest';
import {
    syncTwelveLabsModels,
    _resetFetchFn,
    _setFetchFn,
} from '../../workers/catalog-sync/sync-twelvelabs.js';

/** Install a fetch that records its calls and answers with `status`. */
function stubFetch(status = 200, body = '') {
    const calls: { url: string; init: RequestInit }[] = [];
    const fn = vi.fn(async (url: unknown, init: unknown) => {
        calls.push({ url: String(url), init: (init ?? {}) as RequestInit });
        return {
            ok: status >= 200 && status < 300,
            status,
            text: async () => body,
        } as unknown as Response;
    });
    _setFetchFn(fn as unknown as typeof globalThis.fetch);
    return { calls, fn };
}

afterEach(() => {
    _resetFetchFn();
    vi.restoreAllMocks();
});

describe('syncTwelveLabsModels', () => {
    it('verifies the key against the live API before returning a catalog', async () => {
        // A catalog entry that cannot be invoked is worse than no entry: the model
        // picker would offer it and every invocation would 401.
        const { calls } = stubFetch();
        await syncTwelveLabsModels('t-1', 'tl-key');

        expect(calls).toHaveLength(1);
        expect(calls[0].url).toBe('https://api.twelvelabs.io/v1.3/indexes?page_limit=1');
        expect(calls[0].init.method).toBe('GET');
        // A bare key, not a bearer token.
        expect((calls[0].init.headers as Record<string, string>)['x-api-key']).toBe('tl-key');
    });

    it('throws on a failed verification rather than returning an empty catalog', async () => {
        // Returning `[]` would make the next reconcile delete every TwelveLabs
        // model over what is really a credential problem.
        stubFetch(401, '{"message":"invalid api key"}');
        await expect(syncTwelveLabsModels('t-1', 'bad')).rejects.toThrow(
            /TwelveLabs API returned 401/,
        );
    });

    it('includes the provider detail in the error', async () => {
        stubFetch(403, 'forbidden for this key');
        await expect(syncTwelveLabsModels('t-1', 'k')).rejects.toThrow(/forbidden for this key/);
    });

    it('survives an unreadable error body', async () => {
        _setFetchFn((async () =>
            ({
                ok: false,
                status: 502,
                text: async () => {
                    throw new Error('stream closed');
                },
            }) as unknown as Response) as unknown as typeof globalThis.fetch);

        await expect(syncTwelveLabsModels('t-1', 'k')).rejects.toThrow(/returned 502/);
    });

    it('returns the Pegasus generations and Marengo 3.5, tagged to the tenant', async () => {
        stubFetch();
        const models = await syncTwelveLabsModels('t-1', 'k');

        expect(models.map((m) => m.providerModelId).sort()).toEqual([
            'marengo3.5',
            'pegasus1.2',
            'pegasus1.5',
        ]);
        expect(models.every((m) => m.tenantId === 't-1')).toBe(true);
        expect(models.every((m) => m.providerId === 'twelvelabs')).toBe(true);
    });

    it('lists Marengo as an EMBEDDING model, so it can never be offered for video-analyze', async () => {
        // Capabilities derive from the output modality: `embedding` out derives
        // `embed`, never `video-analyze`, so a picker filtering on capability keeps
        // Marengo out of analysis nodes and Pegasus out of embed nodes.
        stubFetch();
        const models = await syncTwelveLabsModels('t-1', 'k');
        const marengo = models.find((m) => m.providerModelId === 'marengo3.5')!;
        expect(marengo.outputModalities).toEqual(['embedding']);
        expect([...marengo.inputModalities].sort()).toEqual(['audio', 'image', 'text', 'video']);
        for (const pegasus of models.filter((m) => m.providerModelId.startsWith('pegasus'))) {
            expect(pegasus.outputModalities).toEqual(['text']);
        }
    });

    it('records each model embedding space as its family', async () => {
        // Marengo 3.5 and Bedrock Marengo 3.0 are both 512-d and NOT compatible;
        // the family is what lets an index or a search channel refuse to mix them.
        stubFetch();
        const models = await syncTwelveLabsModels('t-1', 'k');
        const byId = Object.fromEntries(models.map((m) => [m.providerModelId, m]));
        expect(byId['marengo3.5'].metadata?.family).toBe('marengo-3.5');
        expect(byId['pegasus1.5'].metadata).toMatchObject({
            family: 'pegasus-1.5',
            maxInputTokens: 261_120,
        });
    });

    it('does not list Pegasus 1.6 until the account can invoke it', async () => {
        stubFetch();
        const models = await syncTwelveLabsModels('t-1', 'k');
        expect(models.some((m) => m.providerModelId === 'pegasus1.6')).toBe(false);
    });

    it('marks a superseded generation deprecated instead of dropping it', async () => {
        // A prompt already pinned to pegasus1.2 must keep resolving; deprecation
        // is what steers new selections without breaking existing ones.
        stubFetch();
        const models = await syncTwelveLabsModels('t-1', 'k');
        const byId = Object.fromEntries(models.map((m) => [m.providerModelId, m]));
        expect(byId['pegasus1.5'].status).toBe('active');
        expect(byId['pegasus1.2'].status).toBe('deprecated');
    });

    it('declares the modalities the destination profile derives capabilities from', async () => {
        stubFetch();
        const [pegasus] = await syncTwelveLabsModels('t-1', 'k');

        // `buildDestinationProfile` reads these to decide multimodality, so an
        // omission here would make a vision prompt fail the capability gate.
        expect([...pegasus.inputModalities].sort()).toEqual(['image', 'text', 'video']);
        expect(pegasus.outputModalities).toEqual(['text']);
        expect(pegasus.responseStreamingSupported).toBe(false);
    });

    it('stamps a sync timestamp so a stale entry is detectable', async () => {
        stubFetch();
        const [pegasus] = await syncTwelveLabsModels('t-1', 'k');
        expect(Date.parse(pegasus.lastSyncedAt)).not.toBeNaN();
    });
});
