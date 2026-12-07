/**
 * Hugging Face catalog sync.
 * Runs against `fixtures/huggingface/hub-models.json`, recorded Hub answers only.
 */
import { readFileSync } from 'node:fs';
import { describe, expect, it, vi } from 'vitest';
import type { Provider, ProviderModel } from '../../domain/models.js';
import { fetchHubModel, rowId, syncHuggingFaceModels, type HubFetch } from '../../workers/catalog-sync/sync-huggingface.js';
import { assertRemovalWithinBounds, CatalogRemovalGuardError } from '../../workers/catalog-sync/index.js';

vi.mock('../../infra/catalog-repository.js', () => ({}));
vi.mock('../../infra/event-publisher.js', () => ({ publishEvent: vi.fn(), publishEvents: vi.fn() }));
vi.mock('../../infra/integration-client.js', () => ({ resolveProviderCredentials: vi.fn() }));

const recorded = JSON.parse(
    readFileSync(new URL('../fixtures/huggingface/hub-models.json', import.meta.url), 'utf8'),
).models as Record<string, unknown>;

const fromFixture: HubFetch = async (repo) => (recorded[repo] as never) ?? null;

function provider(huggingface: Partial<NonNullable<Provider['config']['huggingface']>>): Provider {
    return {
        providerId: 'huggingface',
        tenantId: 't1',
        displayName: 'Hugging Face',
        type: 'huggingface',
        status: 'active',
        credentialRef: 'integration/hf',
        config: {
            autoSyncModels: true,
            huggingface: { allowedDownstream: [], allowedModels: [], billingMode: 'personal', ...huggingface },
        },
        healthBand: 'unknown',
        lastHealthCheck: null,
        lastSyncedAt: null,
        modelCount: 0,
        autoPopulated: false,
        createdBy: 'admin',
        createdAt: '2026-11-10T00:00:00.000Z',
        updatedAt: '2026-11-10T00:00:00.000Z',
        version: 1,
    };
}

function stored(id: string, status: ProviderModel['status'] = 'active'): ProviderModel {
    return { providerModelId: id, status } as ProviderModel;
}

const now = new Date('2026-11-10T12:00:00Z');

