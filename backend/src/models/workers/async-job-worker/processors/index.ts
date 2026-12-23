/**
 * What can run a job, keyed by what kind of job it is.
 *
 * A registry rather than an if/else chain. The chain it replaces required every
 * branch to remember to write a status, rebuild a `timing` map and publish two
 * events; here `run-job.ts` does all of that once and a processor only returns a
 * result. Adding a job type is an entry in this table.
 *
 * The three pre-existing processors keep their own modules and their behaviour is
 * unchanged — they are adapted to the common result shape here rather than
 * rewritten, so their existing test suites remain the parity gate for them.
 *
 */

import { processHuggingFaceTranscription } from './huggingface-transcribe.js';
import type { InvocationType } from '../../../domain/events.js';
import type { UsageQuantities, UsageUnit } from '../../../domain/models.js';
import { ModelNotInvocableError } from '../../../application/errors.js';
import {
    markProcessing,
    type ProviderInvocationHandle,
} from '../../../infra/invocation-repository.js';
import type { HydratedJobPayload } from '../../../infra/sqs-client.js';
import { processBatchInference } from '../batch-processor.js';
import { processAudioAnalysis } from '../audio-processor.js';
import type { AudioShakeAnalysisMode } from '../audioshake-results.js';
import { processAudioShakeAnalysis } from '../audioshake-task.js';
import { internalInferenceProcessor } from '../internal-inference-processor.js';
import { processEmbedding } from '../embed-processor.js';
import { processImageGenerationStep } from '../image-generator.js';
import { translatePromptForProvider } from '../prompt-translation.js';
import { processMediaGenerationStep } from '../media-generator.js';
import { processInvoke } from './invoke.js';
import { providerThrottle } from '../../../infra/aws-errors.js';
import { processTranscription } from './transcribe.js';
import { processVideoAnalysis } from './video-analysis.js';
import { priceJob } from '../price-job.js';
import { processRuntimeTextStep, textGenerationResponse } from '../runtime-text.js';
import { processRuntimeSegmentStep } from '../runtime-segment.js';
import { processRuntimeUpscaleStep } from '../runtime-upscale.js';

/** Context the runner hands a processor. */
export interface ProcessorContext {
    /** Milliseconds left in this Lambda invocation. */
    remainingMs: number;
    /** Provider handles persisted by an earlier pickup of this job. */
    providerInvocations: ProviderInvocationHandle[];
    /** How many times this job has been picked up. */
    pollAttempts: number;
    /**
     * When the job was queued (ISO-8601). A multi-pickup job's latency is measured from
     * here: timing only the final pickup reported a six-minute Pegasus analysis as a
     * one-second invocation.
     */
    queuedAt?: string | null;
    /**
     * Aborts shortly before this Lambda invocation's budget runs out.
     *
     * A processor that waits on ONE synchronous provider call (a queued `/invoke`, an
     * in-account inference function) passes it to that call. Without it a slow call —
     * a burst of Whisper cold starts each loading a 1 GB model — held the worker until
     * Lambda killed it at 900 s, so the job stayed `processing` with no failure written;
     * SQS redelivered it only after the 16-minute visibility timeout, and the sweeper
     * then failed it at its deadline as "worker lost" (test deployment, 2026-11-05). Aborting
     * lets the runner write a named MODEL_TIMEOUT while it is still alive.
     */
    abortSignal?: AbortSignal;
}

/** A job that finished. */
export interface ProcessorDone {
    outcome: 'done';
    result: Record<string, unknown>;
    mediaOutputs?: Record<string, unknown>[] | null;
    cost?: { totalCost: number | null; currency: string } | null;
    usage?: UsageQuantities;
    latencyMs?: number;
    providerInvocations?: ProviderInvocationHandle[];
    /** Neutral prompt settings the provider had no field for, for the ledger row. */
    droppedSettings?: string[];
    /**
     * True when the processor's own code path already published `ModelInvoked`.
     *
     * The invocation pipeline publishes it itself, carrying the real usage and
     * cost figures; the runner must not publish a second one or the cost
     * aggregator counts the spend twice.
     */
    invokedEventPublished?: boolean;
}

