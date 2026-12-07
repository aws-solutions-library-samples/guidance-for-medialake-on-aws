/**
 * Wiring and request-translation tests for the internal-Lambda inference modes.
 *
 * The same three facts `audio-invocation-wiring.test.ts` pins, with one deliberate
 * DIFFERENCE that is worth its own assertion: these types take `deadlineMsFor`'s default
 * bound rather than a poll-derived one. A single internal Lambda call does complete
 * inside one worker invocation, so borrowing the audio pair's two-hour deadline would
 * leave a job whose worker died sitting in `processing` for hours with nothing waiting on
 * it ever being told.
 *
 * Plus the translation itself, where the interesting failure is silent: forwarding an
 * absent optional knob as an explicit `null` would override the image's default with
 * nothing, and m2cv6's 10-second segmentation window would quietly become no window.
 */

import { describe, expect, it, vi } from 'vitest';

import { InvokeRequestSchema } from '../../api/models.js';
import { invocationTypeForMode } from '../../api/routes/invoke.js';
import { WORKER_MAX_RUNTIME_MS, deadlineMsFor } from '../../domain/job-deadlines.js';
import {
    InternalInferenceInputError,
    buildRequest,
} from '../../workers/async-job-worker/internal-inference-processor.js';
import { PROCESSORS } from '../../workers/async-job-worker/processors/index.js';

describe('invocationTypeForMode', () => {
    it('maps the internal-inference modes to their own types', () => {
        expect(invocationTypeForMode('audio-segment')).toBe('audio_segmentation');
        expect(invocationTypeForMode('text-segment')).toBe('text_segmentation');
    });

    it('does not collapse them onto chat', () => {
        // Left as chat, the runner would hand a segmentation job to the chat processor,
        // which would try to reach it through toAiSdkModel — a model interface an ONNX
        // graph has no representation in.
        for (const mode of ['audio-segment', 'text-segment']) {
            expect(invocationTypeForMode(mode)).not.toBe('chat');
        }
    });

    it('keeps the two apart', () => {
        // One type for both would make it impossible to report how much of a diarization
        // run went to segmentation versus to sentence splitting.
        expect(invocationTypeForMode('audio-segment')).not.toBe(
            invocationTypeForMode('text-segment'),
        );
    });
});

describe('deadlineMsFor', () => {
    it('gives them the default worker bound, not a poll-derived one', () => {
        for (const type of ['audio_segmentation', 'text_segmentation'] as const) {
            expect(deadlineMsFor(type)).toBe(deadlineMsFor('chat'));
            expect(deadlineMsFor(type)).toBeGreaterThan(WORKER_MAX_RUNTIME_MS);
        }
    });

    it('is much shorter than the SageMaker-backed audio types', () => {
        // Deliberate. These complete in one invocation; the separation types run a model
        // outside any Lambda and legitimately need hours.
        expect(deadlineMsFor('audio_segmentation')).toBeLessThan(deadlineMsFor('audio_separation'));
    });
});

describe('PROCESSORS', () => {
    it('has a processor for each new type', () => {
        // Without one the runner reports a caller error for a job the API accepted.
        expect(PROCESSORS.audio_segmentation).toBeDefined();
        expect(PROCESSORS.text_segmentation).toBeDefined();
    });

    it('binds a distinct processor per mode', () => {
        expect(PROCESSORS.audio_segmentation).not.toBe(PROCESSORS.text_segmentation);
    });
});

