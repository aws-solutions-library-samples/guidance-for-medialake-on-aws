/**
 * Images on the queued lifecycle: a fast provider image still completes in the same
 * invocation (inside the 60 s inline window); a slow one parks instead of holding the
 * worker; Bedrock / AI-SDK images stay synchronous.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const hfSubmit = vi.fn();
const hfCheck = vi.fn();
const falSubmit = vi.fn();
const falPoll = vi.fn();
const mint = vi.fn();
const store = vi.fn();
const syncGenerate = vi.fn();
const metaFetch = vi.fn();
const aiGenerateImage = vi.fn();

vi.mock('ai', async (orig) => ({
    ...(await orig<typeof import('ai')>()),
    generateImage: (...a: unknown[]) => aiGenerateImage(...a),
}));
vi.mock('../../domain/catalog-resolver.js', () => ({
    resolveModelReference: async (ref: Record<string, unknown>) => ({ ...ref, modelId: 'm' }),
}));
vi.mock('../../infra/catalog-repository.js', () => ({
    getProvider: async () => ({ credentialRef: 'int-1' }),
}));
vi.mock('../../infra/integration-client.js', () => ({
    resolveProviderCredentials: async () => ({ credentials: { apiKey: 'k' } }),
}));
vi.mock('../../infra/job-payload-store.js', () => ({
    storeMediaArtifact: (...a: unknown[]) => store(...a),
}));
vi.mock('../../infra/webhook-callbacks.js', () => ({
    mintJobCallback: (...a: unknown[]) => mint(...a),
}));
vi.mock('../../infra/higgsfield-media-adapter.js', async (orig) => ({
    ...(await orig<typeof import('../../infra/higgsfield-media-adapter.js')>()),
    submitHiggsfieldRequest: (...a: unknown[]) => hfSubmit(...a),
    checkHiggsfieldRequest: (...a: unknown[]) => hfCheck(...a),
}));
vi.mock('../../infra/fal-media-adapter.js', async (orig) => ({
    ...(await orig<typeof import('../../infra/fal-media-adapter.js')>()),
    submitFalMediaRequest: (...a: unknown[]) => falSubmit(...a),
    pollFalMediaRequest: (...a: unknown[]) => falPoll(...a),
    generateFalMedia: (...a: unknown[]) => syncGenerate(...a),
    fetchFalArtifact: async (url: string) =>
        url.startsWith('data:')
            ? (await orig<typeof import('../../infra/fal-media-adapter.js')>()).fetchFalArtifact(
                  url,
              )
            : { bytes: new Uint8Array([0x52, 0x49, 0x46, 0x46]), contentType: 'image/webp' },
}));

const { processImageGenerationStep } =
    await import('../../workers/async-job-worker/image-generator.js');
const { _setClock, _resetClock } = await import('../../workers/async-job-worker/queued-media.js');
const metaAdapter = await import('../../infra/meta-image-adapter.js');

const RESULT = {
    kind: 'image',
    items: [
        {
            url: 'https://cdn/x.webp',
            contentType: 'image/webp',
            width: 1024,
            height: 1024,
            durationSeconds: null,
            sizeBytes: null,
        },
    ],
    metadata: {},
};
const payload = (provider: string) =>
    ({
        tenantId: 't-1',
        jobId: 'job-1',
        userId: 'u-1',
        provider,
        providerModelId:
            provider === 'fal'
                ? 'fal-ai/flux/dev'
                : provider === 'meta'
                  ? 'muse-image-1.0'
                  : 'higgsfield-ai/soul/v2/standard',
        logicalModelId: 'm',
        region: 'us-east-1',
        invocationType: 'image_generation',
        requestPayload: { prompt: 'a fox' },
    }) as never;
const ctx = () => ({ providerInvocations: [], pollAttempts: 0, remainingMs: 15 * 60_000 });

let now = 0;
beforeEach(() => {
    for (const f of [hfSubmit, hfCheck, falSubmit, falPoll, mint, store, syncGenerate])
        f.mockReset();
    now = 1_000_000;
    _setClock(
        async (ms) => {
            now += ms;
        },
        () => now,
    );
    store.mockResolvedValue({ bucket: 'b', key: 'tenants/t-1/jobs/job-1/media/image-0.webp' });
    mint.mockResolvedValue('https://hooks.example.com/hooks/whk_a');
});
afterEach(() => {
    _resetClock();
    metaAdapter._resetFetchFn();
});

describe('processImageGenerationStep', () => {
    it('a fast fal image completes in the same pickup and is stored as .webp', async () => {
        falSubmit.mockResolvedValue({
            requestId: 'r',
            statusUrl: 'https://queue.fal.run/s',
            responseUrl: 'https://queue.fal.run/r',
        });
        falPoll
            .mockResolvedValueOnce({ state: 'pending', queueStatus: 'IN_PROGRESS' })
            .mockResolvedValueOnce({ state: 'done', result: RESULT });
        const out = await processImageGenerationStep(payload('fal'), ctx());
        expect(out.outcome).toBe('done');
        expect(syncGenerate).not.toHaveBeenCalled();
        expect(store.mock.calls[0][2]).toBe('image-0.webp');
    });

    it('a slow Higgsfield image parks with a URL-only callback instead of holding the worker', async () => {
        hfSubmit.mockResolvedValue({
            requestId: 'r-1',
            statusUrl: 'https://api.higgsfield.ai/requests/r-1/status',
            cancelUrl: null,
            trustedOrigin: 'https://api.higgsfield.ai',
        });
        hfCheck.mockResolvedValue({ state: 'pending', status: 'in_progress' });
        const out = await processImageGenerationStep(payload('higgsfield'), ctx());
        expect(out.outcome).toBe('pending');
        expect(mint).toHaveBeenCalledWith(expect.objectContaining({ provider: 'higgsfield' }));
        expect(hfSubmit.mock.calls[0][2]).toMatchObject({
            idempotencyKey: 'job-1-0',
            webhookUrl: 'https://hooks.example.com/hooks/whk_a',
        });
        // Waited no more than the 60 s image window.
        expect(now - 1_000_000).toBeLessThanOrEqual(61_000);
    });

    it('a Muse Image job completes inline via background Responses and is stored from the inline bytes', async () => {
        const PNG = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]).toString(
            'base64',
        );
        let reads = 0;
        metaAdapter._setFetchFn((async (url: string, init?: RequestInit) => {
            metaFetch(String(url), init);
            if (init?.method === 'POST')
                return new Response(JSON.stringify({ id: 'resp_1', status: 'queued' }));
            reads += 1;
            return new Response(
                JSON.stringify(
                    reads < 2
                        ? { id: 'resp_1', status: 'in_progress' }
                        : {
                              id: 'resp_1',
                              status: 'completed',
                              output: [{ type: 'image_generation_call', result: PNG }],
                          },
                ),
            );
        }) as typeof fetch);
        const out = await processImageGenerationStep(payload('meta'), ctx());
        expect(out.outcome).toBe('done');
        // No webhook exists for Meta.
        expect(mint).not.toHaveBeenCalled();
        const submit = JSON.parse(String(metaFetch.mock.calls[0][1].body));
        expect(submit.tools[0]).toMatchObject({
            enable_web_search: false,
            enable_image_search: false,
            enable_shell: false,
        });
        if (out.outcome === 'done') {
            expect(out.generated.mediaOutputs[0].providerUrl).toBeUndefined();
            expect(out.generated.mediaOutputs[0].contentType).toBe('image/png');
        }
    });

    it('a synchronous provider (Bedrock) refused for rate parks instead of failing', async () => {
        aiGenerateImage.mockRejectedValue(
            Object.assign(new Error('Too many requests'), {
                name: 'AI_APICallError',
                statusCode: 429,
            }),
        );
        const bedrock = {
            ...(payload('fal') as object),
            provider: 'bedrock',
            providerModelId: 'amazon.nova-canvas-v1:0',
        };
        const out = await processImageGenerationStep(bedrock as never, ctx());
        expect(out).toMatchObject({ outcome: 'pending', providerInvocations: [] });
        expect(store).not.toHaveBeenCalled();
    });

    it('a synchronous provider failure that is not a rate refusal still fails the job', async () => {
        aiGenerateImage.mockRejectedValue(
            Object.assign(new Error('bad request'), { name: 'AI_APICallError', statusCode: 400 }),
        );
        const bedrock = {
            ...(payload('fal') as object),
            provider: 'bedrock',
            providerModelId: 'amazon.nova-canvas-v1:0',
        };
        await expect(processImageGenerationStep(bedrock as never, ctx())).rejects.toThrow();
    });
});