/** A job whose provider work is still running. */
export interface ProcessorPending {
    outcome: 'pending';
    providerInvocations: ProviderInvocationHandle[];
    requeueDelaySeconds: number;
}

export type ProcessorResult = ProcessorDone | ProcessorPending;

export interface Processor {
    run(payload: HydratedJobPayload, ctx: ProcessorContext): Promise<ProcessorResult>;
}

/** Times a throttled queued invocation waits before it fails (about 25 minutes in all). */
export const INVOKE_THROTTLE_MAX_PARKS = 8;

/** Exponential from 20 s, capped at 300 s, jittered; a provider Retry-After wins if longer. */
export function throttleDelaySeconds(attempt: number, retryAfterSeconds?: number): number {
    const base = Math.min(300, 20 * 2 ** attempt);
    const jittered = Math.round(base / 2 + Math.random() * (base / 2));
    return Math.max(jittered, Math.ceil(retryAfterSeconds ?? 0));
}

/**
 * Queued `/invoke` — the shared invocation pipeline, identical to the sync route.
 */
const invokeProcessor: Processor = {
    async run(payload, ctx) {
        let outcome: Awaited<ReturnType<typeof processInvoke>>;
        try {
            outcome = await processInvoke(payload, ctx?.abortSignal);
        } catch (error) {
            // A provider throttle ran nothing, so the job waits and tries again instead
            // of failing: under load (the dev news sync, 33 programmes at once) Bedrock
            // answered "Too many tokens" and every such job failed its pipeline.
            const throttle = providerThrottle(error);
            const attempts = ctx?.pollAttempts ?? 0;
            if (throttle && attempts < INVOKE_THROTTLE_MAX_PARKS) {
                return {
                    outcome: 'pending',
                    providerInvocations: [],
                    requeueDelaySeconds: throttleDelaySeconds(attempts, throttle.retryAfterSeconds),
                };
            }
            throw error;
        }
        return {
            outcome: 'done',
            // The response body, so `GET /jobs/{jobId}` returns exactly what the
            // synchronous route would have returned.
            result: outcome.response,
            cost: { totalCost: outcome.cost.totalCost, currency: outcome.cost.currency },
            // The WHOLE usage map, not a token projection.
            //
            // This listed `inputTokens`/`outputTokens` explicitly, which silently
            // dropped every non-token quantity: a queued `audio-transcribe` measures
            // `audioSeconds` and no tokens, so both named fields were `undefined` and
            // the job answered `usage: {}`. Found on the first real Meta transcription
            // through `?async=true` — the invocation ledger and the cost aggregates
            // were right, so only a caller reading the JOB envelope saw nothing.
            //
            // `executeInvocation` already returns exactly the units it measured, and
            // the sync path returns that map verbatim; forwarding it whole is what
            // makes the two transports agree.
            usage: outcome.usage,
            latencyMs: outcome.latencyMs,
            // executeInvocation records the invocation and publishes ModelInvoked
            // with the real figures.
            invokedEventPublished: true,
        };
    },
};

/**
 * Image generation. `pending`-capable since images joined the queued lifecycle: a
 * queued provider's image that does not finish inside the inline window (60 s by
 * default) parks instead of holding the worker, and resumes on a callback or poll.
 */