describe('buildRequest for audio-segment', () => {
    it('passes the audio URI through', () => {
        expect(buildRequest('audio-segment', { input: { audioUri: 's3://b/a.wav' } })).toEqual({
            audioUri: 's3://b/a.wav',
        });
    });

    it('omits absent optional knobs entirely', () => {
        // NOT `{windowSeconds: undefined}`: that serialises as an explicit null and
        // overrides the image's m2cv6 default (10 s window, 1 s step) with nothing.
        const request = buildRequest('audio-segment', { input: { audioUri: 's3://b/a.wav' } });
        expect(Object.keys(request)).toEqual(['audioUri']);
        expect('windowSeconds' in request).toBe(false);
        expect('stepSeconds' in request).toBe(false);
        expect('outputUri' in request).toBe(false);
    });

    it('forwards the knobs that are present', () => {
        expect(
            buildRequest('audio-segment', {
                input: {
                    audioUri: 's3://b/a.wav',
                    windowSeconds: 10,
                    stepSeconds: 1,
                    batchSize: 32,
                },
            }),
        ).toEqual({
            audioUri: 's3://b/a.wav',
            windowSeconds: 10,
            stepSeconds: 1,
            batchSize: 32,
        });
    });

    it('forwards outputUri only when non-empty', () => {
        // The pipeline reads the run-length-encoded counts; the raw logits exist for
        // parity diffing against m2cv6, so writing them is opt-in.
        expect('outputUri' in buildRequest('audio-segment', {
            input: { audioUri: 's3://b/a.wav', outputUri: '' },
        })).toBe(false);
        expect(
            buildRequest('audio-segment', {
                input: { audioUri: 's3://b/a.wav', outputUri: 's3://b/l.npy' },
            }).outputUri,
        ).toBe('s3://b/l.npy');
    });

    it('names the mode when audioUri is missing', () => {
        // Otherwise this surfaces as the image's own "audioUri must be an s3:// URI"
        // three layers down, with no mode in the message.
        expect(() => buildRequest('audio-segment', { input: { text: 'hello' } })).toThrow(
            InternalInferenceInputError,
        );
        expect(() => buildRequest('audio-segment', {})).toThrow(/audio-segment.*audioUri/s);
    });
});

describe('buildRequest for text-segment', () => {
    it('passes the text through', () => {
        expect(buildRequest('text-segment', { input: { text: 'one two' } })).toEqual({
            text: 'one two',
        });
    });

    it('omits an absent threshold', () => {
        const request = buildRequest('text-segment', { input: { text: 'one two' } });
        expect(Object.keys(request)).toEqual(['text']);
    });

    it('forwards a threshold that is present', () => {
        expect(
            buildRequest('text-segment', { input: { text: 'one two', threshold: 0.1 } }).threshold,
        ).toBe(0.1);
    });

    it('names the mode when text is missing', () => {
        expect(() => buildRequest('text-segment', { input: { audioUri: 's3://b/a.wav' } })).toThrow(
            /text-segment.*input\.text/s,
        );
    });
});

