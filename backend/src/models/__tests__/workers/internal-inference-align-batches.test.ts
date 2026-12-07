/**
 * A long alignment is split into parallel calls that each fit the model function's timeout.
 *
 * Found on a dev environment: live sets whose transcripts were planned into 85-121 spans died with
 * MODEL_TIMEOUT at the function's 900 s ceiling, while every alignment of up to 80 spans
 * finished (the slowest at 829 s). The image aligns span after span in one invocation, so the
 * only lever is how many spans one invocation is handed.
 */

import { afterEach, describe, expect, it, vi } from 'vitest';

import {
    alignBatchAudioSeconds,
    batchAlignSpans,
} from '../../workers/async-job-worker/internal-inference-processor.js';

const span = (start: number, end: number, transcript = `words ${start}`) => ({ start, end, transcript });

describe('batchAlignSpans', () => {
    it('keeps every span, in order, in contiguous batches under the budget', () => {
        const spans = Array.from({ length: 10 }, (_, i) => span(i * 60, i * 60 + 60));
        const batches = batchAlignSpans(spans, 180);

        expect(batches.map((b) => b.length)).toEqual([3, 3, 3, 1]);
        expect(batches.flat()).toEqual(spans);
    });

    it('gives a span longer than the budget a batch of its own instead of dropping it', () => {
        const spans = [span(0, 60), span(60, 400), span(400, 460)];
        expect(batchAlignSpans(spans, 120).map((b) => b.length)).toEqual([1, 1, 1]);
    });

    it('defaults the budget to 1200 s and lets the environment lower it', () => {
        expect(alignBatchAudioSeconds({})).toBe(1200);
        expect(alignBatchAudioSeconds({ ALIGN_BATCH_AUDIO_SECONDS: '600' })).toBe(600);
        expect(alignBatchAudioSeconds({ ALIGN_BATCH_AUDIO_SECONDS: 'x' })).toBe(1200);
    });
});

describe('the audio-align processor', () => {
    afterEach(() => {
        vi.doUnmock('../../infra/internal-lambda.js');
        vi.doUnmock('../../workers/async-job-worker/price-job.js');
        delete process.env.ALIGN_BATCH_AUDIO_SECONDS;
    });

    const payloadWith = (input: Record<string, unknown>) => ({
        jobId: 'job-1',
        tenantId: 't-1',
        userId: 'u-1',
        logicalModelId: 'align',
        aliasId: 'align',
        routeIndex: null,
        provider: 'internal',
        providerModelId: 'wav2vec2-align-en-onnx',
        region: 'us-east-1',
        invocationType: 'audio_alignment' as const,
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

    it('splits a long set into parallel calls and joins the words in time order', async () => {
        process.env.ALIGN_BATCH_AUDIO_SECONDS = '120';
        const spans = [span(0, 60, 'a b'), span(60, 120, 'c'), span(120, 180, 'd'), span(180, 240, 'e')];
        const invoke = vi.fn(async (_key: string, req: { transcriptSpans: Array<{ start: number; transcript: string }> }) => ({
            payload: {
                task: 'alignment',
                numSpans: req.transcriptSpans.length,
                words: req.transcriptSpans.map((s) => ({ word: s.transcript, start: s.start, end: s.start + 1 })),
            },
            billedSeconds: 10,
        }));
        const priceJob = vi.fn().mockResolvedValue({ totalCost: 1, currency: 'USD' });
        const processor = await load(invoke, priceJob);

        const out = await processor('audio-align').run(
            payloadWith({ audioUri: 's3://b/a.wav', transcript: 'a b c d e', transcriptSpans: spans }) as never,
        );

        expect(invoke).toHaveBeenCalledTimes(2);
        expect(invoke.mock.calls[0][1]).toMatchObject({ transcript: 'a b c', audioUri: 's3://b/a.wav' });
        expect(invoke.mock.calls[1][1]).toMatchObject({ transcript: 'd e' });
        const result = out.outcome === 'done' ? (out.result as { words: Array<{ word: string }>; numSpans: number }) : null;
        expect(result?.words.map((w) => w.word)).toEqual(['a b', 'c', 'd', 'e']);
        expect(result?.numSpans).toBe(4);
        // Priced on the SUM of what every batch billed, counted as that many requests.
        expect(priceJob).toHaveBeenCalledWith(expect.anything(), { computeSeconds: 20, requests: 2 }, {
            expected: ['computeSeconds'],
        });
    });

    it('stays one call, unchanged, when the spans fit', async () => {
        const spans = [span(0, 60), span(60, 120)];
        const invoke = vi.fn().mockResolvedValue({ payload: { task: 'alignment', words: [] }, billedSeconds: 3 });
        const processor = await load(invoke);
        const input = { audioUri: 's3://b/a.wav', transcript: 'x', transcriptSpans: spans };

        await processor('audio-align').run(payloadWith(input) as never);

        expect(invoke).toHaveBeenCalledTimes(1);
        expect(invoke.mock.calls[0][1]).toEqual(input);
    });

    it('declares the cost unmeasured when any batch returned no REPORT line', async () => {
        process.env.ALIGN_BATCH_AUDIO_SECONDS = '60';
        const invoke = vi
            .fn()
            .mockResolvedValueOnce({ payload: { words: [] }, billedSeconds: 5 })
            .mockResolvedValueOnce({ payload: { words: [] } });
        const priceJob = vi.fn().mockResolvedValue({});
        const processor = await load(invoke, priceJob);

        await processor('audio-align').run(
            payloadWith({
                audioUri: 's3://b/a.wav',
                transcript: 'x y',
                transcriptSpans: [span(0, 60), span(60, 120)],
            }) as never,
        );

        expect(priceJob).toHaveBeenCalledWith(expect.anything(), {}, { expected: ['computeSeconds'] });
    });
});