const imageProcessor: Processor = {
    async run(payload, ctx) {
        const { payload: run, droppedSettings } = await translatePromptForProvider(payload, 'image');
        const step = await processImageGenerationStep(run, {
            providerInvocations: ctx.providerInvocations,
            pollAttempts: ctx.pollAttempts,
            remainingMs: ctx.remainingMs,
            persistHandles: persistHandlesFor(payload),
        });
        if (step.outcome === 'pending') {
            return {
                outcome: 'pending',
                providerInvocations: step.providerInvocations,
                requeueDelaySeconds: step.requeueDelaySeconds,
            };
        }
        const generated = step.generated;
        return {
            outcome: 'done',
            result: generated.result,
            mediaOutputs: generated.mediaOutputs,
            // Every unit an image job can bill on; priceJob keeps the ones the
            // model prices. A self-hosted model is priced on the compute seconds its
            // container reports, at its instance's hourly rate (perComputeSecond).
            cost: await priceJob(payload, generated.usage, {
                expected: ['images', 'megapixels', 'inferenceSteps', 'outputs', 'computeSeconds'],
                instance: generated.pricedInstance,
            }),
            usage: generated.usage,
            latencyMs: latencySinceQueued(ctx.queuedAt),
            ...(step.providerInvocations?.length
                ? { providerInvocations: step.providerInvocations }
                : {}),
            ...(droppedSettings.length ? { droppedSettings } : {}),
        };
    },
};

/**
 * Image segmentation on a self-hosted Segment Anything model (`sam-async`). Submit-then-poll on a
 * SageMaker async endpoint, priced on the model's compute seconds at the instance's hourly
 * rate. The result lists each instance with its score, box and stored mask.
 */
const segmentationProcessor: Processor = {
    async run(payload, ctx) {
        const step = await processRuntimeSegmentStep(payload, {
            providerInvocations: ctx.providerInvocations,
            pollAttempts: ctx.pollAttempts,
            remainingMs: ctx.remainingMs,
            persistHandles: persistHandlesFor(payload),
        });
        if (step.outcome === 'pending') {
            return {
                outcome: 'pending',
                providerInvocations: step.providerInvocations,
                requeueDelaySeconds: step.requeueDelaySeconds,
            };
        }
        const { segmented } = step;
        return {
            outcome: 'done',
            result: segmented.result,
            mediaOutputs: segmented.mediaOutputs,
            cost: await priceJob(payload, segmented.usage, {
                expected: ['computeSeconds'],
                instance: segmented.pricedInstance,
            }),
            usage: segmented.usage,
            latencyMs: latencySinceQueued(ctx.queuedAt),
            providerInvocations: step.providerInvocations,
        };
    },
};

/**
 * Video or image super-resolution on a self-hosted SeedVR2 model (`seedvr-async`). Submit-then-
 * poll on a SageMaker async endpoint, priced on the container's compute seconds at the
 * instance's hourly rate. The result names the stored MP4 or PNG, which is also the media output.
 */
const upscaleProcessor: Processor = {
    async run(payload, ctx) {
        const step = await processRuntimeUpscaleStep(payload, {
            providerInvocations: ctx.providerInvocations,
            pollAttempts: ctx.pollAttempts,
            remainingMs: ctx.remainingMs,
            persistHandles: persistHandlesFor(payload),
        });
        if (step.outcome === 'pending') {
            return {
                outcome: 'pending',
                providerInvocations: step.providerInvocations,
                requeueDelaySeconds: step.requeueDelaySeconds,
            };
        }
        const { generated } = step;
        return {
            outcome: 'done',
            result: generated.result,
            mediaOutputs: generated.mediaOutputs,
            cost: await priceJob(payload, generated.usage, {
                expected: ['computeSeconds'],
                instance: generated.pricedInstance,
            }),
            usage: generated.usage,
            latencyMs: latencySinceQueued(ctx.queuedAt),
            providerInvocations: step.providerInvocations,
        };
    },
};

/**
 * Chat on a self-hosted LLM (`vllm-async`). Submit-then-poll on a
 * SageMaker async endpoint, priced on the engine's compute seconds at the instance's hourly
 * rate. The tokens are reported, not billed: the endpoint bills by the hour.
 */