describe('syncHuggingFaceModels', () => {
    it('discovers nothing while no downstream is allowed', async () => {
        const fetchModel = vi.fn(fromFixture);
        const out = await syncHuggingFaceModels(provider({}), [], { fetchModel, now });
        expect(out.models).toEqual([]);
        expect(fetchModel).not.toHaveBeenCalled();
    });

    it('writes one row per (model, allowed downstream) with a live mapping', async () => {
        const out = await syncHuggingFaceModels(provider({ allowedDownstream: ['fal-ai', 'deepinfra'] }), [], {
            fetchModel: fromFixture,
            now,
        });
        const ids = out.models.map((m) => m.providerModelId).sort();
        // Every reviewed model is on fal-ai; deepinfra is live only for whisper and
        // chatterbox (its Kokoro and FLUX mappings are `error`).
        expect(ids).toContain(rowId('black-forest-labs/FLUX.1-schnell', 'fal-ai'));
        expect(ids).toContain(rowId('openai/whisper-large-v3', 'deepinfra'));
        expect(ids).toContain(rowId('ResembleAI/chatterbox', 'deepinfra'));
        expect(ids).not.toContain(rowId('hexgrad/Kokoro-82M', 'deepinfra'));
        expect(ids).not.toContain(rowId('black-forest-labs/FLUX.1-schnell', 'deepinfra'));
        expect(ids.filter((i) => i.endsWith(':fal-ai'))).toHaveLength(9);
        expect(ids).toHaveLength(11);
    });

    it('stores the mapping for invocation and pins the downstream', async () => {
        const out = await syncHuggingFaceModels(provider({ allowedDownstream: ['fal-ai'] }), [], {
            fetchModel: fromFixture,
            now,
        });
        const flux = out.models.find((m) => m.providerModelId === 'black-forest-labs/FLUX.1-schnell:fal-ai')!;
        expect(flux).toMatchObject({
            providerId: 'huggingface',
            inputModalities: ['text'],
            outputModalities: ['image'],
            status: 'active',
            trainsOnInput: false,
            huggingface: {
                repo: 'black-forest-labs/FLUX.1-schnell',
                downstream: 'fal-ai',
                mappedId: 'fal-ai/flux/schnell',
                task: 'text-to-image',
                trust: 'reviewed',
                license: 'Apache-2.0',
            },
        });
        expect(flux.pricing).toBeUndefined(); // unpriced
        for (const m of out.models) {
            expect(m.providerModelId).not.toMatch(/:(auto|fastest|cheapest|preferred)$/);
            expect(m.huggingface!.downstream).not.toMatch(/^(auto|fastest|cheapest|preferred)$/);
        }
    });

    it('marks a downstream with unknown posture as may-train', async () => {
        const out = await syncHuggingFaceModels(provider({ allowedDownstream: ['wavespeed'] }), [], {
            fetchModel: fromFixture,
            now,
        });
        expect(out.models.length).toBeGreaterThan(0);
        expect(out.models.every((m) => m.trainsOnInput === true)).toBe(true);
    });

    it('skips adapter (LoRA) mappings and marks admin additions unreviewed', async () => {
        const out = await syncHuggingFaceModels(
            provider({
                allowedDownstream: ['wavespeed'],
                allowedModels: ['larryvrh/MiniMax-H3-Turbo-Lora', 'some-org/not-on-the-hub'],
            }),
            [],
            { fetchModel: fromFixture, now },
        );
        expect(out.models.find((m) => m.huggingface!.repo === 'larryvrh/MiniMax-H3-Turbo-Lora')).toBeUndefined();
        expect(out.unreadable).toEqual(['some-org/not-on-the-hub']);
    });

    it('marks an allowed model not on the shipped list unreviewed', async () => {
        const out = await syncHuggingFaceModels(
            provider({ allowedDownstream: ['fal-ai'], allowedModels: ['openai/whisper-large-v3'] }),
            [],
            { fetchModel: fromFixture, now },
        );
        // Already on the shipped list: keeps its reviewed trust.
        expect(out.models.find((m) => m.huggingface!.repo === 'openai/whisper-large-v3')!.huggingface!.trust).toBe(
            'reviewed',
        );
        const unlisted: HubFetch = async (repo) =>
            repo === 'acme/new-model'
                ? ({
                      id: 'acme/new-model',
                      pipeline_tag: 'text-to-image',
                      cardData: { license: 'other', license_name: 'acme-license' },
                      inferenceProviderMapping: { 'fal-ai': { status: 'live', providerId: 'fal-ai/acme', task: 'text-to-image' } },
                  } as never)
                : fromFixture(repo);
        const more = await syncHuggingFaceModels(
            provider({ allowedDownstream: ['fal-ai'], allowedModels: ['acme/new-model'] }),
            [],
            { fetchModel: unlisted, now },
        );
        expect(more.models.find((m) => m.huggingface!.repo === 'acme/new-model')!.huggingface).toMatchObject({
            trust: 'unreviewed',
            license: 'other:acme-license',
        });
    });

    it('classifies rows that left the allowlist so they bypass the removal guard', async () => {
        const existing = [
            stored('black-forest-labs/FLUX.1-schnell:fal-ai'),
            stored('black-forest-labs/FLUX.1-schnell:wavespeed'),
            stored('acme/dropped:fal-ai'),
            stored('old/removed:fal-ai', 'removed'),
        ];
        const out = await syncHuggingFaceModels(provider({ allowedDownstream: ['fal-ai'] }), existing, {
            fetchModel: fromFixture,
            now,
        });
        expect([...out.allowlistRemoved].sort()).toEqual([
            'acme/dropped:fal-ai',
            'black-forest-labs/FLUX.1-schnell:wavespeed',
        ]);
    });

    it('lets an emptied allowlist remove every row, but guards a broken listing', async () => {
        const many = Array.from({ length: 12 }, (_, i) => stored(`org/m${i}:fal-ai`));
        // The administrator removed fal-ai: every row is an allowlist removal.
        const emptied = await syncHuggingFaceModels(provider({ allowedDownstream: [] }), many, {
            fetchModel: fromFixture,
            now,
        });
        const guarded = many.filter((m) => !emptied.allowlistRemoved.has(m.providerModelId));
        expect(() => assertRemovalWithinBounds('huggingface', guarded, emptied.models)).not.toThrow();
        // The same rows vanishing from the Hub listing are guarded.
        expect(() => assertRemovalWithinBounds('huggingface', many, [])).toThrow(CatalogRemovalGuardError);
    });

    it('fails the whole sync on a transient Hub error rather than removing rows', async () => {
        const failing: HubFetch = async () => {
            throw new Error('503');
        };
        await expect(
            syncHuggingFaceModels(provider({ allowedDownstream: ['fal-ai'] }), [], { fetchModel: failing, now }),
        ).rejects.toThrow(/Hub read failed/);
    });
});


describe('fetchHubModel', () => {
    it('reads one model anonymously, without redirects, with each path segment encoded', async () => {
        const fetchSpy = vi.fn().mockResolvedValue(
            new Response(JSON.stringify({ id: 'Qwen/Qwen-Image' }), { status: 200 }),
        );
        vi.stubGlobal('fetch', fetchSpy);
        try {
            await fetchHubModel('Qwen/Qwen-Image');
            const [url, init] = fetchSpy.mock.calls[0];
            expect(url).toMatch(/^https:\/\/huggingface\.co\/api\/models\/Qwen\/Qwen-Image\?/);
            expect(init).toMatchObject({ redirect: 'error' });
            expect(JSON.stringify(init)).not.toMatch(/Authorization/i);
        } finally {
            vi.unstubAllGlobals();
        }
    });

    it('reads a 401 or 404 as not served, and refuses an answer for another repository', async () => {
        vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{}', { status: 401 })));
        await expect(fetchHubModel('a/b')).resolves.toBeNull();
        vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ id: 'x/y' }), { status: 200 })));
        await expect(fetchHubModel('a/b')).rejects.toThrow(/asked for 'a\/b'/);
        vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{}', { status: 500 })));
        await expect(fetchHubModel('a/b')).rejects.toThrow(/500/);
        vi.unstubAllGlobals();
    });
});
