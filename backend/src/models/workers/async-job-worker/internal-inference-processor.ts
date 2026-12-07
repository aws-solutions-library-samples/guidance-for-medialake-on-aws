/**
 * Async processor for the internal-Lambda ONNX inference modes.
 *
 * Serves `audio-segment` (pyannote speaker segmentation), `audio-embed` (WeSpeaker
 * voiceprints), `text-segment` (SaT sentence splitting) and `audio-align` (wav2vec2 CTC
 * forced alignment). All are digest-pinned container Lambdas this deployment owns,
 * reached through the `internal-lambda` transport — together they are the four models
 * m2cv6 runs per chunk.
 *
 * WHY THESE ARE ASYNC-ONLY
 *
 * Not because the model is slow in itself. Measured on the pinned graph, 360 seconds of
 * audio is ~1.7 seconds of inference. The problem is the path: a pipeline node reaches
 * the Models Service through API Gateway, whose 29-second integration timeout is a hard
 * service limit, and a segmentation request carries a cold start plus a model download
 * plus the inference for a chunk whose size the pipeline chooses. m2cv6's own
 * `fixed_chunk_size_secs` is 720. Rather than make the chunk size a function of a
 * gateway timeout — which is how a working pipeline silently becomes a failing one when
 * someone raises a chunk size — these go through the queue, where the bound is the
 * worker's 15 minutes.
 *
 * WHY THIS IS SIMPLER THAN `audio-processor.ts`
 *
 * That one drives a SageMaker asynchronous endpoint, so it submits, persists an
 * inference id, and re-drives its own message until the result appears — the
 * `outcome: 'pending'` path, bounded by `AUDIO_MAX_POLL_ATTEMPTS`. An internal Lambda
 * is a single synchronous call that either answers or throws, and it comfortably fits
 * one worker invocation. So this processor never returns `pending`, and it needs no
 * entry in `deadlineMsFor`: the default `WORKER_MAX_RUNTIME_MS` bound is already the
 * mechanism that actually bounds it, which is the criterion that file states.
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';

import type { HydratedJobPayload } from '../../infra/sqs-client.js';
import {
    type MeasuredInvocation,
    invokeInternalFunctionMeasured,
    transportKey,
} from '../../infra/internal-lambda.js';
import { priceJob } from './price-job.js';

const logger = new Logger({ serviceName: 'models-internal-inference' });

/**
 * Most seconds of AUDIO one alignment call may cover when the caller sent spans.
 *
 * The image aligns span after span inside ONE function invocation, and wav2vec2 costs
 * about ten seconds of compute per minute of audio there. A whole live set therefore ran
 * past the function's 900 s ceiling: on a dev environment, alignments of 85-121 spans (one per ~60 s of
 * speech) died with MODEL_TIMEOUT while the 60 successful ones peaked at 80 spans and
 * 829 s. A request whose spans cover more than this is split into contiguous batches that
 * are aligned in PARALLEL and joined in time order, so one call stays near three minutes
 * and the job's wall clock is that of its slowest batch rather than of the whole set.
 *
 * Read per invocation so an operator can lower it without a deploy of this code.
 */
export function alignBatchAudioSeconds(env: NodeJS.ProcessEnv = process.env): number {
    const raw = Number(env.ALIGN_BATCH_AUDIO_SECONDS);
    return Number.isFinite(raw) && raw > 0 ? raw : 1200;
}

/**
 * Fewest regions an `audio-embed` request must carry before it is sharded.
 *
 * WeSpeaker embeds region after region inside one invocation, so a live window's
 * voiceprint job (15-40 turns) took 10-19 s of the window's critical path in one call.
 * Below this the request is exactly one call, byte-identical to before.
 */
export function embedShardMinRegions(env: NodeJS.ProcessEnv = process.env): number {
    const raw = Number(env.EMBED_SHARD_MIN_REGIONS);
    return Number.isFinite(raw) && raw >= 2 ? Math.floor(raw) : 8;
}

/**
 * Most concurrent calls one `audio-embed` job is split into.
 *
 * The WeSpeaker function has no reserved concurrency (`OnnxRuntimeStack` passes none),
 * so four calls per job is well inside the account's unreserved pool.
 */