const textGenerationProcessor: Processor = {
    async run(payload, ctx) {
        const step = await processRuntimeTextStep(payload, {
            providerInvocations: ctx.providerInvocations,
            pollAttempts: ctx.pollAttempts,
            remainingMs: ctx.remainingMs,
            persistHandles: persistHandlesFor(payload),
        });
        if (step.outcome === 'pending') {
            return {
                outcome: 'pending',
                providerInvocations: step.providerInvocations,
                requeueDelaySeconds: step.requeueDelaySeconds,
            };
        }
        const usage = {
            inputTokens: step.answer.inputTokens,
            outputTokens: step.answer.outputTokens,
            computeSeconds: step.answer.computeSeconds,
        };
        const cost = await priceJob(payload, usage, {
            expected: ['computeSeconds'],
            instance: step.answer.pricedInstance,
        });
        const latencyMs = latencySinceQueued(ctx.queuedAt);
        return {
            outcome: 'done',
            result: textGenerationResponse(
                payload,
                step.answer,
                { totalCost: cost.totalCost, currency: cost.currency },
                latencyMs,
            ),
            cost,
            usage,
            latencyMs,
            providerInvocations: step.providerInvocations,
        };
    },
};

/**
 * Generated audio and generated video.
 *
 * Priced per second of OUTPUT — the unit fal's audio and video families bill on —
 * with `outputs` declared alongside so an endpoint whose card prices per clip is
 * still priceable. Declaring `images` here instead (the shape the image processor
 * uses) would name a quantity no audio or video rate card carries, and every clip
 * would cost exactly zero.
 */
/**
 * The units an audio-generation job bills on, by provider.
 *
 * fal prices its audio families per second of output (or per clip). ElevenLabs
 * bills text-to-speech and sound effects per CHARACTER of input and music per
 * generation, and reports no output duration — so declaring `audioSeconds` for it
 * made every ElevenLabs job USAGE_UNAVAILABLE, even once an operator supplied a
 * `per1kCharacters` override. `priceJob` narrows the declaration to what the
 * catalog card actually prices, so both units can be offered.
 */
export function audioGenerationExpectedUnits(provider: string): UsageUnit[] {
    if (provider === 'elevenlabs') return ['characters', 'outputs'];
    return ['audioSeconds', 'outputs'];
}

/**
 * Latency of a job that may span several pickups, measured from when it was queued.
 *
 * A queued provider job (fal, Higgsfield, Meta) can park and be woken minutes later;
 * timing only the final pickup reported a four-minute video as one second, the same
 * defect the video-analysis processor fixes for Pegasus. Falls back to the step's own
 * measurement when the queue time is missing or not in the past.
 */
export function latencySinceQueued(queuedAt: string | null | undefined, stepMs?: number): number {
    const queuedMs = queuedAt ? Date.parse(queuedAt) : Number.NaN;
    if (Number.isFinite(queuedMs) && queuedMs <= Date.now()) return Date.now() - queuedMs;
    return stepMs ?? 0;
}

/**
 * Save provider handles on the job mid-step. Called by the queued step right after a
 * provider accepts a request (and before the inline wait), so a crash during the wait
 * resumes the SAME request instead of submitting — and paying for — another.
 */
export function persistHandlesFor(payload: { tenantId: string; jobId: string }) {
    return async (handles: ProviderInvocationHandle[]): Promise<void> => {
        await markProcessing(payload.tenantId, payload.jobId, { providerInvocations: handles });
    };
}

/**
 * Audio / video generation. `pending`-capable: a fal job runs through fal's queue
 * (submit once, poll the same request on later pickups, optionally woken early by a
 * fal-signed callback), so a long video no longer has to finish inside one worker.
 */