describe('the processor', () => {
    const payload = {
        jobId: 'job-1',
        tenantId: 't-1',
        userId: 'u-1',
        logicalModelId: 'some-alias',
        aliasId: 'some-alias',
        routeIndex: null,
        provider: 'internal',
        providerModelId: 'pyannote-segmentation-3-0-onnx',
        region: 'us-east-1',
        invocationType: 'audio_segmentation' as const,
        requestPayload: { request: { input: { audioUri: 's3://b/a.wav' } } },
    };

    it('keys the transport on the provider pair, not the logical model id', async () => {
        // An alias reference's model id is the ALIAS id, which is not a key in the
        // function ARN map — and a pipeline references models by alias, so keying on it
        // fails exactly the calls this feature makes.
        const invokeInternalFunctionMeasured = vi
            .fn()
            .mockResolvedValue({ payload: { task: 'segmentation' }, billedSeconds: 2.5, memoryMb: 4096 });
        vi.doMock('../../infra/internal-lambda.js', async (importOriginal) => ({
            ...(await importOriginal<typeof import('../../infra/internal-lambda.js')>()),
            invokeInternalFunctionMeasured,
        }));
        vi.resetModules();
        const { internalInferenceProcessor } = await import(
            '../../workers/async-job-worker/internal-inference-processor.js'
        );

        await internalInferenceProcessor('audio-segment').run(payload as never);

        expect(invokeInternalFunctionMeasured).toHaveBeenCalledWith(
            'internal/pyannote-segmentation-3-0-onnx',
            { audioUri: 's3://b/a.wav' },
            // The worker's budget signal, absent when the processor is called bare.
            { abortSignal: undefined },
        );
        vi.doUnmock('../../infra/internal-lambda.js');
    });

    it('reads the request only from the `{ request }` wrapper, never a bare payload', async () => {
        const invokeInternalFunctionMeasured = vi.fn();
        vi.doMock('../../infra/internal-lambda.js', async (importOriginal) => ({
            ...(await importOriginal<typeof import('../../infra/internal-lambda.js')>()),
            invokeInternalFunctionMeasured,
        }));
        vi.resetModules();
        const { internalInferenceProcessor } = await import(
            '../../workers/async-job-worker/internal-inference-processor.js'
        );

        const bare = { ...payload, requestPayload: { input: { audioUri: 's3://b/a.wav' } } };
        await expect(internalInferenceProcessor('audio-segment').run(bare as never)).rejects.toThrow(
            /audioUri/,
        );
        expect(invokeInternalFunctionMeasured).not.toHaveBeenCalled();
        vi.doUnmock('../../infra/internal-lambda.js');
    });

    it('never returns pending, because there is nothing to poll', async () => {
        const invokeInternalFunctionMeasured = vi
            .fn()
            .mockResolvedValue({ payload: { task: 'segmentation' }, billedSeconds: 2.5, memoryMb: 4096 });
        vi.doMock('../../infra/internal-lambda.js', async (importOriginal) => ({
            ...(await importOriginal<typeof import('../../infra/internal-lambda.js')>()),
            invokeInternalFunctionMeasured,
        }));
        vi.resetModules();
        const { internalInferenceProcessor } = await import(
            '../../workers/async-job-worker/internal-inference-processor.js'
        );

        const result = await internalInferenceProcessor('audio-segment').run(payload as never);

        // Unlike the SageMaker-backed audio processors, an internal Lambda is one
        // synchronous call: it either answers or throws.
        expect(result.outcome).toBe('done');
        vi.doUnmock('../../infra/internal-lambda.js');
    });

    it('prices the call on what Lambda billed, never as zero', async () => {
        const invokeInternalFunctionMeasured = vi
            .fn()
            .mockResolvedValue({ payload: { task: 'segmentation' }, billedSeconds: 2.5, memoryMb: 4096 });
        const priceJob = vi.fn().mockResolvedValue({ totalCost: 0.0001, currency: 'USD' });
        vi.doMock('../../infra/internal-lambda.js', async (importOriginal) => ({
            ...(await importOriginal<typeof import('../../infra/internal-lambda.js')>()),
            invokeInternalFunctionMeasured,
        }));
        vi.doMock('../../workers/async-job-worker/price-job.js', () => ({ priceJob }));
        vi.resetModules();
        const { internalInferenceProcessor } = await import(
            '../../workers/async-job-worker/internal-inference-processor.js'
        );

        const result = await internalInferenceProcessor('audio-segment').run(payload as never);

        // Priced at the function's GB-second rate (catalog sync reads it from the AWS
        // Price List) on the REPORT line's billed duration.
        expect(priceJob).toHaveBeenCalledWith(
            expect.anything(),
            { computeSeconds: 2.5, requests: 1 },
            { expected: ['computeSeconds'] },
        );
        expect(result.outcome === 'done' && result.cost).toEqual({ totalCost: 0.0001, currency: 'USD' });
        vi.doUnmock('../../infra/internal-lambda.js');
        vi.doUnmock('../../workers/async-job-worker/price-job.js');
    });

    it('declares the quantity unmeasured when Lambda returned no REPORT line', async () => {
        const invokeInternalFunctionMeasured = vi.fn().mockResolvedValue({ payload: { task: 'segmentation' } });
        const priceJob = vi.fn().mockResolvedValue({ totalCost: null, currency: 'USD', reason: 'USAGE_UNAVAILABLE' });
        vi.doMock('../../infra/internal-lambda.js', async (importOriginal) => ({
            ...(await importOriginal<typeof import('../../infra/internal-lambda.js')>()),
            invokeInternalFunctionMeasured,
        }));
        vi.doMock('../../workers/async-job-worker/price-job.js', () => ({ priceJob }));
        vi.resetModules();
        const { internalInferenceProcessor } = await import(
            '../../workers/async-job-worker/internal-inference-processor.js'
        );

        await internalInferenceProcessor('audio-segment').run(payload as never);

        // No quantity, but computeSeconds still declared: the calculator reports unknown.
        expect(priceJob).toHaveBeenCalledWith(expect.anything(), {}, { expected: ['computeSeconds'] });
        vi.doUnmock('../../infra/internal-lambda.js');
        vi.doUnmock('../../workers/async-job-worker/price-job.js');
    });
});