export function embedMaxShards(env: NodeJS.ProcessEnv = process.env): number {
    const raw = Number(env.EMBED_MAX_SHARDS);
    return Number.isFinite(raw) && raw >= 1 ? Math.floor(raw) : 4;
}

interface EmbedRegion {
    id?: unknown;
    start?: number;
    end?: number;
    startMs?: number;
    endMs?: number;
    spans?: [number, number][];
}

function regionSeconds(region: unknown): number {
    const r = region as EmbedRegion;
    if (Array.isArray(r?.spans)) {
        return r.spans.reduce((sum, span) => {
            const a = Number(span?.[0]);
            const b = Number(span?.[1]);
            return sum + (Number.isFinite(a) && Number.isFinite(b) && b > a ? b - a : 0);
        }, 0);
    }
    const start = Number(r?.start ?? (r?.startMs !== undefined ? Number(r.startMs) / 1000 : NaN));
    const end = Number(r?.end ?? (r?.endMs !== undefined ? Number(r.endMs) / 1000 : NaN));
    return Number.isFinite(start) && Number.isFinite(end) && end > start ? end - start : 0;
}

/**
 * `regions` split into `shards` groups of near-equal audio seconds, each region whole.
 *
 * Longest-first onto the lightest shard (LPT), then each shard keeps the request's
 * region order, so the joined items can be put back in that order by index. Returns
 * the indices of the regions in each shard; empty shards are dropped.
 */
export function shardEmbedRegions(regions: unknown[], shards: number): number[][] {
    const count = Math.max(1, Math.min(shards, regions.length));
    const load = new Array<number>(count).fill(0);
    const groups: number[][] = Array.from({ length: count }, () => []);
    const order = regions
        .map((r, i) => ({ i, seconds: regionSeconds(r) }))
        .sort((a, b) => b.seconds - a.seconds || a.i - b.i);
    for (const { i, seconds } of order) {
        let lightest = 0;
        for (let k = 1; k < count; k += 1) if (load[k] < load[lightest]) lightest = k;
        groups[lightest].push(i);
        load[lightest] += seconds;
    }
    return groups.filter((g) => g.length > 0).map((g) => g.sort((a, b) => a - b));
}

interface AlignSpan {
    start: number;
    end: number;
    transcript: string;
}

function spanSeconds(span: unknown): number {
    const s = span as Partial<AlignSpan>;
    const start = Number(s?.start);
    const end = Number(s?.end);
    return Number.isFinite(start) && Number.isFinite(end) && end > start ? end - start : 0;
}

/**
 * Contiguous batches of `spans`, each covering at most `budgetSeconds` of audio.
 *
 * Kept in the caller's order (the image sorts by start, and the submit node already sends
 * them sorted), so concatenating the batches' words reproduces one call's output. A single
 * span longer than the budget gets a batch of its own rather than being dropped: the image
 * enforces its own per-pass limit on it.
 */
export function batchAlignSpans(spans: unknown[], budgetSeconds: number): unknown[][] {
    const batches: unknown[][] = [];
    let current: unknown[] = [];
    let seconds = 0;
    for (const span of spans) {
        const length = spanSeconds(span);
        if (current.length > 0 && seconds + length > budgetSeconds) {
            batches.push(current);
            current = [];
            seconds = 0;
        }
        current.push(span);
        seconds += length;
    }
    if (current.length > 0) batches.push(current);
    return batches;
}

/** The invoke modes this processor serves. */
export type InternalInferenceMode =
    | 'audio-segment'
    | 'audio-embed'
    | 'text-segment'
    | 'audio-align';

/**
 * Fields the stored request may carry, per mode.
 *
 * Deliberately NOT a discriminated union validated here: the request was already
 * validated by the route's schema before it was stored, and re-deriving that contract in
 * the worker would create a second place it can disagree. What this does check is the
 * one field whose absence the route cannot catch for it — see `buildRequest`.
 */