function mediaProcessor(
    kind: 'audio' | 'video',
    expected: (provider: string) => UsageUnit[],
): Processor {
    return {
        async run(payload, ctx) {
            const { payload: run, droppedSettings } = await translatePromptForProvider(payload, kind);
            const step = await processMediaGenerationStep(run, kind, {
                providerInvocations: ctx.providerInvocations,
                pollAttempts: ctx.pollAttempts,
                allowQueue: true,
                remainingMs: ctx.remainingMs,
                persistHandles: persistHandlesFor(payload),
            });
            if (step.outcome === 'pending') {
                return {
                    outcome: 'pending',
                    providerInvocations: step.providerInvocations,
                    requeueDelaySeconds: step.requeueDelaySeconds,
                };
            }
            const generated = step.generated;
            return {
                outcome: 'done',
                result: generated.result,
                mediaOutputs: generated.mediaOutputs,
                cost: await priceJob(payload, generated.usage, {
                    expected: expected(payload.provider),
                    instance: generated.pricedInstance,
                }),
                usage: generated.usage,
                latencyMs: latencySinceQueued(ctx.queuedAt, generated.latencyMs),
                ...(step.providerInvocations
                    ? { providerInvocations: step.providerInvocations }
                    : {}),
                ...(droppedSettings.length ? { droppedSettings } : {}),
            };
        },
    };
}

const audioProcessor: Processor = mediaProcessor('audio', audioGenerationExpectedUnits);

// A self-hosted video model is priced on the compute seconds its container reports, at its
// instance's hourly rate (perComputeSecond); priceJob keeps the units the model prices.
const videoProcessor: Processor = mediaProcessor('video', (provider) =>
    provider === 'internal'
        ? ['videoSeconds', 'outputs', 'computeSeconds']
        : ['videoSeconds', 'outputs'],
);

const batchProcessor: Processor = {
    async run(payload) {
        const batched = await processBatchInference(payload);
        return {
            outcome: 'done',
            result: batched.result,
            // Batch inference is the same tokens at half the on-demand rate, so it is
            // priced from the `batch` table. Strictly: a model with no batch rate
            // reports its cost as unknown rather than being priced at on-demand
            // rates, which would be double the truth.
            cost: await priceJob(payload, batched.usage, {
                expected: ['inputTokens', 'outputTokens'],
                variant: 'batch',
            }),
            usage: batched.usage,
        };
    },
};

/**
 * Async embedding, which is the only processor that may not finish.
 *
 * TwelveLabs Marengo is `StartAsyncInvoke`-only, Bedrock emits no EventBridge
 * event for those invocations, and a video embed routinely outlives this worker's
 * budget — so it has a third outcome besides success and failure.
 */
const embedProcessor: Processor = {
    async run(payload, ctx) {
        const pickupStartedAt = Date.now();
        const outcome = await processEmbedding(
            payload,
            ctx.providerInvocations,
            ctx.pollAttempts,
            ctx.remainingMs,
        );

        if (outcome.outcome === 'pending') {
            return {
                outcome: 'pending',
                providerInvocations: outcome.providerInvocations,
                requeueDelaySeconds: outcome.requeueDelaySeconds,
            };
        }

        return {
            outcome: 'done',
            result: outcome.result,
            // The processor reports which units it measured and which it could not,
            // so a provider that stops reporting a quantity makes the cost explicitly
            // unknown rather than silently free.
            cost: await priceJob(payload, outcome.usage, {
                expected: outcome.expected,
                incomplete: outcome.incomplete,
            }),
            usage: outcome.usage,
            // Measured from the queue, falling back to this pickup's own start. A video
            // embed spans many pickups, and with no value here the runner recorded
            // `latencyMs: 0` on the ledger row and the ModelInvoked event.
            latencyMs: latencySinceQueued(ctx.queuedAt, Date.now() - pickupStartedAt),
            providerInvocations: outcome.providerInvocations,
        };
    },
};

/**
 * Audio analysis — separation and structure, both on async SageMaker endpoints, and
 * separation on AudioShake.
 *
 * `pending`-capable for the same reason the embedding processor is: the model runs
 * outside any Lambda and routinely outlives one worker invocation. Two entries
 * over one shared implementation because the two capabilities are separately
 * priced and separately measured (see `InvocationType`), not because their
 * transports differ.
 */
