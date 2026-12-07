/**
 * A voiceprint job with many regions is split into concurrent WeSpeaker calls.
 *
 * Found on a test deployment: a live window's `audio-embed` job (15-40 turns) took 10-19 s of the
 * window run's critical path because the image embeds region after region in one call.
 */

import { afterEach, describe, expect, it, vi } from 'vitest';

import {
    embedMaxShards,
    embedShardMinRegions,
    shardEmbedRegions,
} from '../../workers/async-job-worker/internal-inference-processor.js';

const region = (id: string, start: number, end: number) => ({ id, spans: [[start, end]] as [number, number][] });

describe('shardEmbedRegions', () => {
    it('keeps every region whole, once, and balances the audio seconds', () => {
        const regions = [region('a', 0, 40), region('b', 40, 50), region('c', 50, 60), region('d', 60, 100)];
        const shards = shardEmbedRegions(regions, 2);

        expect(shards.flat().sort()).toEqual([0, 1, 2, 3]);
        // 40+10 and 40+10 seconds; each shard keeps the request order.
        expect(shards).toEqual([
            [0, 1],
            [2, 3],
        ]);
    });

    it('never makes more shards than regions', () => {
        expect(shardEmbedRegions([region('a', 0, 1)], 4)).toEqual([[0]]);
    });

    it('reads the environment knobs with safe defaults', () => {
        expect(embedShardMinRegions({})).toBe(8);
        expect(embedShardMinRegions({ EMBED_SHARD_MIN_REGIONS: '12' })).toBe(12);
        expect(embedShardMinRegions({ EMBED_SHARD_MIN_REGIONS: 'x' })).toBe(8);
        expect(embedMaxShards({})).toBe(4);
        expect(embedMaxShards({ EMBED_MAX_SHARDS: '2' })).toBe(2);
        expect(embedMaxShards({ EMBED_MAX_SHARDS: '0' })).toBe(4);
    });
});

describe('the audio-embed processor', () => {
    afterEach(() => {
        vi.doUnmock('../../infra/internal-lambda.js');
        vi.doUnmock('../../workers/async-job-worker/price-job.js');
        delete process.env.EMBED_SHARD_MIN_REGIONS;
        delete process.env.EMBED_MAX_SHARDS;
    });

    const payloadWith = (input: Record<string, unknown>) => ({
        jobId: 'job-1',
        tenantId: 't-1',
        userId: 'u-1',
        logicalModelId: 'voice',
        aliasId: 'voice',
        routeIndex: null,
        provider: 'internal',
        providerModelId: 'wespeaker-voxceleb-resnet34-lm-onnx',
        region: 'us-east-1',
        invocationType: 'audio_embedding' as const,
        requestPayload: { request: { input } },
    });

    async function load(invoke: ReturnType<typeof vi.fn>, priceJob = vi.fn().mockResolvedValue({})) {
        vi.doMock('../../infra/internal-lambda.js', async (importOriginal) => ({
            ...(await importOriginal<typeof import('../../infra/internal-lambda.js')>()),
            invokeInternalFunctionMeasured: invoke,
        }));
        vi.doMock('../../workers/async-job-worker/price-job.js', () => ({ priceJob }));
        vi.resetModules();
        return (await import('../../workers/async-job-worker/internal-inference-processor.js'))
            .internalInferenceProcessor;
    }

    const echo = vi.fn(async (_key: string, req: { regions: Array<{ id: string }> }) => ({
        payload: {
            task: 'embedding',
            items: req.regions.map((r) => ({ id: r.id, embedding: [1], retainedSec: 1 })),
        },
        billedSeconds: 2,
    }));

    it('shards a large job and returns the items in the request order', async () => {
        echo.mockClear();
        const regions = Array.from({ length: 16 }, (_, i) => region(`r${i}`, i * 10, i * 10 + 1 + (i % 3)));
        const priceJob = vi.fn().mockResolvedValue({});
        const processor = await load(echo, priceJob);

        const out = await processor('audio-embed').run(
            payloadWith({ audioUri: 's3://b/a.wav', regions }) as never,
        );

        expect(echo).toHaveBeenCalledTimes(4);
        const result = out.outcome === 'done' ? (out.result as { items: Array<{ id: string }> }) : null;
        expect(result?.items.map((i) => i.id)).toEqual(regions.map((r) => r.id));
        expect(priceJob).toHaveBeenCalledWith(expect.anything(), { computeSeconds: 8, requests: 4 }, {
            expected: ['computeSeconds'],
        });
    });

    it('stays one call, unchanged, below the threshold', async () => {
        const invoke = vi.fn().mockResolvedValue({ payload: { task: 'embedding', items: [] }, billedSeconds: 1 });
        const processor = await load(invoke);
        const input = { audioUri: 's3://b/a.wav', regions: [region('a', 0, 2), region('b', 2, 4)] };

        await processor('audio-embed').run(payloadWith(input) as never);

        expect(invoke).toHaveBeenCalledTimes(1);
        expect(invoke.mock.calls[0][1]).toEqual(input);
    });

    it('refuses to join a shard that returned the wrong number of items', async () => {
        const invoke = vi.fn().mockResolvedValue({ payload: { items: [] }, billedSeconds: 1 });
        const processor = await load(invoke);
        const input = { audioUri: 's3://b/a.wav', regions: Array.from({ length: 8 }, (_, i) => region(`r${i}`, i, i + 1)) };

        await expect(processor('audio-embed').run(payloadWith(input) as never)).rejects.toThrow(/misaligned/);
    });

    it('declares the cost unmeasured when any shard returned no REPORT line', async () => {
        let call = 0;
        const invoke = vi.fn(async (_key: string, req: { regions: Array<{ id: string }> }) => {
            call += 1;
            return {
                payload: { items: req.regions.map((r) => ({ id: r.id })) },
                ...(call === 1 ? { billedSeconds: 5 } : {}),
            };
        });
        const priceJob = vi.fn().mockResolvedValue({});
        const processor = await load(invoke, priceJob);
        const regions = Array.from({ length: 8 }, (_, i) => region(`r${i}`, i, i + 1));

        await processor('audio-embed').run(payloadWith({ audioUri: 's3://b/a.wav', regions }) as never);

        expect(invoke).toHaveBeenCalledTimes(2);

        expect(priceJob).toHaveBeenCalledWith(expect.anything(), {}, { expected: ['computeSeconds'] });
    });
});