describe('audio-embed', () => {
    it('maps to its own invocation type, not embedding', () => {
        // `embedding` routes to embedProcessor, which drives TwelveLabs Marengo's
        // start-and-poll loop and takes a deadline derived from that loop. A voiceprint is
        // one synchronous call to a function this deployment owns; reusing `embedding`
        // would hand the job to a processor that cannot run it.
        expect(invocationTypeForMode('audio-embed')).toBe('audio_embedding');
        expect(invocationTypeForMode('audio-embed')).not.toBe('embedding');
    });

    it('has a processor and the default deadline', () => {
        expect(PROCESSORS.audio_embedding).toBeDefined();
        expect(deadlineMsFor('audio_embedding')).toBe(deadlineMsFor('chat'));
    });

    it('requires an audio URI and a non-empty region list', () => {
        expect(() => buildRequest('audio-embed', { input: { regions: [{}] } })).toThrow(
            /audio-embed.*audioUri/s,
        );
        expect(() =>
            buildRequest('audio-embed', { input: { audioUri: 's3://b/a.wav', regions: [] } }),
        ).toThrow(/non-empty input\.regions/);
        expect(() =>
            buildRequest('audio-embed', { input: { audioUri: 's3://b/a.wav' } }),
        ).toThrow(/non-empty input\.regions/);
    });

    it('forwards the regions and omits an absent floor', () => {
        const regions = [{ id: 's0', spans: [[0, 2]] }];
        const request = buildRequest('audio-embed', {
            input: { audioUri: 's3://b/a.wav', regions },
        });
        expect(request).toEqual({ audioUri: 's3://b/a.wav', regions });
        // An explicit null would disable the 0.75 s floor entirely, spending a voiceprint
        // on audio too short to characterise a voice.
        expect('minDurationSec' in request).toBe(false);
    });

    it('forwards the floor when set', () => {
        expect(
            buildRequest('audio-embed', {
                input: { audioUri: 's3://b/a.wav', regions: [{ id: 's0' }], minDurationSec: 0.75 },
            }).minDurationSec,
        ).toBe(0.75);
    });
});


describe('buildRequest for audio-align', () => {
    const audioUri = 's3://b/asr-16k-mono.wav';
    const transcript = 'welcome to the three big questions';

    it('forwards the audio and the transcript together', () => {
        expect(buildRequest('audio-align', { input: { audioUri, transcript } })).toEqual({
            audioUri,
            transcript,
        });
    });

    it('refuses audio with no transcript, naming the mode', () => {
        // Alignment PLACES a known transcript; it is not a recogniser. Falling through
        // to the image would surface as its own "transcript is required" with no mode in
        // the message.
        expect(() => buildRequest('audio-align', { input: { audioUri } })).toThrow(
            /audio-align.*input\.transcript/s,
        );
    });

    it('refuses a transcript with no audio, naming the mode', () => {
        expect(() => buildRequest('audio-align', { input: { transcript } })).toThrow(
            /audio-align.*input\.audioUri/s,
        );
    });

    it('forwards transcriptSpans when the caller split a long asset', () => {
        // The long-audio path: wav2vec2 cannot encode a whole podcast in one pass, so the
        // caller sends per-span text and the image aligns each crop separately. Dropping
        // this here would make the image align the whole buffer and be OOM-killed, which
        // the middleware then retries as though it were transient.
        const transcriptSpans = [
            { start: 0, end: 60, transcript: 'welcome to the' },
            { start: 60, end: 118, transcript: 'three big questions' },
        ];

        expect(
            buildRequest('audio-align', { input: { audioUri, transcript, transcriptSpans } }),
        ).toEqual({ audioUri, transcript, transcriptSpans });
    });

    it('omits transcriptSpans entirely when the caller did not send any', () => {
        // Absent must stay absent rather than becoming an empty list: the image reads
        // `transcriptSpans !== undefined` as "use the span path", and an empty list is a
        // refusal there. A short asset must stay on the single-pass path it was measured on.
        const built = buildRequest('audio-align', { input: { audioUri, transcript } });

        expect('transcriptSpans' in built).toBe(false);
    });

    it('is its own invocation type, distinct from sentence splitting', () => {
        // One type for both would make it impossible to report how much of a diarization
        // run went to alignment versus to splitting.
        expect(invocationTypeForMode('audio-align')).toBe('audio_alignment');
        expect(invocationTypeForMode('audio-align')).not.toBe(
            invocationTypeForMode('text-segment'),
        );
        // Emphatically not `chat`, which would route it through toAiSdkModel — an
        // interface an ONNX graph has no representation in.
        expect(invocationTypeForMode('audio-align')).not.toBe('chat');
    });
});