interface StoredInferenceRequest {
    mode?: string;
    input?: {
        audioUri?: string;
        text?: string;
        transcript?: string;
        transcriptSpans?: unknown[];
        regions?: unknown[];
        minDurationSec?: number;
        windowSeconds?: number;
        stepSeconds?: number;
        batchSize?: number;
        startSec?: number;
        endSec?: number;
        threshold?: number;
        outputUri?: string;
    };
}

export class InternalInferenceInputError extends Error {
    constructor(message: string) {
        super(message);
        this.name = 'InternalInferenceInputError';
    }
}

/**
 * Translate the stored invoke request into the payload the inference Lambda expects.
 *
 * The two images take different inputs, and the mode is what decides which — so an
 * `audio-segment` job carrying only `text` is a caller error, and it is named here
 * rather than surfacing as the image's own "audioUri must be an s3:// URI" three layers
 * down with no mode in the message.
 *
 * Optional knobs are forwarded only when present. Sending `windowSeconds: undefined`
 * would serialise as an explicit `null` in JSON and override the image's default with
 * nothing, which is how m2cv6's 10-second window would quietly become no window at all.
 */
export function buildRequest(
    mode: InternalInferenceMode,
    stored: StoredInferenceRequest,
): Record<string, unknown> {
    const input = stored.input ?? {};

    if (mode === 'audio-segment') {
        if (!input.audioUri) {
            throw new InternalInferenceInputError(
                "mode 'audio-segment' requires input.audioUri — an s3:// URI to a " +
                    "16 kHz mono WAV, which is what audio-normalize's asr_derivative is",
            );
        }
        const request: Record<string, unknown> = { audioUri: input.audioUri };
        if (input.windowSeconds !== undefined) request.windowSeconds = input.windowSeconds;
        if (input.stepSeconds !== undefined) request.stepSeconds = input.stepSeconds;
        if (input.batchSize !== undefined) request.batchSize = input.batchSize;
        // The chunk crop, for m2cv6's `Map VAD processing` fan-out. Forwarded only when
        // present so the unchunked path sends no bounds at all and stays byte-identical.
        if (input.startSec !== undefined) request.startSec = input.startSec;
        if (input.endSec !== undefined) request.endSec = input.endSec;
        // Only when asked: the pipeline reads the run-length-encoded counts, and the raw
        // logits exist for parity diffing against m2cv6.
        if (input.outputUri) request.outputUri = input.outputUri;
        return request;
    }

    if (mode === 'audio-embed') {
        if (!input.audioUri) {
            throw new InternalInferenceInputError(
                "mode 'audio-embed' requires input.audioUri — the 16 kHz mono WAV the " +
                    'regions are cut from',
            );
        }
        if (!Array.isArray(input.regions) || input.regions.length === 0) {
            throw new InternalInferenceInputError(
                "mode 'audio-embed' requires a non-empty input.regions — one entry per " +
                    'utterance to embed',
            );
        }
        const request: Record<string, unknown> = {
            audioUri: input.audioUri,
            regions: input.regions,
        };
        // The 0.75 s floor is m2cv6's `min_embedding_duration_sec`. Forwarded only when
        // set, so an absent value takes the image's default rather than becoming a null
        // that disables the floor entirely — which would spend a voiceprint on audio too
        // short to characterise a voice.
        if (input.minDurationSec !== undefined) request.minDurationSec = input.minDurationSec;
        return request;
    }

    if (mode === 'audio-align') {
        // Both, and the pairing is the point: alignment places a KNOWN transcript
        // against the audio it was transcribed from. Either alone is meaningless —
        // audio with no transcript is a recognition request this image refuses, and a
        // transcript with no audio has nothing to be placed against.
        if (!input.audioUri) {
            throw new InternalInferenceInputError(
                "mode 'audio-align' requires input.audioUri — the same 16 kHz mono WAV " +
                    'the transcript was produced from',
            );
        }
        if (!input.transcript) {
            throw new InternalInferenceInputError(
                "mode 'audio-align' requires input.transcript — this mode places a " +
                    'transcript in time and does not decode. Pass the text the ASR step ' +
                    'produced for this same audio.',
            );
        }
        const aligned: Record<string, unknown> = {
            audioUri: input.audioUri,
            transcript: input.transcript,
        };
        if (input.transcriptSpans !== undefined) {
            // Forwarded, not merged into `transcript`: the image needs the per-span text
            // to align each crop against its OWN words. `transcript` stays alongside it
            // because the submit node's digest covers the whole text, and that digest is
            // what proves downstream that the alignment belongs to the transcript still
            // being held.
            aligned.transcriptSpans = input.transcriptSpans;
        }
        return aligned;
    }

    if (!input.text) {
        throw new InternalInferenceInputError(
            "mode 'text-segment' requires input.text — the transcript to split into " +
                'sentences',
        );
    }
    const request: Record<string, unknown> = { text: input.text };
    if (input.threshold !== undefined) request.threshold = input.threshold;
    return request;
}