function audioAnalysisProcessor(mode: 'audio-separate' | 'audio-structure'): Processor {
    return {
        async run(payload, ctx) {
            const outcome = await processAudioAnalysis(
                payload,
                ctx.providerInvocations,
                ctx.pollAttempts,
                mode,
                { remainingMs: ctx.remainingMs, persistHandles: persistHandlesFor(payload) },
            );

            if (outcome.outcome === 'pending') {
                return {
                    outcome: 'pending',
                    providerInvocations: outcome.providerInvocations,
                    requeueDelaySeconds: outcome.requeueDelaySeconds,
                };
            }

            return {
                outcome: 'done',
                result: outcome.result,
                // `computeSeconds` is the only unit measured. Internal models carry
                // no pricing, so priceJob reports the cost as an explicit unknown
                // rather than zero — which is the honest answer until an
                // operator-override rate exists for the endpoint.
                // AudioShake bills each target in the credits it reports, not compute time.
                cost: await priceJob(payload, outcome.usage, {
                    expected: payload.provider === 'audioshake' ? ['credits'] : ['computeSeconds'],
                    incomplete: outcome.incomplete,
                    instance: outcome.pricedInstance,
                }),
                usage: outcome.usage,
                providerInvocations: outcome.providerInvocations,
            };
        },
    };
}

/**
 * AudioShake analysis — diarization, music detection and music identification.
 *
 * Three entries over one implementation, for the reason the audio-analysis pair
 * gives: each is separately priced and measured (see `InvocationType`). AudioShake is
 * the only implementation of these modes — no in-account model serves them — so any
 * other provider is refused outright as not invocable, and the job fails at once
 * rather than being re-driven on a request no retry can serve.
 *
 * `pending`-capable like separation: the task runs on AudioShake's platform, and the
 * pickup's budget and mid-pickup handle writer are what keep its result copy short
 * of the Lambda's end and its task id safe the moment AudioShake accepts it.
 */
function audioShakeAnalysisProcessor(mode: AudioShakeAnalysisMode): Processor {
    return {
        async run(payload, ctx) {
            if (payload.provider !== 'audioshake') {
                throw new ModelNotInvocableError(
                    `${payload.provider}/${payload.providerModelId}`,
                    `mode '${mode}' is served only by AudioShake models; there is no in-account ` +
                        'implementation',
                );
            }
            const outcome = await processAudioShakeAnalysis(
                payload,
                ctx.providerInvocations,
                ctx.pollAttempts,
                { remainingMs: ctx.remainingMs, persistHandles: persistHandlesFor(payload) },
                mode,
            );

            if (outcome.outcome === 'pending') {
                return {
                    outcome: 'pending',
                    providerInvocations: outcome.providerInvocations,
                    requeueDelaySeconds: outcome.requeueDelaySeconds,
                };
            }

            return {
                outcome: 'done',
                result: outcome.result,
                // AudioShake bills each target in the credits it reports.
                cost: await priceJob(payload, outcome.usage, { expected: ['credits'] }),
                usage: outcome.usage,
                // Measured from the queue: a job of several pickups is not as fast as its last.
                latencyMs: latencySinceQueued(ctx.queuedAt),
                providerInvocations: outcome.providerInvocations,
            };
        },
    };
}

/**
 * One job type served by two transports: AudioShake's, or the in-account one. The
 * job's provider picks — resolved and stored at enqueue — never the request body.
 */
function byProvider(audioShake: Processor, other: Processor): Processor {
    return {
        run: (payload, ctx) => (payload.provider === 'audioshake' ? audioShake : other).run(payload, ctx),
    };
}

/**
 * Batch transcription — Amazon Transcribe, submitted then polled.
 *
 * `pending`-capable for the same reason as embedding and audio analysis: the
 * provider runs the job in its own service, not inside this worker. This is what
 * the retired `POST /models/transcribe` route used to do, moved behind `/invoke`
 * so `async` is a transport choice rather than a different endpoint.
 */