describe('the invoke schema declares every field these modes need', () => {
    /**
     * Zod strips unknown keys, so a field the schema does not declare is DISCARDED
     * SILENTLY at the API boundary and the worker then rejects the request for missing
     * the very thing the caller sent.
     *
     * This is not hypothetical. `text-segment` shipped with `input.text` undeclared and
     * failed every request in the deployed account with "mode 'text-segment' requires
     * input.text" while the caller was demonstrably sending it; `audio-embed`'s
     * `minDurationSec` and `audio-segment`'s window knobs were dropped the same way.
     * `buildRequest` cannot catch it — by the time it runs, the field is already gone.
     */
    const cases: Array<[string, Record<string, unknown>]> = [
        ['text-segment', { text: 'one. two.' }],
        ['audio-align', { audioUri: 's3://b/a.wav', transcript: 'one two' }],
        [
            'audio-embed',
            {
                audioUri: 's3://b/a.wav',
                // The utterance shape: an id to attribute the voiceprint back to, and
                // `spans` rather than one interval, which is m2cv6's exclude_overlap.
                regions: [{ id: 's0', spans: [[0.5, 1.2], [1.8, 2.4]] }],
                minDurationSec: 0.75,
            },
        ],
        [
            'audio-separate',
            // The other contract sharing `regions`: music regions in milliseconds.
            { audioUri: 's3://b/a.wav', regions: [{ startMs: 0, endMs: 2000 }] },
        ],
        [
            'audio-segment',
            {
                audioUri: 's3://b/a.wav',
                windowSeconds: 10,
                stepSeconds: 1,
                batchSize: 32,
                outputUri: 's3://b/logits.npy',
            },
        ],
    ];

    it.each(cases)('%s survives parsing with every field intact', (mode, input) => {
        const parsed = InvokeRequestSchema.parse({
            model: 'internal/m',
            mode,
            input,
        });

        for (const [key, value] of Object.entries(input)) {
            expect(
                (parsed.input as Record<string, unknown>)[key],
                `input.${key} was stripped by the schema — the worker will report it missing`,
            ).toEqual(value);
        }
    });
});


describe('the regions field serves both contracts without losing either', () => {
    const parseRegions = (regions: unknown) =>
        InvokeRequestSchema.parse({
            model: 'internal/m',
            mode: 'audio-embed',
            input: { audioUri: 's3://b/a.wav', regions },
        }).input.regions;

    it('keeps the utterance id — losing it attributes voiceprints by position, silently', () => {
        // The image defaults a missing id to the array index, so this omission produces
        // no error at all: every voiceprint is attributed to whichever utterance
        // happened to sit at that offset.
        expect(parseRegions([{ id: 'sentence-7', start: 1, end: 2 }])?.[0]?.id).toBe(
            'sentence-7',
        );
    });

    it('keeps spans, which is what exclude_overlap is', () => {
        // m2cv6's `embedding.exclude_overlap: true` cuts overlapped speech out of a
        // sentence before embedding it. Stripped, the node would embed the whole
        // sentence including a second voice and the voiceprint would be a blend.
        expect(parseRegions([{ id: 's0', spans: [[0.5, 1.2]] }])?.[0]?.spans).toEqual([
            [0.5, 1.2],
        ]);
    });

    it('still keeps the millisecond contract the music modes use', () => {
        expect(parseRegions([{ startMs: 0, endMs: 2000 }])?.[0]).toEqual({
            startMs: 0,
            endMs: 2000,
        });
    });

    it('refuses a region carrying no usable time in either contract', () => {
        // "Every member optional" must not degrade into "anything goes": a region with
        // an id and no times would reach the image and fail there instead.
        expect(() => parseRegions([{ id: 's0' }])).toThrow(/startMs\+endMs|spans/s);
        expect(() => parseRegions([{ id: 's0', spans: [] }])).toThrow(/startMs\+endMs|spans/s);
        // A half-specified interval is no better than none.
        expect(() => parseRegions([{ id: 's0', start: 1 }])).toThrow(/startMs\+endMs|spans/s);
    });
});


describe('a region id may be a number, because a real request sends one', () => {
    const parse = (regions: unknown) =>
        InvokeRequestSchema.parse({
            model: 'internal/m',
            mode: 'audio-embed',
            input: { audioUri: 's3://b/a.wav', regions },
        }).input.regions;

    it('accepts a numeric id', () => {
        // `split-sentences` numbers its sentences from zero and `voice-embed-submit`
        // carries that id straight through, so `id: 0` is the common case — not an edge
        // case. String-only rejected every voiceprint request with "Invalid request
        // body", which names neither the field nor the type.
        expect(parse([{ id: 0, start: 4.04, end: 5.08, spans: [[4.04, 5.08]] }])?.[0]?.id).toBe(0);
    });

    it('still accepts a string id', () => {
        expect(parse([{ id: 'sentence-7', start: 1, end: 2 }])?.[0]?.id).toBe('sentence-7');
    });
});