/**
 * A processor for one mode.
 *
 * Factory-per-mode, matching `audioAnalysisProcessor`: the mode is fixed by the
 * registry entry rather than read from the stored request, so a job recorded as
 * `audio_segmentation` cannot be run as a text request by a crafted payload.
 */
export function internalInferenceProcessor(mode: InternalInferenceMode) {
    return {
        async run(payload: HydratedJobPayload, ctx?: { abortSignal?: AbortSignal }) {
            // These jobs are queued only by `/invoke`, which stores `{ request, caller }`.
            const stored = ((payload.requestPayload as { request?: unknown })?.request ??
                {}) as StoredInferenceRequest;

            const request = buildRequest(mode, stored);

            // transportKey, not logicalModelId: an alias reference's model id is the
            // ALIAS id, which is not a key in the function ARN map. Keying on it
            // fails exactly the calls a pipeline makes, because a pipeline references
            // models by alias.
            const key = transportKey(payload.provider, payload.providerModelId);

            const startedAt = Date.now();
            const measured: MeasuredInvocation & { requests?: number } =
                mode === 'audio-align'
                    ? await invokeAlignBatched(key, request, ctx?.abortSignal, payload.jobId)
                    : mode === 'audio-embed'
                      ? await invokeEmbedSharded(key, request, ctx?.abortSignal, payload.jobId)
                      : await invokeInternalFunctionMeasured(key, request, {
                            abortSignal: ctx?.abortSignal,
                        });
            const result = measured.payload as Record<string, unknown>;
            const latencyMs = Date.now() - startedAt;
            const usage =
                measured.billedSeconds !== undefined
                    ? { computeSeconds: measured.billedSeconds, requests: measured.requests ?? 1 }
                    : {};

            logger.info('Internal inference complete', {
                jobId: payload.jobId,
                mode,
                transportKey: key,
                latencyMs,
                // Enough to see the shape came back right without logging the payload:
                // a 360-second chunk's runs are small but a transcript is not.
                task: result?.task,
                numFrames: result?.numFrames,
                numSentences: result?.numSentences,
            });

            return {
                outcome: 'done' as const,
                result,
                latencyMs,
                // Priced on what Lambda billed (its REPORT line) at the function's
                // GB-second rate, which catalog sync reads from the AWS Price List. An
                // invocation whose REPORT line was not returned is priced unknown
                // (USAGE_UNAVAILABLE), never zero.
                cost: await priceJob(payload, usage, { expected: ['computeSeconds'] }),
                usage,
            };
        },
    };
}

/**
 * An alignment, split into parallel calls when its spans cover more than one call can.
 *
 * Below the budget (and on the whole-buffer path, which sends no spans) this is exactly one
 * call, byte-identical to before. Above it, every batch is its own invocation with the same
 * audio and that batch's spans, and the words are joined in batch order.
 *
 * Billed seconds are summed across batches, and declared unmeasured if ANY batch returned
 * no REPORT line: a partial sum priced as the whole would understate the job.
 */