const transcribeProcessor: Processor = {
    async run(payload, ctx) {
        const outcome = await processTranscription(
            payload,
            ctx.providerInvocations,
            ctx.pollAttempts,
            { remainingMs: ctx.remainingMs, persistHandles: persistHandlesFor(payload) },
        );

        if (outcome.outcome === 'pending') {
            return {
                outcome: 'pending',
                providerInvocations: outcome.providerInvocations,
                requeueDelaySeconds: outcome.requeueDelaySeconds,
            };
        }

        return {
            outcome: 'done',
            result: outcome.result,
            // Priced per second of audio. Transcribe's rate is not in the model
            // catalog today, so this reports the cost as an explicit unknown rather
            // than zero — which is the honest answer until a rate exists, and is why
            // the old route wrote no usage row at all.
            cost: await priceJob(payload, outcome.usage, {
                expected: ['audioSeconds'],
            }),
            usage: outcome.usage,
            providerInvocations: outcome.providerInvocations,
        };
    },
};

/**
 * Internal (self-hosted) transcription on a SageMaker async endpoint — MOSS.
 *
 * Reuses the SageMaker provider task in `audio-processor.ts` through its new
 * `audio-transcribe` mode: submit, park, poll the assigned output location, then
 * return the I2 transcription envelope (`output.transcriptUri` + summary, never inline
 * segments). `pending`-capable for the reason separation is — the model runs outside
 * any Lambda and a 90-minute window outlives one worker — and priced on
 * `computeSeconds` (internal models are unpriced; the quantity exists for a later
 * operator-override rate and the real-time-factor metric).
 */
const internalSagemakerTranscribeProcessor: Processor = {
    async run(payload, ctx) {
        const outcome = await processAudioAnalysis(
            payload,
            ctx.providerInvocations,
            ctx.pollAttempts,
            'audio-transcribe',
            { remainingMs: ctx.remainingMs, persistHandles: persistHandlesFor(payload) },
        );

        if (outcome.outcome === 'pending') {
            return {
                outcome: 'pending',
                providerInvocations: outcome.providerInvocations,
                requeueDelaySeconds: outcome.requeueDelaySeconds,
            };
        }

        return {
            outcome: 'done',
            result: outcome.result,
            // computeSeconds (always) and audioSeconds (when the container acked it).
            // Internal models carry no catalog rate, so priceJob reports the cost as an
            // explicit unknown rather than zero until an operator-override rate exists.
            cost: await priceJob(payload, outcome.usage, {
                expected: ['computeSeconds', 'audioSeconds'],
                incomplete: outcome.incomplete,
                instance: outcome.pricedInstance,
            }),
            usage: outcome.usage,
            providerInvocations: outcome.providerInvocations,
        };
    },
};

/**
 * Speech-to-text through the Hugging Face router:
 * fal reads the audio URL itself and is queued with a durable handle; DeepInfra and
 * hf-inference take the bytes inline and answer synchronously.
 */
const huggingFaceTranscribeProcessor: Processor = {
    async run(payload, ctx) {
        const outcome = await processHuggingFaceTranscription(
            payload,
            ctx.providerInvocations,
            ctx.pollAttempts,
            { remainingMs: ctx.remainingMs, persistHandles: persistHandlesFor(payload) },
        );
        if (outcome.outcome === 'pending') {
            return {
                outcome: 'pending',
                providerInvocations: outcome.providerInvocations,
                requeueDelaySeconds: outcome.requeueDelaySeconds,
            };
        }
        return {
            outcome: 'done',
            result: outcome.result,
            // Unpriced unless an operator override exists: the router passes the
            // downstream's rate through and reports no per-request cost.
            cost: await priceJob(payload, outcome.usage, { expected: ['audioSeconds'] }),
            usage: outcome.usage,
            providerInvocations: outcome.providerInvocations,
        };
    },
};

/**
 * `audio_transcription` is served by THREE transports, picked by the job's resolved
 * provider (stored at enqueue, never read from the request body): AudioShake's lyric
 * task, the in-account SageMaker endpoint (internal, MOSS), or Amazon Transcribe.
 */
const transcriptionProcessor: Processor = {
    run: (payload, ctx) => {
        if (payload.provider === 'audioshake') {
            return audioShakeAnalysisProcessor('audio-transcribe').run(payload, ctx);
        }
        if (payload.provider === 'internal') {
            return internalSagemakerTranscribeProcessor.run(payload, ctx);
        }
        if (payload.provider === 'huggingface') {
            return huggingFaceTranscribeProcessor.run(payload, ctx);
        }
        return transcribeProcessor.run(payload, ctx);
    },
};
/**
 * Queued TwelveLabs Pegasus analysis, including time-coded segmentation.
 *
 * Pending-capable because segmentation is a TwelveLabs-side task that outlives a
 * worker invocation. Each pickup runs the shared invocation pipeline, which
 * records the invocation and publishes `ModelInvoked` itself when the task
 * finishes — hence `invokedEventPublished`, exactly as for queued `/invoke`.
 */
const videoAnalysisProcessor: Processor = {
    async run(payload, ctx) {
        const outcome = await processVideoAnalysis(
            payload,
            ctx.providerInvocations,
            ctx.pollAttempts,
            ctx.queuedAt,
            ctx.remainingMs,
        );
        if (outcome.outcome === 'pending') {
            return {
                outcome: 'pending',
                providerInvocations: outcome.providerInvocations,
                requeueDelaySeconds: outcome.requeueDelaySeconds,
            };
        }
        return {
            outcome: 'done',
            result: outcome.success.response,
            cost: { totalCost: outcome.success.cost.totalCost, currency: outcome.success.cost.currency },
            usage: outcome.success.usage,
            latencyMs: outcome.success.latencyMs,
            providerInvocations: outcome.providerInvocations,
            invokedEventPublished: true,
        };
    },
};

export const PROCESSORS: Partial<Record<InvocationType, Processor>> = {
    // Every mode of `/invoke` is stored as `chat` by the enqueue path EXCEPT the
    // audio-analysis modes and batch transcription, which map to their own types
    // because their processor and their deadline are both selected by this value;
    // the request's own `mode` selects the transport inside the pipeline for the rest.
    chat: invokeProcessor,
    image_generation: imageProcessor,
    text_generation: textGenerationProcessor,
    image_segmentation: segmentationProcessor,
    media_upscale: upscaleProcessor,
    audio_generation: audioProcessor,
    video_generation: videoProcessor,
    batch: batchProcessor,
    embedding: embedProcessor,
    // Three transports, picked by the resolved provider: AudioShake's lyric task,
    // the in-account SageMaker endpoint (internal, MOSS) through the audio-processor's
    // transcribe mode, or Amazon Transcribe. The provider picks, as it does for
    // separation in `audio-processor.ts`.
    audio_transcription: transcriptionProcessor,
    video_analysis: videoAnalysisProcessor,
    audio_separation: audioAnalysisProcessor('audio-separate'),
    audio_structure: audioAnalysisProcessor('audio-structure'),
    // AudioShake-only analysis, `pending`-capable like separation. The mode — and so
    // the normaliser — is fixed here, never read from the stored request.
    audio_diarization: audioShakeAnalysisProcessor('audio-diarize'),
    music_detection: audioShakeAnalysisProcessor('audio-detect-music'),
    music_identification: audioShakeAnalysisProcessor('audio-identify-music'),
    // Internal-Lambda ONNX inference. Unlike the audio-analysis entries above, these
    // never return `pending`: an internal Lambda is one synchronous call, not a SageMaker
    // endpoint to poll, so there is nothing to re-drive.
    audio_segmentation: internalInferenceProcessor('audio-segment'),
    audio_embedding: internalInferenceProcessor('audio-embed'),
    text_segmentation: internalInferenceProcessor('text-segment'),
    audio_alignment: byProvider(
        audioShakeAnalysisProcessor('audio-align'),
        internalInferenceProcessor('audio-align'),
    ),
};