async function invokeAlignBatched(
    key: string,
    request: Record<string, unknown>,
    abortSignal: AbortSignal | undefined,
    jobId: string,
): Promise<MeasuredInvocation & { requests?: number }> {
    const spans = request.transcriptSpans;
    const budget = alignBatchAudioSeconds();
    const total = Array.isArray(spans) ? spans.reduce<number>((sum, s) => sum + spanSeconds(s), 0) : 0;
    if (!Array.isArray(spans) || total <= budget) {
        return invokeInternalFunctionMeasured(key, request, { abortSignal });
    }

    const batches = batchAlignSpans(spans, budget);
    logger.info('Alignment split into parallel batches', {
        jobId,
        spans: spans.length,
        audioSeconds: Math.round(total),
        batches: batches.length,
        budgetSeconds: budget,
    });
    const results = await Promise.all(
        batches.map((batch) =>
            invokeInternalFunctionMeasured(
                key,
                {
                    ...request,
                    transcriptSpans: batch,
                    // The image requires a transcript beside the spans; the batch's own text
                    // keeps each call self-consistent. The job's digest still covers the
                    // whole transcript, which the submit node recorded.
                    transcript: (batch as AlignSpan[]).map((s) => s.transcript).join(' '),
                },
                { abortSignal },
            ),
        ),
    );

    const parts = results.map((r) => r.payload as Record<string, unknown>);
    const words = parts.flatMap((p) => (Array.isArray(p?.words) ? (p.words as unknown[]) : []));
    const numSpans = parts.reduce((n, p) => n + (Number(p?.numSpans) || 0), 0);
    const billed = results.every((r) => r.billedSeconds !== undefined)
        ? results.reduce((sum, r) => sum + (r.billedSeconds ?? 0), 0)
        : undefined;
    return {
        payload: { ...parts[0], numSpans, words, batches: batches.length },
        billedSeconds: billed,
        requests: batches.length,
    };
}

/**
 * A voiceprint job, split into concurrent calls when it carries many regions.
 *
 * Below `embedShardMinRegions()` this is exactly one call, byte-identical to before.
 * Above it the regions go to `min(embedMaxShards(), ceil(n / 4))` shards balanced by
 * audio seconds (each region whole, so every voiceprint is still computed from all of
 * its own audio), the shards run concurrently, and `items` come back in the request's
 * region order: `voice-embed` checks every id against what was submitted, so the order
 * and the ids are exactly those one call would return.
 *
 * Billed seconds are summed across shards, and declared unmeasured if ANY shard returned
 * no REPORT line: a partial sum priced as the whole would understate the job.
 */
async function invokeEmbedSharded(
    key: string,
    request: Record<string, unknown>,
    abortSignal: AbortSignal | undefined,
    jobId: string,
): Promise<MeasuredInvocation & { requests?: number }> {
    const regions = request.regions;
    if (!Array.isArray(regions) || regions.length < embedShardMinRegions()) {
        return invokeInternalFunctionMeasured(key, request, { abortSignal });
    }
    const shards = shardEmbedRegions(regions, Math.min(embedMaxShards(), Math.ceil(regions.length / 4)));
    if (shards.length <= 1) {
        return invokeInternalFunctionMeasured(key, request, { abortSignal });
    }
    logger.info('Voiceprint job split into concurrent shards', {
        jobId,
        regions: regions.length,
        shards: shards.length,
    });
    const results = await Promise.all(
        shards.map((indices) =>
            invokeInternalFunctionMeasured(
                key,
                { ...request, regions: indices.map((i) => regions[i]) },
                { abortSignal },
            ),
        ),
    );

    // Put every item back at its region's position in the request.
    const placed: unknown[] = new Array(regions.length);
    const parts = results.map((r) => r.payload as Record<string, unknown>);
    parts.forEach((part, k) => {
        const items = Array.isArray(part?.items) ? (part.items as unknown[]) : [];
        if (items.length !== shards[k].length) {
            throw new Error(
                `audio-embed shard ${k} returned ${items.length} items for ` +
                    `${shards[k].length} regions; refusing to join misaligned voiceprints`,
            );
        }
        items.forEach((item, j) => {
            placed[shards[k][j]] = item;
        });
    });
    const billed = results.every((r) => r.billedSeconds !== undefined)
        ? results.reduce((sum, r) => sum + (r.billedSeconds ?? 0), 0)
        : undefined;
    return {
        payload: { ...parts[0], items: placed, shards: shards.length },
        billedSeconds: billed,
        requests: shards.length,
    };
}
